"""Python policy adapters over the pinned, bridge-owned Rust stage boundary.

The Python IL is a mutable projection for annotations/TOC policies, not a parser
or writer. Only the native typed document and its pools form a checkpoint.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from .preservation.layout import prepare_layout_repair

if TYPE_CHECKING:
    from babeldoc.format.pdf.document_il import il_version_1 as il

logger = logging.getLogger(__name__)


class Document:
    def __init__(self, native: Any):
        self.native = native
        self.document: il.Document | None = None
        self._pages: dict = {}
        self.refresh()

    @property
    def page(self):
        assert self.document is not None
        return self.document.page

    def refresh(self) -> None:
        from babeldoc.format.pdf.document_il import il_version_1 as il

        from .ir_projection import PageProjection, project_fonts, stroke_measurement

        [(self._stage, self._ir)] = json.loads(self.native.artifact()).items()
        fonts = project_fonts(self._ir["fonts"])
        measure_stroke = stroke_measurement(self._ir)
        self._pages = {
            p["page_number"]: PageProjection(
                p, fonts, measure_stroke, self._pages.get(p["page_number"])
            )
            for p in self._ir["pages"]
        }
        self.document = il.Document(
            page=[p.page for p in self._pages.values()],
            total_pages=len(self._ir["page_objects"]),
        )

    def record_translation(self, number: int, original, replacements) -> None:
        self._pages[number].record_translation(original, replacements)

    def sync(self, *, translating: bool = False, debug: bool = False) -> None:
        pages = [
            p.encode(self._stage, translating, debug) for p in self._pages.values()
        ]
        stage = "Translation" if translating else self._stage
        self.native.replace_artifact(
            json.dumps(
                {stage: {**self._ir, "pages": pages}},
                ensure_ascii=False,
                allow_nan=False,
            )
        )

    def snapshot(self) -> str:
        self.sync()
        return self.native.snapshot()

    def write_checkpoint(self, path: Path) -> str:
        self.sync()
        return self.native.write_checkpoint(str(path))

    @classmethod
    def restore_checkpoint(cls, path: Path, sha256: str) -> Document:
        from wenyi_babeldoc_bridge import _native

        return cls(_native.Document.restore_checkpoint(str(path), sha256))

    @classmethod
    def restore(cls, text: str) -> Document:
        from wenyi_babeldoc_bridge import _native

        return cls(_native.Document.restore(text))


@lru_cache(maxsize=1)
def font_config(language: str, primary: str | None) -> Any:
    from babeldoc.assets import assets

    from wenyi_babeldoc_bridge import _native

    family = assets.get_font_family(language)
    resolved = {}
    for group in ("normal", "script", "fallback", "base"):
        for name in family[group]:
            if name not in resolved:
                font = assets.get_font_and_metadata(name)
                if font is None:
                    raise ValueError(f"Missing font assets: {name}")
                path, metadata = font
                resolved[name] = {
                    "path": str(path),
                    **{
                        key: metadata[key]
                        for key in ("font_name", "ascent", "descent", "encoding_length")
                    },
                }
    return _native.FontAssets(
        json.dumps({**family, "assets": resolved, "primary": primary})
    )


def parse_prepared_pdf(path, *, config, doc_pdf):
    from wenyi_babeldoc_bridge import _native

    pages = [
        index
        for index in range(len(doc_pdf))
        if config.should_translate_page(index + 1)
    ]
    if not pages:
        raise ValueError("No PDF pages selected")
    return Document(_native.Document.parse(str(path), pages))


class LayoutParser:
    def __init__(self, config):
        self.config = config

    def process(self, docs, pdf, *, _refresh=True):
        from babeldoc.rust_layout_service import project_result

        repair = prepare_layout_repair(self.config.input_file, pdf, docs.page)
        results = self.config.doc_layout_model.handle_document(
            docs.page,
            pdf,
            self.config,
            lambda *args: None,
        )
        rows = []
        for index, (page, result) in enumerate(results):
            _, mediabox, boxes = project_result(page, result, pdf, index)
            size = pdf[page.page_number].mediabox_size
            mediabox = mediabox or (size.x, size.y)
            boxes = repair(page, boxes, mediabox[1])
            rows.append(
                {
                    "page_number": page.page_number,
                    "mediabox": mediabox,
                    "boxes": [
                        {
                            "xyxy": [axis[1] for axis in xyxy],
                            "precision": [axis[0] for axis in xyxy],
                            "conf": confidence,
                            "class_name": label,
                        }
                        for xyxy, confidence, label in boxes
                    ],
                }
            )
        docs.native.layout(json.dumps(rows), self.config.debug)
        if _refresh:
            docs.refresh()
        return docs


class _NoCancellation:
    """Extraction is not cancellable; upstream executors only check this flag."""

    @staticmethod
    def checkpoint() -> None:
        return None


def filter_occluded_text(native: Any, config: Any) -> None:
    """Verify buried-text candidates by rendering before paragraphs are found.

    BabelDOC marks glyphs that an opaque graphic may cover. Its own stage renders
    the page with and without them; only covered glyphs are removed, while
    visible text is still extracted. Without a render it cannot tell them apart.
    """
    from babeldoc.rust_callback_bridge import ServiceExecutor
    from babeldoc.rust_scan_service import ScanFileService

    executor = ServiceExecutor(
        ScanFileService(), 1, _NoCancellation(), record_requests=False
    )
    try:
        failure = native.filter_occluded(config, executor)
    finally:
        executor.close()
    if failure is not None:
        logger.warning(
            "Could not verify text that may be covered by graphics; "
            "extracting it for translation: %s",
            failure,
        )


class ParagraphFinder:
    def __init__(self, config):
        self.config = config

    def process(self, docs, *, _sync=True):
        # Import model output as well, allowing explicit deterministic layout
        # adapters in regression tests without substituting the native parser.
        if _sync:
            docs.sync()
        cfg = self.config
        filter_occluded_text(docs.native, cfg)
        docs.native.paragraphs(
            font_config(cfg.lang_out, cfg.primary_font_family),
            cfg.debug,
            cfg.split_short_lines,
            cfg.short_line_split_factor,
        )
        docs.refresh()


class StylesAndFormulas:
    def __init__(self, config):
        self.config = config

    def process(self, docs):
        cfg = self.config
        docs.native.styles(font_config(cfg.lang_out, cfg.primary_font_family))
        docs.refresh()


class Typesetting:
    def __init__(self, config):
        self.config = config

    def typesetting_document(self, docs, *, _refresh=True):
        cfg = self.config
        docs.sync(translating=True, debug=cfg.debug)
        docs.native.typeset(
            font_config(cfg.lang_out, cfg.primary_font_family), cfg.lang_out
        )
        if _refresh:
            docs.refresh()


class PDFCreater:
    def __init__(self, source, docs, config, mediabox):
        self.source, self.docs, self.config, self.mediabox = (
            source,
            docs,
            config,
            mediabox,
        )

    def write(self, config, *, _native_pages: list[int] | None = None):
        import pymupdf

        if _native_pages is None:
            self.docs.sync()
            selected = [int(page.page_number) for page in self.docs.page]
        else:
            selected = _native_pages
        raw = Path(config.get_working_file_path("native.pdf"))
        output = Path(config.get_working_file_path("native.mono.pdf"))
        self.docs.native.write(
            str(self.source),
            str(raw),
            font_config(config.lang_out, config.primary_font_family),
            config.debug,
        )
        with pymupdf.open(raw) as pdf:
            for xref, boxes in self.mediabox.items():
                if xref < pdf.xref_length() and pdf.xref_get_key(xref, "Type")[1] in {
                    "/Page",
                    "/Pages",
                }:
                    for name, value in boxes.items():
                        pdf.xref_set_key(xref, name, value)
            # Restore original page objects before removing any of them. MuPDF
            # also repairs the page tree and destinations during selection.
            if selected != list(range(len(pdf))):
                pdf.select(selected)
            pdf.subset_fonts(fallback=False)
            pdf.save(output, garbage=1, deflate=True)
        return SimpleNamespace(no_watermark_mono_pdf_path=output, mono_pdf_path=output)


# Only fuse the bridge-owned transitions. Subclasses, mocks, and replacements
# still receive the public stage calls with fully up-to-date mutable projections.
_LAYOUT_PROCESS = LayoutParser.process
_PARAGRAPH_INIT = ParagraphFinder.__init__
_PARAGRAPH_PROCESS = ParagraphFinder.process
_TYPESET_DOCUMENT = Typesetting.typesetting_document
_WRITER_INIT = PDFCreater.__init__
_WRITER_WRITE = PDFCreater.write


def can_chain_layout(docs, layout, finder_type) -> bool:
    return (
        type(docs) is Document
        and type(layout) is LayoutParser
        and getattr(layout.process, "__func__", None) is _LAYOUT_PROCESS
        and finder_type is ParagraphFinder
        and ParagraphFinder.__init__ is _PARAGRAPH_INIT
        and ParagraphFinder.process is _PARAGRAPH_PROCESS
    )


def can_chain_write(docs, typesetter, writer_type) -> bool:
    return (
        type(docs) is Document
        and type(typesetter) is Typesetting
        and getattr(typesetter.typesetting_document, "__func__", None)
        is _TYPESET_DOCUMENT
        and writer_type is PDFCreater
        and PDFCreater.__init__ is _WRITER_INIT
        and PDFCreater.write is _WRITER_WRITE
    )
