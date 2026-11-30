"""Projection edits keep the identity used by native debug/layout references."""

import json
import unittest
from copy import copy
from types import SimpleNamespace as NS
from unittest.mock import Mock

from wenyi_babeldoc_bridge.ir_projection import stroke_measurement
from wenyi_babeldoc_bridge.math_fonts import fallback_fonts_by_scope
from wenyi_babeldoc_bridge.native import Document


class ProjectionTests(unittest.TestCase):
    def test_only_an_unclipped_solid_horizontal_stroke_has_known_pen_thickness(self):
        move = {"MoveTo": {"x": 1, "y": 2}}
        line = {"LineTo": {"x": 7, "y": 2}}
        path = dict(
            segments=[move, line],
            stroke_path=True,
            fill_background=False,
            render_in_normal_mode=True,
        )
        stroke: dict = dict(
            kind={"Path": path},
            bounding_box=dict(x=1, y=2, x2=7, y2=2),
            clip=None,
            graphic_state=0,
            ctm=0,
        )
        measure = stroke_measurement(
            dict(
                graphic_ops=[
                    {"parent": None, "op": {"LineWidth": 0.2}},
                    {"parent": 0, "op": {"ExtGState": {"name": "unknown-opacity"}}},
                    {"parent": 0, "op": {"LineDash": {"array": [1, 2], "phase": 0}}},
                ],
                graphic_states=[{"Chain": {"tail": n}} for n in range(3)],
                curve_ctms=[[2.0, 0.0, 0.0, 3.0, 0.0, 0.0]],
            )
        )
        self.assertAlmostEqual(measure(stroke) or 0, 0.6)
        for change in (
            {"graphic_state": 1},
            {"graphic_state": 2},
            {"clip": 0},
            {"kind": {"Shading": {"name": "bg"}}},
            {"kind": {"Path": {**path, "fill_background": True}}},
            {
                "kind": {"Path": {**path, "segments": [move, line, line]}}
            },  # e.g. a radical
            {"bounding_box": {**stroke["bounding_box"], "y2": 2.3}},
        ):
            with self.subTest(change=change):
                self.assertIsNone(measure({**stroke, **change}))

    def test_fallback_font_alias_is_local_to_its_drawing_scope(self):
        # Do not treat an XObject's body font as math merely because the page
        # or another XObject uses the same PDF resource alias for a math font.
        math = NS(font_id="F1", name="ABCDEF+AdvPSMI")
        body = NS(font_id="F1", name="ITCSymbolStd")
        page = NS(
            pdf_font=[math],
            pdf_xobject=[NS(xobj_id=1, pdf_font=[body]), NS(xobj_id=2, pdf_font=[])],
        )
        self.assertEqual(
            fallback_fonts_by_scope(page),
            {0: {"F1"}, 1: set(), 2: {"F1"}},
        )

    def test_split_rows_do_not_shift_the_ids_of_later_native_paragraphs(self):
        box = dict(x=0.0, y=0.0, x2=100.0, y2=12.0)
        page = {
            "page_number": 0,
            "cropbox": box,
            "fonts": [],
            "styles": [],
            "formulas": [],
            "xobjects": [],
            "ungrouped_characters": [],
            "forms": [],
            "curves": [],
            "layouts": [],
            "debug_labels": [],
            "debug_rectangles": [
                {"geometry": {"TrackParagraphY": {"paragraph_id": 2}}}
            ],
            "paragraphs": [
                dict(
                    id=i,
                    origin={"DocumentText": {}},
                    unicode="Source",
                    style=None,
                    bounding_box=box,
                    scope="PageMainStream",
                    render_order=i,
                    content=[],
                )
                for i in (1, 2)
            ],
        }
        native = Mock()
        native.artifact.return_value = json.dumps(
            {
                "Styles": {
                    "fonts": [],
                    "page_objects": [10],
                    "pages": [page],
                }
            }
        )
        docs = Document(native)
        paragraphs = docs.page[0].pdf_paragraph
        first, second = paragraphs
        replacements = [copy(first) for _ in range(3)]
        docs.record_translation(0, first, replacements)
        paragraphs[:] = [*replacements, second]
        docs.sync(translating=True, debug=True)
        encoded = json.loads(native.replace_artifact.call_args.args[0])["Translation"][
            "pages"
        ][0]
        self.assertEqual([p["id"] for p in encoded["paragraphs"]], [1, 3, 4, 2])
        self.assertEqual(
            [p["edited"] for p in encoded["paragraphs"]], [True, True, True, False]
        )
        self.assertEqual(encoded["debug_rectangles"], page["debug_rectangles"])
