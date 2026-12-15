"""Read original glyphs, their source offsets and geometry from the projected IL.

Layout repair before paragraph finding and the paragraph policies after it
both use these helpers; this module depends on neither.
"""

from __future__ import annotations

import unicodedata
from typing import Any


def composition_characters(composition: Any) -> list[Any]:
    for name in ("pdf_formula", "pdf_same_style_characters", "pdf_line"):
        value = getattr(composition, name, None)
        if value is not None:
            return list(value.pdf_character or [])
    char = getattr(composition, "pdf_character", None)
    return [char] if char is not None else []


def normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def source_characters(
    para: Any, offsets: dict[int, tuple[int, int]] | None = None
) -> list[tuple[int, int, int, Any]]:
    """Map original glyphs to the exact exported Unicode, allowing inferred spaces only."""
    source = para.unicode or ""
    cursor = 0
    result = []
    for index, composition in enumerate(para.pdf_paragraph_composition or []):
        for char in composition_characters(composition):
            text = normalized(char.char_unicode or "")
            if not text.strip():
                continue
            if offsets is not None:
                if id(char) not in offsets:
                    raise ValueError(
                        "PDF inline glyph lost its original source identity"
                    )
                start, end = offsets[id(char)]
                result.append((index, start, end, char))
                continue
            start = source.find(text, cursor)
            if start < 0 or source[cursor:start].strip():
                raise ValueError(
                    "Cannot map PDF inline objects to paragraph source; "
                    "the original IL and source text disagree"
                )
            end = start + len(text)
            result.append((index, start, end, char))
            cursor = end
    if offsets is None and result and source[cursor:].strip():
        raise ValueError("Unmapped PDF paragraph source after the last original glyph")
    return result


def source_glyph_offsets(para: Any) -> dict[int, tuple[int, int]]:
    """Capture reading-order offsets before StylesAndFormulas regroups glyphs."""
    return {id(char): (start, end) for _, start, end, char in source_characters(para)}


def box_rect(box: Any) -> tuple[float, float, float, float]:
    return box.x, box.y, box.x2, box.y2


def visible_rect(char: Any) -> tuple[float, float, float, float]:
    return box_rect(
        getattr(getattr(char, "visual_bbox", None), "box", None) or char.box
    )


def paints_text(char: Any) -> bool:
    """Invisible and clip-only source glyphs are not geometric ink evidence."""
    return getattr(char, "visual_roundtrip_text_render_mode", None) not in (3, 7)
