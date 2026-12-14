"""Recognize math accent glyphs, including wide accents named by a PDF encoding.

Layout repair before paragraph finding and math mark attachment after it both
use these checks; this module depends on neither.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Any

# These are accent candidates, not replacements for the original PDF glyphs.
ACCENTS = frozenset(
    unicodedata.normalize("NFKC", char).strip() for char in "^ˆ~˜ˉ¯˙¨ˇ˘"
)
# TeX math extension fonts can draw one of these glyphs at a code whose
# Unicode fallback is an ordinary letter. Trust explicit PDF glyph names,
# not a font-name or letter substitution.
_WIDE_ACCENTS = {
    "hatwide": "^",
    "hatwider": "^",
    "hatwiderr": "^",
    "tildewide": "~",
    "tildewider": "~",
    "tildewiderr": "~",
}
_INDIRECT_REFERENCE = re.compile(r"([0-9]+)\s+[0-9]+\s+R")
_DIFFERENCE_TOKEN = re.compile(r"/([^\s()<>\[\]{}/%]*)|([+-]?[0-9]+)|\S")


def _font_scopes(page: Any) -> Iterator[tuple[int, list[Any]]]:
    yield 0, page.pdf_font
    for obj in page.pdf_xobject:
        yield obj.xobj_id, obj.pdf_font


def _wide_accents_from_differences(value: str) -> dict[int, str]:
    value = value.strip()
    if not (value.startswith("[") and value.endswith("]")):
        return {}
    # MuPDF serializes the array without comments, possibly without spaces
    # between names. Reject unexpected tokens rather than salvaging part of a
    # malformed encoding.
    code = -1
    named: dict[int, str] = {}
    for token in _DIFFERENCE_TOKEN.finditer(value, 1, len(value) - 1):
        name, start = token.groups()
        if start is not None:
            try:
                code = int(start)
            except ValueError:
                return {}
            if not 0 <= code <= 255:
                return {}
        elif name is None or not 0 <= code <= 255:
            return {}
        else:
            if accent := _WIDE_ACCENTS.get(name):
                named[code] = accent
            else:
                named.pop(code, None)
            code += 1
    return named


def encoded_math_accents(pdf: Any, pages: list[Any]) -> dict[int, dict[int, str]]:
    """Read explicit wide accent codes from the PDF that owns the IL font xrefs."""
    xrefs = {
        font.xref_id
        for page in pages
        for _, fonts in _font_scopes(page)
        for font in fonts
        if font.xref_id and font.xref_id > 0
    }
    accents = {}
    for xref in xrefs:
        try:
            kind, value = pdf.xref_get_key(xref, "Encoding/Differences")
            if kind == "xref":
                reference = _INDIRECT_REFERENCE.fullmatch(value)
                if reference is None:
                    continue
                target = int(reference[1])
                if not 0 < target < pdf.xref_length():
                    continue
                value = pdf.xref_object(target)
            elif kind != "array":
                continue
        except (ValueError, RuntimeError):
            # A missing or unreadable object is not evidence of a wide accent.
            continue
        if named := _wide_accents_from_differences(value):
            accents[xref] = named
    return accents


def glyph_text(char: Any) -> str:
    return unicodedata.normalize("NFKC", char.char_unicode or "").strip()


def mark_text(
    page: Any, encoded_accents: dict[int, dict[int, str]] | None
) -> Callable[[Any], str]:
    if not encoded_accents:
        return glyph_text
    encoded_fonts = {
        (context, font.font_id): encoded_accents[font.xref_id]
        for context, fonts in _font_scopes(page)
        for font in fonts
        if font.xref_id in encoded_accents
    }

    def text_of(char: Any) -> str:
        text = glyph_text(char)
        codes = encoded_fonts.get((char.xobj_id, char.pdf_style.font_id))
        code = getattr(char, "pdf_character_id", None)
        if codes and code is not None and text not in ACCENTS:
            return codes.get(code, text)
        return text

    return text_of


def math_accent_checker(pdf: Any, page: Any) -> Callable[[Any], bool]:
    """Check PDF glyph names lazily when layout finds plausible accent geometry."""

    @lru_cache(maxsize=1)
    def encoded_text() -> Callable[[Any], str]:
        return mark_text(page, encoded_math_accents(pdf, [page]))

    def is_accent(char: Any) -> bool:
        return glyph_text(char) in ACCENTS or encoded_text()(char) in ACCENTS

    return is_accent
