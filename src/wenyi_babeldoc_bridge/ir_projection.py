"""Project just the fields used by Wenyi policies from the 0.8 typed IR.

The native document owns the pools and draw payloads. Edits refer back to the
original entries, so a policy need not understand clipping, OCR or font streams
to move a glyph or a form without losing any of them.
"""

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import Any

from babeldoc.format.pdf.document_il import il_version_1 as il


@dataclass(slots=True)
class _Style(il.PdfStyle):
    # Policies compare styles by value; two equal font/size pairs can still
    # paint different colors. The actual graphic ops stay in the native pool.
    graphic_state_id: int = 0


@dataclass(slots=True)
class _Curve(il.PdfCurve):
    # Only the fraction fallback needs this fact; the writer keeps the path.
    horizontal_stroke_thickness: float | None = None


_SOURCE_RENDER_MODES = {
    "Fill": 0,
    "Stroke": 1,
    "FillThenStroke": 2,
    "Invisible": 3,
    "FillClip": 4,
    "StrokeClip": 5,
    "FillThenStrokeClip": 6,
    "ClipOnly": 7,
}


def _box(value):
    return il.Box(**value) if value is not None else None


def _bounds(box):
    return {k: getattr(box, k) for k in ("x", "y", "x2", "y2")} if box else None


def _scope(value):
    return 0 if value == "PageMainStream" else value["FormXobject"]["xobj_id"]


def _order(value):
    order = next(iter(value.values()))
    return order.get("order"), order["sub"]


def stroke_measurement(ir: dict) -> Callable[[dict], float | None]:
    """Report the painted thickness only for an ordinary, solid horizontal stroke."""

    @cache
    def widths() -> list[float | None]:
        # The append-only graphics history is shared. Inspect it once, and
        # only if there is a candidate line. Don't guess opacity, dash patterns
        # or widths from opaque graphics states.
        nodes: list[float | None] = []
        for node in ir["graphic_ops"]:
            parent = node["parent"]
            width = 1.0 if parent is None else nodes[parent]
            [(op, arg)] = node["op"].items()
            if width is not None:
                if op == "LineWidth":
                    width = arg
                elif op == "LineDash" and not arg["array"]:
                    pass
                elif op not in {
                    "LineCap",
                    "LineJoin",
                    "MiterLimit",
                    "StrokeGray",
                    "StrokeRgb",
                    "StrokeCmyk",
                    "FillGray",
                    "FillRgb",
                    "FillCmyk",
                    "TextRenderingMode",
                }:
                    width = None
            nodes.append(width)
        result = []
        for state in ir["graphic_states"]:
            if state == "Absent":
                result.append(None)
                continue
            tail = state["Chain"]["tail"]
            result.append(1.0 if tail is None else nodes[tail])
        return result

    def measure(raw: dict) -> float | None:
        path = raw["kind"].get("Path")
        box = raw["bounding_box"]
        if not (
            path
            and path["stroke_path"]
            and not path["fill_background"]
            and path["render_in_normal_mode"]
            and raw["clip"] is None
            and box["y"] == box["y2"]
            and box["x"] < box["x2"]
            and len(path["segments"]) == 2
            and "MoveTo" in path["segments"][0]
            and "LineTo" in path["segments"][1]
        ):
            return None
        _, b, c, d, _, _ = ir["curve_ctms"][raw["ctm"]]
        if b or c:  # Only an axis-aligned transform has this direct pen-height mapping.
            return None
        width = widths()[raw["graphic_state"]]
        return abs(d) * width if width is not None and width > 0 and d else None

    return measure


def _inline_stencil(image):
    # The fraction policy only examines small raw image masks. Leave arbitrary
    # images (and all original bytes) in the unmodified native form payload.
    if len(image["data"]) > 6144 or not any(
        key.lstrip("/") in ("IM", "ImageMask") for key, _ in image["params"]
    ):
        return None

    def primitive(value):
        kind, data = next(iter(value.items()))
        if kind == "Array":
            return [primitive(v) for v in data]
        if kind == "Keyword" and data in ("true", "false"):
            return data == "true"
        if kind in ("Int", "Real"):
            return data
        return None

    params = {k: primitive(v) for k, v in image["params"]}
    return il.PdfFormSubtype(
        pdf_inline_form=il.PdfInlineForm(
            image_parameters=json.dumps(params),
            form_data=base64.b64encode(bytes(image["data"])).decode("ascii"),
        )
    )


class PageProjection:
    def __init__(self, raw, fonts, measure_stroke, previous=None):
        self.raw = raw
        self.measure_stroke = measure_stroke
        # Keep strong references for the lifetime of a projection: policies
        # can remove objects and allocate new ones before sync.
        self.entries: dict[int, tuple[Any, dict]] = {}
        self.styles = [
            _Style(
                font_id=v["font_key"],
                font_size=v["font_size"],
                graphic_state_id=v["graphic_state"],
            )
            for v in raw["styles"]
        ]
        self.style_ids = {id(s): i for i, s in enumerate(self.styles)}
        self.old_glyphs = (
            previous.glyphs if previous and "formulas" not in previous.raw else {}
        )
        self.glyphs = {}
        self.formulas: dict[int, il.PdfFormula] = {}
        self.formula_ids: dict[int, int] = {}
        self.replacements: dict[int, tuple[dict, int]] = {}
        self.next_paragraph_id = 1 + max(
            (p["id"] for p in raw.get("paragraphs", [])), default=0
        )
        self.page = il.Page(
            page_number=raw["page_number"],
            cropbox=il.Cropbox(box=_box(raw["cropbox"])),
            mediabox=il.Mediabox(box=_box(raw["cropbox"])),
            pdf_font=[fonts[i] for i in raw["fonts"]],
            pdf_xobject=[
                il.PdfXobject(
                    xobj_id=x["xobj_id"],
                    xref_id=x["xref_id"],
                    box=_box(x.get("bounding_box")),
                    pdf_font=[fonts[i] for i in x["fonts"]],
                )
                for x in raw["xobjects"]
            ],
            page_layout=[
                il.PageLayout(
                    id=v["id"],
                    box=_box(v["bounding_box"]),
                    class_name=v.get("class_name"),
                )
                for v in raw["layouts"]
            ],
            pdf_form=[self.form(f) for f in raw["forms"]],
            pdf_curve=[self.curve(c) for c in raw["curves"]],
            pdf_character=[self.char(c) for c in raw["ungrouped_characters"]],
        )
        old = previous.page.pdf_paragraph if previous else []
        for i, row in enumerate(raw.get("paragraphs", [])):
            # Preserve the Python references held by link plans and row groups.
            p = old[i] if i < len(old) else il.PdfParagraph()
            origin = row["origin"].get("DocumentText", {})
            p.debug_id = origin.get("debug_id")
            p.layout_id = origin.get("layout_id")
            p.layout_label = origin.get("raw_layout_label")
            p.unicode = row["unicode"]
            p.box = _box(row["bounding_box"])
            p.pdf_style = self.style(row["style"])
            p.vertical = row.get("vertical", False)
            p.first_line_indent = row.get("first_line_indent", False)
            p.xobj_id = _scope(row["scope"])
            p.render_order = row["render_order"]
            p.pdf_paragraph_composition = [self.composition(c) for c in row["content"]]
            self.remember(p, row)
            self.page.pdf_paragraph.append(p)
        self.old_glyphs = {}

    def remember(self, obj, raw):
        self.entries[id(obj)] = obj, raw
        return obj

    def source(self, obj):
        return self.entries[id(obj)][1]

    def record_translation(self, original, replacements) -> None:
        # Keep the upstream ID on the first row. Later rows need *new* IDs,
        # not the IDs of following paragraphs (debug rectangles refer to them).
        source = self.source(original)
        for index, p in enumerate(replacements):
            native_id = source["id"] if index == 0 else self.next_paragraph_id
            if index:
                self.next_paragraph_id += 1
            self.replacements[id(p)] = source, native_id

    def style(self, index):
        return self.styles[index] if index is not None else None

    def style_id(self, style):
        return self.style_ids[id(style)] if style is not None else None

    def char(self, raw):
        kind, data = next(iter(raw["payload"].items()))
        order, sub = _order(raw["render_order"])
        scope = _scope(data.get("scope", "PageMainStream"))
        cid = data.get("cid", data.get("gid"))
        key = scope, order, sub, cid
        text = " "
        if kind == "SourceGlyph":
            decode = data["decode"]
            text = (
                decode["Decoded"]["text"]
                if "Decoded" in decode
                else f"(cid:{decode['FallbackCid']['cid']})"
            )
        elif kind == "RenderedGlyph":
            text = data["char_unicode"]
        c = self.old_glyphs.get(key) if text.strip() and order is not None else None
        if c is None:
            c = il.PdfCharacter()
        c.pdf_style = self.style(raw["style"])
        c.box = _box(raw["bounding_box"])
        c.visual_bbox = (
            il.VisualBbox(box=_box(data["visual_bbox"]))
            if "visual_bbox" in data
            else None
        )
        c.render_order, c.sub_render_order = order, sub
        c.char_unicode, c.pdf_character_id, c.xobj_id = text, cid, scope
        c.advance, c.vertical, c.scale = raw["advance"], raw["vertical"], raw["scale"]
        c.visual_roundtrip_text_render_mode = (
            _SOURCE_RENDER_MODES[data["render_mode"]] if kind == "SourceGlyph" else None
        )
        c.formula_layout_id, c.debug_info = (
            raw.get("formula_layout_id"),
            raw["is_debug_overlay"],
        )
        if text.strip() and order is not None:
            self.glyphs[key] = c
        return self.remember(c, raw)

    def curve(self, raw):
        return self.remember(
            _Curve(
                box=_box(raw["bounding_box"]),
                xobj_id=_scope(raw["scope"]),
                render_order=_order(raw["render_order"])[0],
                horizontal_stroke_thickness=self.measure_stroke(raw),
            ),
            raw,
        )

    def form(self, raw):
        image = raw["payload"].get("InlineImage")
        return self.remember(
            il.PdfForm(
                box=_box(raw["bounding_box"]),
                pdf_form_subtype=_inline_stencil(image) if image else None,
                xobj_id=_scope(raw["scope"]),
                render_order=_order(raw["render_order"])[0],
            ),
            raw,
        )

    def formula(self, raw):
        return self.remember(
            il.PdfFormula(
                box=_box(raw["bounding_box"]),
                pdf_character=[self.char(c) for c in raw["characters"]],
                pdf_curve=[self.curve(c) for c in raw["curves"]],
                pdf_form=[self.form(f) for f in raw["forms"]],
                x_offset=raw["x_offset"],
                y_offset=raw["y_offset"],
                x_advance=raw["x_advance"],
                is_corner_mark="CornerMark" in raw["protection_reasons"],
            ),
            raw,
        )

    def composition(self, item):
        kind, data = next(iter(item.items()))
        comp = il.PdfParagraphComposition()
        if kind == "Formula":
            index = data["id"]
            if index not in self.formulas:
                formula = self.formula(self.raw["formulas"][index])
                self.formulas[index] = formula
                self.formula_ids[id(formula)] = index
            comp.pdf_formula = self.formulas[index]
        elif kind == "RenderedCharacter":
            comp.pdf_character = self.char(data["value"])
        else:
            v = data["value"]
            chars = [self.char(c) for c in v["characters"]]
            if kind == "Line":
                comp.pdf_line = il.PdfLine(
                    box=_box(v["bounding_box"]), pdf_character=chars
                )
            elif kind == "StyledSourceText":
                comp.pdf_same_style_characters = il.PdfSameStyleCharacters(
                    box=_box(v["bounding_box"]),
                    pdf_style=self.style(v["style"]),
                    pdf_character=chars,
                )
            else:
                raise ValueError(f"Unknown paragraph content: {kind}")
        return comp

    def encode_char(self, c):
        raw = self.source(c)
        tag, order = next(iter(raw["render_order"].items()))
        if order["sub"] == c.sub_render_order:
            return raw
        return {**raw, "render_order": {tag: {**order, "sub": c.sub_render_order}}}

    def encode_formula(self, f):
        return dict(
            bounding_box=_bounds(f.box),
            characters=[self.encode_char(c) for c in f.pdf_character],
            curves=[self.source(c) for c in f.pdf_curve],
            forms=[self.source(v) for v in f.pdf_form],
            x_offset=f.x_offset,
            y_offset=f.y_offset,
            x_advance=f.x_advance,
            protection_reasons=[],
        )

    def encode(self, stage, translating, debug):
        raw, page = self.raw, self.page
        if stage == "Layout":
            return {
                **raw,
                "layouts": [
                    dict(id=v.id, bounding_box=_bounds(v.box), class_name=v.class_name)
                    for v in page.page_layout
                ],
            }
        formulas = list(raw["formulas"])
        formula_ids = dict(self.formula_ids)

        def encode_comp(comp):
            if (f := comp.pdf_formula) is not None:
                index = formula_ids.get(id(f))
                if index is None:
                    index = len(formulas)
                    formula_ids[id(f)] = index
                    formulas.append(self.encode_formula(f))
                elif f.y_offset != formulas[index]["y_offset"]:
                    # Only v3 recovery can adjust an existing entry's baseline.
                    formulas[index] = {**formulas[index], "y_offset": f.y_offset}
                return {"Formula": {"id": index}}
            if (run := comp.pdf_same_style_unicode_characters) is not None:
                return {
                    "TranslatedText": {
                        "value": {
                            "style": self.style_id(run.pdf_style),
                            "unicode": run.unicode,
                        }
                    }
                }
            if (char := comp.pdf_character) is not None:
                return {"RenderedCharacter": {"value": self.encode_char(char)}}
            if (run := comp.pdf_same_style_characters) is not None:
                return {
                    "StyledSourceText": {
                        "value": dict(
                            style=self.style_id(run.pdf_style),
                            bounding_box=_bounds(run.box),
                            characters=[self.encode_char(c) for c in run.pdf_character],
                        )
                    }
                }
            raise ValueError("Cannot import unknown paragraph content")

        paragraphs = []
        for p in page.pdf_paragraph:
            # Row splitting records provenance explicitly; neither debug IDs
            # nor paragraph text are a unique source identifier.
            replacement = self.replacements.get(id(p))
            original = replacement[0] if replacement else self.source(p)
            content = [encode_comp(c) for c in p.pdf_paragraph_composition]
            row = {
                **original,
                "bounding_box": _bounds(p.box),
                "content": content,
                "style": self.style_id(p.pdf_style),
                "unicode": p.unicode,
            }
            if translating:
                row.update(
                    id=replacement[1] if replacement else original["id"],
                    first_line_indent=p.first_line_indent,
                    source_content=original["content"],
                    edited=replacement is not None,
                )
            paragraphs.append(row)
        result = {
            **raw,
            "formulas": formulas,
            "paragraphs": paragraphs,
            "forms": [self.source(f) for f in page.pdf_form],
            "curves": [self.source(c) for c in page.pdf_curve],
            "ungrouped_characters": [self.encode_char(c) for c in page.pdf_character],
        }
        if translating and not debug:
            result.update(debug_labels=[], debug_rectangles=[])
        return result


def project_fonts(raw):
    return [
        il.PdfFont(
            font_id=v["source_key"],
            name=v["name"],
            xref_id=v["xref_id"],
            encoding_length=v["encoding_length"],
            type3_em_height=v["type3_em_height"],
            font_subtype=v["font_subtype"],
            **v["style_flags"],
        )
        for v in raw
    ]
