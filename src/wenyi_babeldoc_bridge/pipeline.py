"""Load the pinned BabelDOC engine and build its configuration (AGPL side only)."""

from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any


def require_babeldoc() -> dict[str, Any]:
    if babeldoc_version() != "0.8.2":
        raise RuntimeError("This bridge requires BabelDOC 0.8.2; reinstall the bridge")
    try:
        # Initialize high_level before the IL helpers to avoid circular imports.
        from babeldoc.docvision.doclayout import DocLayoutModel
        from babeldoc.format.pdf import high_level as hl
        from babeldoc.format.pdf.document_il.il_version_1 import (
            Box,
            PdfFormula,
            PdfParagraphComposition,
            PdfSameStyleUnicodeCharacters,
        )
        from babeldoc.format.pdf.document_il.il_version_1 import Document as ILDocument
        from babeldoc.format.pdf.document_il.xml_converter import XMLConverter
        from babeldoc.format.pdf.translation_config import (
            TranslationConfig,
            WatermarkOutputMode,
        )
        from babeldoc.translator.translator import BaseTranslator
        from pymupdf import Document

        from wenyi_babeldoc_bridge import _native
        from wenyi_babeldoc_bridge.native import (
            LayoutParser,
            ParagraphFinder,
            PDFCreater,
            StylesAndFormulas,
            Typesetting,
            parse_prepared_pdf,
        )
    except ImportError as error:
        raise RuntimeError(
            "BabelDOC or the bridge native extension is missing; "
            "install a platform wheel or build with Rust from source"
        ) from error
    if _native.BABELDOC_VERSION != babeldoc_version():
        raise RuntimeError("Bridge native extension and BabelDOC versions disagree")

    return {
        "hl": hl,
        "DocLayoutModel": DocLayoutModel,
        "PDFCreater": PDFCreater,
        "Box": Box,
        "PdfFormula": PdfFormula,
        "PdfParagraphComposition": PdfParagraphComposition,
        "PdfSameStyleUnicodeCharacters": PdfSameStyleUnicodeCharacters,
        "DocumentIL": ILDocument,
        "LayoutParser": LayoutParser,
        "ParagraphFinder": ParagraphFinder,
        "StylesAndFormulas": StylesAndFormulas,
        "Typesetting": Typesetting,
        "XMLConverter": XMLConverter,
        "parse_prepared_pdf": parse_prepared_pdf,
        "TranslationConfig": TranslationConfig,
        "WatermarkOutputMode": WatermarkOutputMode,
        "BaseTranslator": BaseTranslator,
        "Document": Document,
    }


def identity_translator(BaseTranslator):
    class IdentityTranslator(BaseTranslator):
        name = "identity"

        def __init__(self):
            super().__init__("en", "zh-CN", ignore_cache=True)

        def do_translate(self, text, rate_limit_params=None):
            return text

        def do_llm_translate(self, text, rate_limit_params=None):
            raise NotImplementedError

    return IdentityTranslator()


def babeldoc_version() -> str:
    try:
        return version("babeldoc")
    except PackageNotFoundError:
        return "unknown"


def debug_enabled() -> bool:
    """Return whether BabelDOC should paint layout overlay boxes.

    LayoutParser stores debug rectangles and class-name labels (``plain text``,
    ``title``, ``figure_caption``, …) on the IL when extract ran with debug on.
    PDFCreater still typesets those labels unless we strip them. Shipped
    fillback PDFs keep this off. Set ``WENYI_BABELDOC_DEBUG=1`` to show
    paragraph/layout boxes and role labels while diagnosing typesetting.
    """
    raw = os.environ.get("WENYI_BABELDOC_DEBUG", "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def build_translation_config(
    bb: dict[str, Any],
    *,
    pdf_path: Path,
    pages_spec: str | None,
    out_dir: Path,
    work_dir: Path,
    load_layout_model: bool,
) -> tuple[Any, Any]:
    # TranslationConfig auto-loads a model when passed None, including recovery.
    # A truthy sentinel keeps restored sessions independent of model availability.
    model = object()
    if load_layout_model:
        try:
            model = bb["DocLayoutModel"].load_onnx()
        except Exception:
            model = bb["DocLayoutModel"].load_available()

    cfg = bb["TranslationConfig"](
        translator=identity_translator(bb["BaseTranslator"]),
        input_file=pdf_path,
        lang_in="en",
        lang_out="zh-CN",
        doc_layout_model=model,
        output_dir=out_dir,
        working_dir=work_dir,
        debug=debug_enabled(),
        skip_translation=True,
        pages=pages_spec,
        no_dual=True,
        watermark_output_mode=bb["WatermarkOutputMode"].NoWatermark,
        ocr_mode="off",
        # Delete only glyphs that a render proves are covered, so hidden text is
        # neither translated nor left in the output text layer.
        remove_occluded_text=True,
        auto_extract_glossary=False,
        only_include_translated_page=True,
    )
    pm = bb["hl"].ProgressMonitor(bb["hl"].get_translation_stage(cfg))
    cfg.progress_monitor = pm
    return cfg, pm
