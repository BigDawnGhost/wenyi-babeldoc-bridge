"""Font evidence not supplied by the pinned native formula classifier."""

import re
from collections.abc import Sequence
from typing import Any

# Publisher-specific math faces used in PDFs without a formula layout.
# Do not use broad Math/Symbol/TeX matches here: native StylesAndFormulas
# already applies its own font rules, including explicit body-font exclusions.
_PUBLISHER_MATH = re.compile(
    r"(?:AdvPSM[PI]\d*|AdvSPSMI\d*|AdvPSMSAM\d*|AdvP4C4E[\da-f]*)(?:$|[ -])", re.I
)


def fallback_font_ids(fonts: Sequence[Any]) -> set[str]:
    return {
        font.font_id
        for font in fonts
        if _PUBLISHER_MATH.match((getattr(font, "name", None) or "").rsplit("+", 1)[-1])
    }


def fallback_fonts_by_scope(page: Any) -> dict[int, set[str]]:
    """An XObject can override the same font alias in its parent page."""
    base = fallback_font_ids(page.pdf_font)
    scopes = {0: base}
    for obj in getattr(page, "pdf_xobject", ()):
        local = obj.pdf_font
        scopes[obj.xobj_id] = base.difference(
            f.font_id for f in local
        ) | fallback_font_ids(local)
    return scopes
