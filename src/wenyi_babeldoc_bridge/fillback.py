"""Fill validated translations into a fresh copy of a frozen session."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from wenyi_babeldoc_bridge import pipeline
from wenyi_babeldoc_bridge.annotations import (
    inject_aligned_translation,
    layout_link_rectangles,
    original_link_rectangles,
    restore_links,
    summarize_annotations,
    validate_annotation_placements,
)
from wenyi_babeldoc_bridge.native import can_chain_write
from wenyi_babeldoc_bridge.protected_objects import (
    restore_legacy_formula_baselines,
)
from wenyi_babeldoc_bridge.rows import (
    inject_rows,
    sequence_row_glyphs,
    validate_target_rows,
)
from wenyi_babeldoc_bridge.schema import (
    is_debug_overlay_paragraph,
    is_numeric_text,
    is_passthrough_paragraph,
    is_translatable_paragraph,
    make_paragraph_id,
)
from wenyi_babeldoc_bridge.sessions import (
    ExtractSession,
    atomic_write_json,
    load_session_docs,
)

logger = logging.getLogger(__name__)


def _strip_debug_overlays(docs: Any) -> int:
    """Remove layout-role labels and debug rectangles from a loaded IL copy."""
    removed = 0
    for page in docs.page:
        paragraphs = list(page.pdf_paragraph or [])
        kept = [para for para in paragraphs if not is_debug_overlay_paragraph(para)]
        removed += len(paragraphs) - len(kept)
        page.pdf_paragraph = kept
        rectangles = list(page.pdf_rectangle or [])
        page.pdf_rectangle = [
            rect for rect in rectangles if not getattr(rect, "debug_info", False)
        ]
    return removed


def _composition_line_groups(para) -> list[list]:
    """Group paragraph compositions into visual lines by vertical position."""
    comps = list(para.pdf_paragraph_composition or [])
    if not comps:
        return []

    def _y_center(comp) -> float | None:
        ssc = getattr(comp, "pdf_same_style_characters", None) or getattr(
            comp, "pdf_same_style_unicode_characters", None
        )
        box = getattr(ssc, "box", None) if ssc is not None else None
        if box is None:
            return None
        return (float(box.y) + float(box.y2)) / 2.0

    # Sort top-to-bottom in PDF coords (larger y first).
    indexed = [(i, comp, _y_center(comp)) for i, comp in enumerate(comps)]
    indexed.sort(key=lambda row: (-(row[2] if row[2] is not None else 0.0), row[0]))

    groups: list[list] = []
    current: list = []
    current_y: float | None = None
    for _i, comp, y in indexed:
        if y is None:
            if current:
                groups.append(current)
                current = []
                current_y = None
            groups.append([comp])
            continue
        if current_y is None or abs(y - current_y) <= 6.0:
            current.append(comp)
            current_y = y if current_y is None else (current_y + y) / 2.0
        else:
            groups.append(current)
            current = [comp]
            current_y = y
    if current:
        groups.append(current)
    return groups


def _style_from_group(group, para):
    for comp in group:
        ssc = getattr(comp, "pdf_same_style_characters", None)
        if ssc is not None and getattr(ssc, "pdf_style", None) is not None:
            return ssc.pdf_style
        uni = getattr(comp, "pdf_same_style_unicode_characters", None)
        if uni is not None and getattr(uni, "pdf_style", None) is not None:
            return uni.pdf_style
    return para.pdf_style


def _merge_group_box(group, fallback_box):
    from babeldoc.format.pdf.document_il.il_version_1 import Box

    xs0, ys0, xs1, ys1 = [], [], [], []
    for comp in group:
        ssc = getattr(comp, "pdf_same_style_characters", None) or getattr(
            comp, "pdf_same_style_unicode_characters", None
        )
        box = getattr(ssc, "box", None) if ssc is not None else None
        if box is None:
            continue
        xs0.append(float(box.x))
        ys0.append(float(box.y))
        xs1.append(float(box.x2))
        ys1.append(float(box.y2))
    if not xs0:
        return fallback_box
    return Box(x=min(xs0), y=min(ys0), x2=max(xs1), y2=max(ys1))


def inject_paragraph_translation(bb: dict, para, text: str) -> list:
    """Write translation into one or more paragraphs.

    Typesetting flattens all compositions in a paragraph into one reflow stream.
    So newline-separated TOC lines must become **separate PdfParagraph**s (each
    with its original visual-line box), not multiple compositions in one para.
    Returns the paragraph list to splice in place of ``para`` (length >= 1).
    """
    from babeldoc.format.pdf.document_il.il_version_1 import PdfParagraph

    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        lines = [text]

    groups = _composition_line_groups(para)
    PdfParagraphComposition = bb["PdfParagraphComposition"]
    PdfSameStyleUnicodeCharacters = bb["PdfSameStyleUnicodeCharacters"]

    def _one(line: str, style, box) -> object:
        new_para = PdfParagraph(
            box=box,
            pdf_style=style or para.pdf_style,
            pdf_paragraph_composition=[],
            xobj_id=para.xobj_id,
            unicode=line,
            scale=para.scale,
            optimal_scale=None,
            vertical=para.vertical,
            first_line_indent=False,
            debug_id=para.debug_id,
            layout_label=para.layout_label,
            layout_id=para.layout_id,
            render_order=para.render_order,
        )
        comp = PdfParagraphComposition()
        style_run = PdfSameStyleUnicodeCharacters()
        style_run.unicode = line
        style_run.pdf_style = style or para.pdf_style
        comp.pdf_same_style_unicode_characters = style_run
        new_para.pdf_paragraph_composition = [comp]
        return new_para

    if len(groups) == len(lines) and len(groups) > 1:
        return [
            _one(
                line, _style_from_group(group, para), _merge_group_box(group, para.box)
            )
            for group, line in zip(groups, lines, strict=True)
        ]

    # Fallback: single paragraph, may reflow inside original box.
    para.unicode = "\n".join(lines)
    comp = PdfParagraphComposition()
    style_run = PdfSameStyleUnicodeCharacters()
    style_run.unicode = "\n".join(lines)
    style_run.pdf_style = para.pdf_style
    comp.pdf_same_style_unicode_characters = style_run
    para.pdf_paragraph_composition = [comp]
    return [para]


def fillback_session(
    session: ExtractSession,
    translations: dict[str, str],
    annotations: dict[str, dict[str, Any]] | None = None,
    *,
    rows: dict[str, list[dict[str, int]]] | None = None,
    statistics: dict[str, Any] | None = None,
    _pristine_docs: Any | None = None,
    _render_dir: Path | None = None,
) -> Path:
    """Fill back a fresh graph, optionally just validated by this operation."""
    from wenyi_babeldoc_bridge.schema import (  # type: ignore
        TranslationDocument,
        validate_translations_against_paragraphs,
    )

    trans_doc = TranslationDocument(
        source_pdf=session.pdf_path, translations=translations
    )
    errors = validate_translations_against_paragraphs(session.paragraphs, trans_doc)
    if errors:
        raise ValueError("translations invalid: " + "; ".join(errors))
    # A cold HTTP restore already loaded and validated this request's pristine
    # copy. Otherwise read the frozen IL here. Never mutate a cached projection.
    docs = load_session_docs(session) if _pristine_docs is None else _pristine_docs
    out_dir = session.out_dir if _render_dir is None else _render_dir
    units = {unit.id: unit for unit in session.paragraphs.paragraphs}
    preserved_ids = set(session.preserved_paragraph_ids)
    preserved = {
        make_paragraph_id(int(page.page_number), index): para
        for page in docs.page
        for index, para in enumerate(page.pdf_paragraph or [])
        if is_passthrough_paragraph(para)
        or make_paragraph_id(int(page.page_number), index) in preserved_ids
    }
    annotations = annotations or {}
    if set(annotations) - set(units):
        raise ValueError("unknown paragraph ids in PDF annotations")
    target_rows = rows or {}
    if any(
        pid not in units or (pid not in preserved and not units[pid].rows)
        for pid in target_rows
    ):
        raise ValueError("unknown structured paragraph ids in PDF rows")
    for pid, unit in units.items():
        if pid not in preserved and unit.rows:
            validate_target_rows(
                translations[pid], target_rows.get(pid), count=len(unit.rows)
            )
    trans_doc.rows = target_rows
    aligned: dict[str, list[dict[str, Any]]] = {}
    skipped: dict[str, dict[str, str]] = {pid: {} for pid in units}
    for pid, unit in units.items():
        if pid in preserved:
            continue
        if not unit.annotations and pid not in annotations:
            continue
        text = translations[pid]
        payload = annotations.get(pid, {})
        if not payload and text == unit.source:
            payload = {
                "target_digest": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "placements": [
                    {
                        "id": item["id"],
                        "mode": item["mode"],
                        "target_start": item["source_start"],
                        "target_end": item["source_end"],
                        "target_order": order,
                        "status": "aligned",
                    }
                    for order, item in enumerate(unit.annotations)
                ],
            }
        skipped[pid] = {}
        aligned[pid] = validate_annotation_placements(
            unit.annotations, text, payload, skipped=skipped[pid]
        )
        trans_doc.annotations[pid] = payload
    trans_doc.write_json(out_dir / "translations.json")

    bb = session.bb
    # A valid export can have no editable paragraphs (e.g. only protected math).
    # Still require every editable ID to resolve in the frozen graph.
    pending_ids = units.keys() - preserved.keys()
    injected = 0
    split_paragraphs = 0
    split_groups = []
    render_plans = []
    record_origin = getattr(docs, "record_translation", None)
    for page in docs.page:
        # Build replacements against original indices, then apply in reverse.
        replacements: list[tuple[int, list]] = []
        for index, para in enumerate(list(page.pdf_paragraph or [])):
            pid = make_paragraph_id(int(page.page_number), index)
            if pid not in pending_ids or not is_translatable_paragraph(para):
                continue
            zh = translations[pid]
            unit = units[pid]
            if session.legacy_formula_baselines:
                restore_legacy_formula_baselines(para, unit.annotations)
            if unit.rows:
                new_paras, plans = inject_rows(
                    bb,
                    para,
                    unit,
                    zh,
                    target_rows[pid],
                    aligned.get(pid, []),
                    skipped[pid],
                )
                render_plans.extend((pid, *plan) for plan in plans)
            elif unit.annotations:
                placements = aligned[pid]
                plan = inject_aligned_translation(
                    bb, para, zh, unit.annotations, placements, skipped=skipped[pid]
                )
                render_plans.append((pid, para, plan, unit.annotations, placements))
                new_paras = [para]
            else:
                new_paras = inject_paragraph_translation(bb, para, zh)
            if record_origin is not None:
                record_origin(int(page.page_number), para, new_paras)
            replacements.append((index, new_paras))
            pending_ids.remove(pid)
            injected += 1
            if len(new_paras) > 1:
                split_paragraphs += 1
                split_groups.append(new_paras)
        for index, new_paras in sorted(
            replacements, key=lambda row: row[0], reverse=True
        ):
            page.pdf_paragraph[index : index + 1] = new_paras
    if pending_ids:
        raise RuntimeError(
            f"session IL missing editable paragraph ids: {sorted(pending_ids)[:5]}"
        )

    (out_dir / "inject_stats.json").write_text(
        json.dumps(
            {
                "injected": injected,
                "preserved_vertical": sum(
                    bool(getattr(para, "vertical", False))
                    for para in preserved.values()
                ),
                "preserved_numeric": sum(
                    is_numeric_text(para.unicode) for para in preserved.values()
                ),
                "split_into_line_paragraphs": split_paragraphs,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    if _render_dir is None:
        cfg, pm = session.cfg, session.pm
        # Honour the current env even if the probe extracted with debug on.
        cfg.debug = pipeline.debug_enabled()
    else:
        cfg, pm = pipeline.build_translation_config(
            bb,
            pdf_path=Path(session.pdf_path),
            pages_spec=session.pages_spec,
            out_dir=out_dir,
            work_dir=out_dir / "working",
            load_layout_model=False,
        )
    if not cfg.debug:
        _strip_debug_overlays(docs)

    def has_link_bindings(items):
        return any(item["kind"] == "link" or item.get("link_ids") for item in items)

    # Only link geometry consumes a rendered projection. Style/formula plans
    # without links have nothing to resolve. Row draw order is a separate edit.
    render_links = [
        (pid, para, plan, items, placements)
        for pid, para, plan, items, placements in render_plans
        if has_link_bindings(items)
    ]
    legacy_links = [
        (para, units[pid].annotations)
        for pid, para in preserved.items()
        if pid in units and has_link_bindings(units[pid].annotations)
    ]
    typesetter = bb["Typesetting"](cfg)
    chain_write = can_chain_write(docs, typesetter, bb["PDFCreater"])
    native_pages = None
    if chain_write:
        # Native typesetting changes glyphs/paragraphs, not the selected pages.
        native_pages = [int(page.page_number) for page in docs.page]
        typesetter.typesetting_document(
            docs, _refresh=bool(split_groups or render_links or legacy_links)
        )
    else:
        typesetter.typesetting_document(docs)
    for group in split_groups:
        sequence_row_glyphs(group)
    link_rectangles: dict[str, list[list[float]]] = {}
    original_links = {link["id"]: link for link in session.paragraphs.links}
    for para, items in legacy_links:
        # Legacy sessions marked fixed-glyph links as text-bound. Restore their
        # original geometry even if the client supplied changed or failed alignment.
        for link_id, boxes in original_link_rectangles(
            para, items, original_links, skipped={}
        ).items():
            link_rectangles.setdefault(link_id, []).extend(boxes)
    for pid, para, plan, items, placements in render_links:
        for link_id, boxes in layout_link_rectangles(
            para, plan, items, placements, skipped=skipped[pid]
        ).items():
            link_rectangles.setdefault(link_id, []).extend(boxes)
    creator = bb["PDFCreater"](session.temp_pdf_path, docs, cfg, session.mediabox_data)
    # Link lookup was read-only. Row sequencing, unlike link lookup, changed
    # the projection and still needs to be imported by the writer.
    if native_pages is not None and not split_groups:
        result = creator.write(cfg, _native_pages=native_pages)
    else:
        result = creator.write(cfg)
    mono = result.no_watermark_mono_pdf_path or result.mono_pdf_path
    if mono is None:
        raise RuntimeError("no mono PDF produced")
    out_pdf = out_dir / "fillback.mono.pdf"
    with tempfile.NamedTemporaryFile(
        dir=out_dir, prefix=".fillback-", suffix=".pdf", delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        shutil.copyfile(mono, temporary)
        if session.paragraphs.links:
            page_numbers = sorted(
                number
                for number in (
                    native_pages
                    if native_pages is not None
                    else (int(page.page_number) for page in docs.page)
                )
                if cfg.should_translate_page(number + 1)
            )
            restore_links(
                temporary, session.paragraphs.links, page_numbers, link_rectangles
            )
        os.replace(temporary, out_pdf)
    finally:
        temporary.unlink(missing_ok=True)
    details = []
    for pid, placements in aligned.items():
        accepted_ids = {placement["id"] for placement in placements}
        for item in units[pid].annotations:
            reason = skipped[pid].get(item["id"])
            details.append(
                {
                    "paragraph_id": pid,
                    "id": item["id"],
                    "kind": item["kind"],
                    "source_identity": translations[pid] == units[pid].source,
                    "aligned": item["id"] in accepted_ids,
                    "reason": reason,
                }
            )
            if reason:
                logger.info(
                    "PDF annotation skipped: paragraph=%s item=%s kind=%s reason=%s",
                    pid,
                    item["id"],
                    item["kind"],
                    reason,
                )
    summary = summarize_annotations(details)
    atomic_write_json(
        out_dir / "annotation_stats.json",
        {"summary": summary, "items": details},
    )
    logger.info("PDF annotation statistics: %s", json.dumps(summary, sort_keys=True))
    if statistics is not None:
        statistics.clear()
        statistics.update(summary)
    try:
        pm.translate_done(result)
    except Exception:
        pass
    return out_pdf
