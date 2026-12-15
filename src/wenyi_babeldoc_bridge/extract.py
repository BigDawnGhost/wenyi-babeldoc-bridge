"""Extract a PDF into stable paragraphs and freeze the session snapshot."""

from __future__ import annotations

import json
import logging
from contextlib import closing, nullcontext
from pathlib import Path
from typing import Any

from wenyi_babeldoc_bridge import pipeline
from wenyi_babeldoc_bridge.annotations import capture_links
from wenyi_babeldoc_bridge.fraction_rules import FractionRules
from wenyi_babeldoc_bridge.glyphs import source_glyph_offsets
from wenyi_babeldoc_bridge.legend_math import fixed_legend_paragraphs
from wenyi_babeldoc_bridge.math_accents import encoded_math_accents
from wenyi_babeldoc_bridge.math_attachments import plan_math_marks
from wenyi_babeldoc_bridge.math_fonts import fallback_fonts_by_scope
from wenyi_babeldoc_bridge.native import can_chain_layout
from wenyi_babeldoc_bridge.protected_objects import (
    prepare_protected_annotations,
)
from wenyi_babeldoc_bridge.rows import (
    RowStructure,
    anchor_row_markers,
    capture_rows,
    partition_row_annotations,
    remap_source_rows,
)
from wenyi_babeldoc_bridge.schema import (
    ParagraphUnit,
    is_translatable_paragraph,
    make_paragraph_id,
)
from wenyi_babeldoc_bridge.sessions import (
    SESSION_IL_NAME,
    ExtractSession,
    persist_session_snapshot,
)

logger = logging.getLogger(__name__)


def _record_preserved_paragraph(
    warnings: list[dict[str, str]], paragraph_id: str, stage: str, error: ValueError
) -> None:
    warnings.append(
        {
            "paragraph_id": paragraph_id,
            "stage": stage,
            "reason": str(error),
            "action": "preserved_original",
        }
    )
    logger.warning(
        "PDF paragraph %s kept in its original language and layout after %s failed: %s",
        paragraph_id,
        stage,
        error,
    )


def _protect_page(
    page: Any,
    units: list[ParagraphUnit],
    *,
    bb: dict[str, Any],
    offsets: dict[int, dict[int, tuple[int, int]]],
    structures: dict[int, RowStructure],
    links: list[dict[str, Any]],
    encoded_accents: dict[int, dict[int, str]],
    preserved_ids: set[str],
    warnings: list[dict[str, str]],
) -> None:
    """Commit only successful repairs; never move a glyph between pages."""
    fonts = fallback_fonts_by_scope(page)
    repairs = plan_math_marks(
        page,
        offsets,
        fallback_fonts=fonts,
        encoded_accents=encoded_accents,
        excluded={i for i, structure in structures.items() if structure.rows},
    )
    bars = FractionRules(page.pdf_form, getattr(page, "pdf_curve", ()))
    transferred: set[int] = set()
    for unit in units:
        para = page.pdf_paragraph[unit.index]
        repair = repairs.get(unit.index)
        mapping = offsets[unit.index]
        structure = structures[unit.index]
        try:
            with (
                repair.projected(para, mapping, bb, transferred)
                if repair
                else nullcontext((para, mapping))
            ) as (candidate, mapped):
                source, unit.annotations, boundaries = prepare_protected_annotations(
                    candidate,
                    links,
                    fallback_fonts=fonts.get(getattr(para, "xobj_id", 0), set()),
                    bb=bb,
                    offsets=mapped,
                    attachments=repair.pairs if repair else (),
                    fixed_glyphs=structure.markers,
                    fraction_rules=bars,
                )
        except ValueError as error:
            preserved_ids.add(unit.id)
            _record_preserved_paragraph(warnings, unit.id, "object_protection", error)
            continue
        if source != para.unicode:
            # Recovery checks the complete spelling, not just the editable prose.
            unit.original_source = para.unicode
        unit.source = source
        if structure.rows:
            try:
                rows = remap_source_rows(source, structure.rows, boundaries)
                items = unit.annotations
                if structure.markers:
                    items = anchor_row_markers(para, items, rows, structure.markers)
                items = partition_row_annotations(items, rows)
            except ValueError as error:
                logger.info(
                    "Structured rows are ambiguous after object protection; "
                    "keep paragraph %s: %s",
                    unit.id,
                    error,
                )
            else:
                unit.rows, unit.annotations = rows, items
    if transferred:
        page.pdf_character = [c for c in page.pdf_character if id(c) not in transferred]
    page.pdf_form = bars.remaining(page.pdf_form)
    if getattr(page, "pdf_curve", None):
        page.pdf_curve = bars.remaining(page.pdf_curve)


def extract_to_session(
    *,
    session_id: str,
    pdf_path: Path,
    pages_spec: str | None,
    out_dir: Path,
) -> ExtractSession:
    from wenyi_babeldoc_bridge.schema import (  # type: ignore
        paragraphs_from_projected_il,
        validate_paragraph_document,
    )

    bb = pipeline.require_babeldoc()
    out_dir = out_dir.resolve()
    work_dir = out_dir / "working"
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    cfg, pm = pipeline.build_translation_config(
        bb,
        pdf_path=pdf_path,
        pages_spec=pages_spec,
        out_dir=out_dir,
        work_dir=work_dir,
        load_layout_model=True,
    )
    hl = bb["hl"]

    temp_pdf_path = cfg.get_working_file_path("input.pdf")
    with closing(bb["Document"](str(pdf_path))) as source_pdf:
        links = capture_links(source_pdf)
        hl.safe_save(source_pdf, temp_pdf_path)
        try:
            hl.fix_null_page_content(source_pdf)
            hl.fix_filter(source_pdf)
            hl.fix_null_xref(source_pdf)
        except Exception:
            logger.debug("Optional PDF repair failed", exc_info=True)
        mediabox_data = hl.fix_media_box(source_pdf)
        hl.safe_save(source_pdf, temp_pdf_path)

    # A repair save may renumber PDF objects. Resolve IL xrefs against the
    # exact same serialized document that the native parser opens.
    with closing(bb["Document"](str(temp_pdf_path))) as prepared_pdf:
        docs = bb["parse_prepared_pdf"](temp_pdf_path, config=cfg, doc_pdf=prepared_pdf)
        if hl.check_cid_char(docs):
            raise RuntimeError("too many CID chars")
        encoded_accents = encoded_math_accents(prepared_pdf, docs.page)

        layout = bb["LayoutParser"](cfg)
        chain_layout = can_chain_layout(docs, layout, bb["ParagraphFinder"])
        if chain_layout:
            docs = layout.process(docs, prepared_pdf, _refresh=False)
        else:
            docs = layout.process(docs, prepared_pdf)
    finder = bb["ParagraphFinder"](cfg)
    if chain_layout:
        finder.process(docs, _sync=False)
    else:
        finder.process(docs)
    warnings: list[dict[str, str]] = []
    preserved_ids: set[str] = set()
    source_offsets = {}
    row_structures = {}
    for page in docs.page:
        number = int(page.page_number)
        fixed_legend_indices = fixed_legend_paragraphs(page)
        preserved_ids.update(
            make_paragraph_id(number, index) for index in fixed_legend_indices
        )
        offsets = source_offsets.setdefault(number, {})
        structures = row_structures.setdefault(number, {})
        for index, para in enumerate(page.pdf_paragraph or []):
            if index in fixed_legend_indices or not is_translatable_paragraph(para):
                continue
            try:
                mapping = source_glyph_offsets(para)
            except ValueError as error:
                pid = make_paragraph_id(number, index)
                preserved_ids.add(pid)
                _record_preserved_paragraph(warnings, pid, "source_mapping", error)
                continue
            offsets[index] = mapping
            structures[index] = capture_rows(para, mapping)
    bb["StylesAndFormulas"](cfg).process(docs)

    styles_path = out_dir / "styles_and_formulas.json"
    if pipeline.debug_enabled():
        bb["XMLConverter"]().write_json(docs.document, str(styles_path))
    paragraphs = paragraphs_from_projected_il(
        docs.page, source_pdf=str(pdf_path), pages_spec=pages_spec
    )
    paragraphs.links = links
    links_by_page: dict[int, list[dict[str, Any]]] = {}
    for link in links:
        links_by_page.setdefault(link["page"], []).append(link)
    units_by_page: dict[int, list[ParagraphUnit]] = {}
    for unit in paragraphs.paragraphs:
        if unit.id not in preserved_ids:
            units_by_page.setdefault(unit.page, []).append(unit)
    for page in docs.page:
        number = int(page.page_number)
        if units := units_by_page.get(number):
            _protect_page(
                page,
                units,
                bb=bb,
                offsets=source_offsets[number],
                structures=row_structures[number],
                links=links_by_page.get(number, []),
                encoded_accents=encoded_accents,
                preserved_ids=preserved_ids,
                warnings=warnings,
            )
    # A formula-only paragraph has no translatable prose. Keep its frozen IL,
    # like display equations already omitted by the native paragraph selector.
    # Original paragraph positions/IDs are never renumbered.
    paragraphs.paragraphs = [
        unit
        for unit in paragraphs.paragraphs
        if unit.source.strip() and unit.id not in preserved_ids
    ]
    errors = validate_paragraph_document(paragraphs)
    if errors:
        raise RuntimeError("paragraph export invalid: " + "; ".join(errors))
    (out_dir / "extraction_warnings.json").write_text(
        json.dumps(warnings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    paragraphs.write_json(out_dir / "paragraphs.json")

    session = ExtractSession(
        session_id=session_id,
        pdf_path=str(pdf_path),
        pages_spec=pages_spec,
        work_dir=work_dir,
        out_dir=out_dir,
        bb=bb,
        cfg=cfg,
        docs=docs,
        temp_pdf_path=temp_pdf_path,
        mediabox_data=mediabox_data,
        pm=pm,
        paragraphs=paragraphs,
        styles_path=styles_path,
        snapshot_path=out_dir / SESSION_IL_NAME,
        snapshot_sha256="",
        preserved_paragraph_ids=tuple(sorted(preserved_ids)),
    )
    persist_session_snapshot(session)
    session.docs = None
    return session
