"""Synthetic glyph regressions for immutable mathematical objects."""

from __future__ import annotations

import hashlib
import unicodedata
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from wenyi_babeldoc_bridge.annotations import (
    inject_aligned_translation,
    validate_annotation_placements,
)
from wenyi_babeldoc_bridge.math_fonts import fallback_font_ids
from wenyi_babeldoc_bridge.protected_objects import prepare_protected_annotations


class ProtectedObjectTests(unittest.TestCase):
    def paragraph(self, text, *, math_letters="g"):
        base = NS(font_id="body", font_size=12)
        chars = [
            NS(
                char_unicode=c,
                box=NS(x=i, y=10, x2=i + 1, y2=22),
                pdf_style=NS(
                    font_id="math" if c in math_letters else "body", font_size=12
                ),
            )
            for i, c in enumerate(text)
        ]
        para = NS(
            unicode=text,
            pdf_style=base,
            pdf_paragraph_composition=[NS(pdf_line=NS(pdf_character=chars))],
        )
        fonts = fallback_font_ids([NS(font_id="math", name="ABCDEF+AdvPSMP10")])
        bb = {
            "PdfParagraphComposition": NS,
            "PdfSameStyleUnicodeCharacters": NS,
            "PdfFormula": NS,
            "PdfSameStyleCharacters": NS,
            "Box": NS,
        }
        return para, chars, fonts, bb

    def test_native_prose_is_not_reclassified_by_broad_font_substrings(self):
        for name in ("GlosaMath Book", "ABCDEF+ITCSymbolStd", "NewCM10-Regular"):
            with self.subTest(font=name):
                para, _, _, bb = self.paragraph("Ordinary prose.", math_letters="")
                original = para.pdf_paragraph_composition
                source, items, _ = prepare_protected_annotations(
                    para,
                    [],
                    fallback_fonts=fallback_font_ids([NS(font_id="body", name=name)]),
                    bb=bb,
                )
                self.assertEqual(source, "Ordinary prose.")
                self.assertEqual(items, [])
                self.assertIs(para.pdf_paragraph_composition, original)

        # This publisher's math family is not covered by native classification.
        para, _, _, bb = self.paragraph("Keep g.", math_letters="g")
        source, items, _ = prepare_protected_annotations(
            para,
            [],
            fallback_fonts=fallback_font_ids(
                [NS(font_id="math", name="ABCDEF+AdvPSMI")]
            ),
            bb=bb,
        )
        self.assertEqual(source, "Keep .")
        self.assertEqual([a["object_source"] for a in items], ["g"])

    def test_intact_native_formula_keeps_composition_order_and_geometry(self):
        para, chars, fonts, bb = self.paragraph("Use x<1 now.", math_letters="")
        native = NS(
            pdf_character=chars[4:7], box=chars[4].box, x_offset=1.5, y_offset=3
        )
        composition = NS(pdf_formula=native)
        original = [
            NS(pdf_line=NS(pdf_character=chars[:4])),
            composition,
            NS(pdf_line=NS(pdf_character=chars[7:])),
        ]
        para.pdf_paragraph_composition = original
        # No need even to construct a bridge formula for this object.
        del bb["PdfFormula"]
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "Use  now.")
        [item] = [i for i in items if i.get("protected")]
        self.assertEqual((item["composition_index"], item["object_source"]), (1, "x<1"))
        self.assertTrue(
            all(
                a is b
                for a, b in zip(original, para.pdf_paragraph_composition, strict=True)
            )
        )
        self.assertEqual((native.x_offset, native.y_offset), (1.5, 3))

    def test_describing_native_bar_never_changes_its_carrier_or_baseline(self):
        for thickness, reference in ((0.4, "d/2"), (None, "d 2")):
            with self.subTest(known_stroke=thickness):
                para, chars, fonts, bb = self.paragraph("Use d 2 now.", math_letters="")
                d, two = chars[4], chars[6]
                for char, y, order in ((d, 14, 20), (two, 7, 22)):
                    char.box = NS(x=4, x2=8, y=y, y2=y + 5)
                    char.pdf_style.font_size = 8
                    char.render_order, char.xobj_id, char.vertical = order, 0, False
                bar = NS(
                    box=NS(x=4, x2=8, y=13, y2=13),
                    horizontal_stroke_thickness=thickness,
                    render_order=21,
                    xobj_id=0,
                )
                native = NS(
                    pdf_character=[d, two],
                    pdf_curve=[bar],
                    box=NS(x=4, y=7, x2=8, y2=19),
                    x_offset=1.5,
                    y_offset=2.5,
                    x_advance=4.5,
                )
                para.pdf_paragraph_composition = [
                    NS(pdf_line=NS(pdf_character=chars[:4])),
                    NS(pdf_formula=native),
                    NS(pdf_line=NS(pdf_character=chars[7:])),
                ]
                comps = para.pdf_paragraph_composition
                del bb["PdfFormula"]
                source, items, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertEqual(source, "Use  now.")
                [item] = items
                self.assertEqual(
                    (item["composition_index"], item["object_source"]), (1, reference)
                )
                self.assertIs(para.pdf_paragraph_composition, comps)
                self.assertIs(comps[1].pdf_formula.pdf_curve[0], bar)
                self.assertEqual(
                    (native.x_offset, native.y_offset, native.x_advance),
                    (1.5, 2.5, 4.5),
                )

    def test_math_font_glyph_and_relation_are_one_original_object(self):
        para, chars, fonts, bb = self.paragraph("We wish |g|<1.")
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        objects = [item for item in items if item.get("protected")]
        self.assertEqual(len(objects), 1)
        self.assertEqual(source, "We wish .")
        item = objects[0]
        self.assertEqual(item["object_source"], "|g|<1")
        self.assertEqual(item["mode"], "point")
        rows = [
            dict(
                id=item["id"],
                mode="point",
                target_start=2,
                target_end=2,
                target_order=0,
                status="aligned",
            )
        ]
        plan = inject_aligned_translation(bb, para, "希望。", items, rows)
        frozen = para.pdf_paragraph_composition[1].pdf_formula.pdf_character
        self.assertIs(frozen[1], chars[9])
        self.assertEqual("".join(row[0] for row in plan), "希望|g|<1。")
        self.assertEqual(frozen[1].pdf_style.font_id, "math")

    def test_coefficient_and_superscript_keep_an_unseeded_variable_run_together(self):
        for variables in ("xy", "αβγ"):
            with self.subTest(variables=variables):
                tex = f"−3{variables}4"
                para, chars, fonts, bb = self.paragraph(
                    f"Evaluate {tex}.", math_letters="34"
                )
                term = chars[9:-1]
                term[-1].pdf_style.font_size = 9
                term[-1].box.y += 4

                source, items, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertEqual(source, "Evaluate .")
                [item] = [a for a in items if a.get("protected")]
                self.assertEqual(item["object_source"], tex)
                formula = para.pdf_paragraph_composition[
                    item["composition_index"]
                ].pdf_formula
                self.assertEqual(
                    [id(c) for c in formula.pdf_character], [id(c) for c in term]
                )

    def test_prose_and_disconnected_variable_runs_stay_editable(self):
        for expression, disconnected in (
            ("g and h", None),
            ("−3xy4", "baseline"),
            ("−3xy4", "letter gap"),
            ("−3xy4", "context"),
            ("−3 xy4", None),
            ("−3xy 4", None),
            ("3xy4", "no left evidence"),
            ("−3xy4", "no right evidence"),
        ):
            with self.subTest(expression=expression, disconnected=disconnected):
                math_letters = {
                    "no left evidence": "4gh",
                    "no right evidence": "3gh",
                }.get(disconnected or "", "34gh")
                para, chars, fonts, bb = self.paragraph(
                    f"Use {expression}.", math_letters=math_letters
                )
                if expression.endswith("4"):
                    chars[-2].pdf_style.font_size = 9
                    if disconnected != "baseline":
                        chars[-2].box.y += 4
                    if disconnected == "letter gap":
                        for char in chars[7:]:
                            char.box.x += 5
                            char.box.x2 += 5
                    if disconnected == "context":
                        chars[-2].xobj_id = 1
                source, _, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertIn("and" if expression.startswith("g") else "xy", source)

    def test_cjk_prose_adjacent_to_math_remains_translatable(self):
        for text, expected in (
            ("当x<1时继续。", "当时继续。"),
            ("当x<1时，继续。", "当时，继续。"),
            ("値x<1なら進む。", "値なら進む。"),
            ("값x<1이면 계속한다.", "값이면 계속한다."),
        ):
            for math_letters in ("x", ""):
                with self.subTest(text=text, math_letters=math_letters):
                    para, chars, fonts, bb = self.paragraph(
                        text, math_letters=math_letters
                    )
                    para.unicode = unicodedata.normalize("NFKC", text)
                    source, items, boundaries = prepare_protected_annotations(
                        para, [], fallback_fonts=fonts, bb=bb
                    )
                    self.assertEqual(source, unicodedata.normalize("NFKC", expected))
                    self.assertEqual(len(boundaries), len(para.unicode) + 1)
                    self.assertEqual(boundaries[1:5], (1, 1, 1, 1))
                    [item] = [item for item in items if item.get("protected")]
                    self.assertEqual(item["source_start"], 1)
                    self.assertEqual(item["object_source"], "x<1")
                    frozen = para.pdf_paragraph_composition[
                        item["composition_index"]
                    ].pdf_formula.pdf_character
                    self.assertEqual(
                        [id(char) for char in frozen],
                        [id(char) for char in chars[1:4]],
                    )
                    plan = inject_aligned_translation(
                        bb,
                        para,
                        "Continue when .",
                        items,
                        [
                            {
                                "id": item["id"],
                                "mode": "point",
                                "target_start": 14,
                                "target_end": 14,
                                "status": "aligned",
                            }
                        ],
                    )
                    self.assertEqual(
                        "".join(row[0] for row in plan), "Continue when x<1."
                    )

    def test_native_formula_seed_does_not_freeze_adjacent_prose(self):
        from wenyi_babeldoc_bridge.annotations import source_glyph_offsets

        para, chars, fonts, bb = self.paragraph("当x<1时继续。", math_letters="")
        offsets = source_glyph_offsets(para)
        original = NS(
            pdf_character=chars[1:4],
            box=NS(x=1, y=10, x2=4, y2=22),
        )
        para.pdf_paragraph_composition = [
            NS(pdf_line=NS(pdf_character=[chars[0], *chars[4:]])),
            NS(pdf_formula=original),
        ]
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb, offsets=offsets
        )
        self.assertEqual(source, "当时继续。")
        [item] = [item for item in items if item.get("protected")]
        self.assertEqual(item["object_source"], "x<1")
        self.assertIs(
            para.pdf_paragraph_composition[item["composition_index"]].pdf_formula,
            original,
        )

    def test_reduced_size_commas_connect_nested_indices_but_prose_comma_stays(self):
        para, chars, fonts, bb = self.paragraph("Use uX,Y0,Y1,σ∈UZ,Φm, then continue.")
        index = chars[4:20]
        # Match the logical text origins in a multi-level subscript. Several
        # index glyphs are in ordinary fonts, not identified as math upstream.
        for c, size, y in zip(
            index,
            (12, 9, 9, 9, 7, 9, 9, 7, 9, 9, 12, 12, 9, 9, 9, 7),
            (10, 8, 8, 8, 6, 8, 8, 6, 8, 8, 10, 10, 8, 8, 8, 6),
        ):
            c.pdf_style.font_size = size
            c.box.y, c.box.y2 = y, y + size
        for i in (5, 7, 8, 13, 14, 15, 16, 18, 19):
            chars[i].pdf_style.font_id = "math"

        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "Use , then continue.")
        [item] = [item for item in items if item.get("protected")]
        self.assertEqual(item["object_source"], "uX,Y0,Y1,σ∈UZ,Φm")
        original = para.pdf_paragraph_composition[item["composition_index"]].pdf_formula
        self.assertEqual(original.pdf_character, index)

    def test_confirmed_set_owns_internal_commas_but_not_the_prose_comma(self):
        for expression, math_letters in (
            ("q ∈ {2, 2.5, 7}", ""),
            ("v ∉ {−0.2, +0.3}", ""),
            ("S = {a, I}", ""),
            ("{2, 2.5, 7}", "{}"),
        ):
            with self.subTest(expression=expression):
                para, chars, fonts, bb = self.paragraph(
                    f"Use {expression}, then continue.", math_letters=math_letters
                )
                glyphs = [
                    c for c in chars[4 : 4 + len(expression)] if c.char_unicode != " "
                ]
                boxes = [c.box for c in glyphs]
                for i, char in enumerate(chars):
                    char.render_order = i * 2
                    char.pdf_character_id = i
                paint_order = [(c.render_order, c.pdf_character_id) for c in glyphs]

                source, items, boundaries = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertEqual(source, "Use , then continue.")
                [item] = [item for item in items if item.get("protected")]
                self.assertEqual(item["object_source"], expression)
                self.assertEqual(item["source_start"], item["source_end"])
                self.assertEqual(
                    boundaries[4 : 5 + len(expression)], (4,) * (len(expression) + 1)
                )
                formula = para.pdf_paragraph_composition[
                    item["composition_index"]
                ].pdf_formula
                self.assertEqual(
                    [id(c) for c in formula.pdf_character], [id(c) for c in glyphs]
                )
                self.assertEqual(
                    [
                        (c.render_order, c.pdf_character_id)
                        for c in formula.pdf_character
                    ],
                    paint_order,
                )
                for char, box in zip(formula.pdf_character, boxes):
                    self.assertIs(char.box, box)
                self.assertEqual(formula.box.x, glyphs[0].box.x)
                self.assertEqual(formula.box.x2, glyphs[-1].box.x2)

    def test_set_commas_need_closed_math_context_and_connected_glyphs(self):
        for expression, disconnect in (
            ("g, 7", None),
            ("{2, 7}", None),
            ("q ∈ {2, 7", None),
            ("q ∈ {2, 7]", None),
            ("q ∈ {2,, 7}", None),
            ("q ∈ {2, red, 7}", None),
            ("q ∈ {2, 7}", "line"),
            ("q ∈ {2, 7}", "gap"),
            ("q ∈ {2, 7}", "xobject"),
        ):
            with self.subTest(expression=expression, disconnect=disconnect):
                para, chars, fonts, bb = self.paragraph(f"Use {expression}; g < 5.")
                if disconnect:
                    for char in chars[
                        para.unicode.index("7") : para.unicode.index(";")
                    ]:
                        if disconnect == "line":
                            char.box.y -= 18
                            char.box.y2 -= 18
                        elif disconnect == "gap":
                            char.box.x += 30
                            char.box.x2 += 30
                        else:
                            char.xobj_id = 1
                source, _, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertEqual(source.count(","), expression.count(","))

    def test_fallback_paragraph_without_body_style_still_protects_math(self):
        from wenyi_babeldoc_bridge.fraction_rules import FractionRules

        para, _, fonts, bb = self.paragraph("Use g < 1.")
        para.pdf_style = None
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb, fraction_rules=FractionRules([])
        )
        self.assertEqual(source, "Use .")
        self.assertEqual([a["object_source"] for a in items], ["g < 1"])
        self.assertEqual(para.pdf_paragraph_composition[-1].pdf_formula.y_offset, 0)

    def test_inline_fraction_keeps_original_rule_and_leaves_unrelated_masks(self):
        from wenyi_babeldoc_bridge.fraction_rules import FractionRules

        para, chars, fonts, bb = self.paragraph("Use m≥2+d 2. Leave v 3 alone.")
        for char in chars:
            char.xobj_id = 0
        d, two = chars[8], chars[10]
        for char, y, order in ((d, 14, 20), (two, 7, 22)):
            char.pdf_style.font_size = 8
            char.box = NS(x=8, x2=12, y=y, y2=y + 8)
            char.visual_bbox = NS(box=NS(x=8, x2=12, y=y, y2=y + 5))
            char.render_order = order
            char.vertical = False
        mask = NS(
            box=NS(x=8, x2=12, y=13, y2=13.4),
            xobj_id=0,
            render_order=21,
            pdf_form_subtype=NS(
                pdf_inline_form=NS(
                    image_parameters='{"IM": true, "W": 1, "H": 1, "BPC": 1}',
                    form_data="AAo=",  # One zero sample byte and the newline before EI.
                )
            ),
        )
        other = NS(**{**vars(mask), "xobj_id": 1})
        forms = [mask, other]
        rules = FractionRules(forms)

        with patch(
            "wenyi_babeldoc_bridge.protected_objects.extract_inline_annotations",
            side_effect=ValueError("unsafe source mapping"),
        ):
            with self.assertRaisesRegex(ValueError, "unsafe source mapping"):
                prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb, fraction_rules=rules
                )
        self.assertEqual(rules.remaining(forms), forms)

        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb, fraction_rules=rules
        )
        self.assertEqual(source, "Use . Leave v 3 alone.")
        [item] = [item for item in items if item.get("protected")]
        self.assertEqual(item["object_source"], "m≥2+d/2")
        frozen = para.pdf_paragraph_composition[item["composition_index"]].pdf_formula
        self.assertEqual(frozen.pdf_character[-2:], [d, two])
        self.assertIs(frozen.pdf_form[0], mask)
        self.assertEqual(rules.remaining(forms), [other])

    def test_mark_only_carrier_does_not_preserve_a_wide_synthetic_space(self):
        para, chars, fonts, bb = self.paragraph("~ Text", math_letters="")
        chars[1].box.x2 = 100
        original = NS(pdf_character=chars[:2], box=NS(x=0, y=10, x2=100, y2=22))
        para.pdf_paragraph_composition = [
            NS(pdf_formula=original),
            NS(pdf_line=NS(pdf_character=chars[2:])),
        ]
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, " Text")
        [item] = [a for a in items if a.get("protected")]
        result = para.pdf_paragraph_composition[item["composition_index"]].pdf_formula
        self.assertEqual(result.box.x2 - result.box.x, 1)
        self.assertEqual(result.pdf_character, chars[:1])

    def test_whitespace_does_not_join_math_across_lines_or_columns(self):
        for x, y in ((0, -10), (100, 10)):
            with self.subTest(x=x, y=y):
                para, chars, fonts, bb = self.paragraph("x y", math_letters="xy")
                chars[2].box = NS(x=x, x2=x + 1, y=y, y2=y + 12)
                _, items, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertEqual(
                    [item["object_source"] for item in items if item.get("protected")],
                    ["x", "y"],
                )

    def test_existing_multiline_native_formula_and_graphics_are_not_split(self):
        for graphics in (False, True):
            with self.subTest(graphics=graphics):
                para, chars, fonts, bb = self.paragraph("a/b", math_letters="")
                chars[2].box.y -= 30
                chars[2].box.y2 -= 30
                original = NS(
                    pdf_character=chars,
                    box=NS(x=0, y=-20, x2=3, y2=22),
                    pdf_curve=[NS(box=NS(x=0, y=0, x2=3, y2=1))] if graphics else [],
                )
                para.pdf_paragraph_composition = [NS(pdf_formula=original)]
                _, items, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                [item] = [item for item in items if item.get("protected")]
                self.assertIs(
                    para.pdf_paragraph_composition[
                        item["composition_index"]
                    ].pdf_formula,
                    original,
                )

    def test_seed_splitting_keeps_numbers_and_known_functions_atomic(self):
        for text, math_letters, expected, expression in (
            ("Use 1.5<x.", "15", "Use .", "1.5<x"),
            ("With sin(x)<1.", "s", "With .", "sin(x)<1"),
            ("当sin(x)<1时继续。", "s", "当时继续。", "sin(x)<1"),
        ):
            with self.subTest(text=text):
                para, _, fonts, bb = self.paragraph(text, math_letters=math_letters)
                source, items, _ = prepare_protected_annotations(
                    para, [], fallback_fonts=fonts, bb=bb
                )
                self.assertEqual(source, expected)
                [item] = [item for item in items if item.get("protected")]
                frozen = para.pdf_paragraph_composition[
                    item["composition_index"]
                ].pdf_formula.pdf_character
                self.assertEqual(
                    "".join(char.char_unicode for char in frozen), expression
                )

    def test_missing_protected_object_is_not_best_effort(self):
        item = dict(
            id="formula:0",
            kind="formula",
            mode="point",
            source_start=0,
            source_end=0,
            composition_index=0,
            protected=True,
        )
        digest = hashlib.sha256("译文".encode()).hexdigest()
        with self.assertRaisesRegex(ValueError, "protected"):
            validate_annotation_placements(
                [item], "译文", {"target_digest": digest, "placements": []}
            )

    def test_does_not_freeze_regular_words_or_an_unmapped_font(self):
        para, _, _, bb = self.paragraph("A normal paragraph.", math_letters="")
        source, items, boundaries = prepare_protected_annotations(
            para,
            [],
            fallback_fonts=fallback_font_ids([NS(font_id="body", name="CustomRoman")]),
            bb=bb,
        )
        self.assertEqual(source, para.unicode)
        self.assertEqual(boundaries, tuple(range(len(source) + 1)))
        self.assertFalse(any(item.get("protected") for item in items))

    def test_explicit_omission_preserves_prose_and_other_objects(self):
        para, _, fonts, bb = self.paragraph(
            "Let g and h be positive.", math_letters="gh"
        )
        _, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        objects = [item for item in items if item.get("protected")]
        self.assertEqual(len(objects), 2)
        text = "令与为正。"
        payload = {
            "target_digest": hashlib.sha256(text.encode()).hexdigest(),
            "placements": [
                {
                    "id": objects[0]["id"],
                    "mode": "point",
                    "target_start": 1,
                    "target_end": 1,
                    "status": "aligned",
                }
            ],
            "omitted_protected_objects": [objects[1]["id"]],
        }
        skipped = {}
        rows = validate_annotation_placements(items, text, payload, skipped=skipped)
        plan = inject_aligned_translation(bb, para, text, items, rows, skipped=skipped)
        self.assertEqual("".join(row[0] for row in plan), "令g与为正。")
        self.assertEqual(skipped[objects[1]["id"]], "explicit_client_omission")
        for invalid in (["unknown"], [objects[1]["id"]] * 2, "all", [None]):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(ValueError, "omitted"),
            ):
                validate_annotation_placements(
                    items, text, {**payload, "omitted_protected_objects": invalid}
                )
        with self.assertRaisesRegex(ValueError, "protected"):
            validate_annotation_placements(
                items, text, {**payload, "target_digest": "stale"}
            )

    def test_unicode_math_and_greek_variable_without_freezing_greek_prose(self):
        para, _, fonts, bb = self.paragraph("Όταν η≪1 τότε", math_letters="")
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "Όταν  τότε")
        self.assertEqual(sum(bool(item.get("protected")) for item in items), 1)

    def test_prose_parenthesis_is_not_part_of_the_math_object(self):
        para, _, fonts, bb = self.paragraph("case m<k (traveling)", math_letters="")
        source, _, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "case  (traveling)")

    def test_math_alphanumeric_glyph_is_not_lost_during_nfkc_projection(self):
        para, _, fonts, bb = self.paragraph("We use 𝜂 in this region.", math_letters="")
        para.unicode = unicodedata.normalize("NFKC", para.unicode)
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "We use  in this region.")
        self.assertEqual(sum(bool(item.get("protected")) for item in items), 1)
        self.assertEqual(items[0]["object_source"], "η")

    def test_protection_uses_complete_nfkc_glyph_spans(self):
        from wenyi_babeldoc_bridge.annotations import source_glyph_offsets

        for spelling in ("´", "¨", "¯", "ﬃ", "𝜂", "a+b"):
            with self.subTest(spelling=spelling):
                para, chars, fonts, bb = self.paragraph("A´!", math_letters="´")
                chars[1].char_unicode = spelling
                projected = unicodedata.normalize("NFKC", spelling)
                para.unicode = f"A{projected}!"
                offsets = source_glyph_offsets(para)
                link = {"id": "0:0", "from": [1, 10, 2, 22]}
                source, items, boundaries = prepare_protected_annotations(
                    para, [link], fallback_fonts=fonts, bb=bb, offsets=offsets
                )
                self.assertEqual(source, "A!")
                self.assertEqual(boundaries, (0, 1, *([1] * len(projected)), 2))
                [item] = [row for row in items if row.get("protected")]
                self.assertEqual(item["object_source"], projected)
                self.assertEqual(item["source_start"], 1)
                self.assertEqual(item["source_end"], 1)
                self.assertEqual(item["link_ids"], ["0:0"])
                formula = para.pdf_paragraph_composition[
                    item["composition_index"]
                ].pdf_formula
                self.assertEqual(formula.pdf_character, [chars[1]])
                self.assertIs(formula.pdf_character[0], chars[1])

    def test_nfkc_native_formula_keeps_original_glyph_and_attached_graphics(self):
        from wenyi_babeldoc_bridge.annotations import source_glyph_offsets

        para, chars, fonts, bb = self.paragraph("A´!", math_letters="")
        para.unicode = unicodedata.normalize("NFKC", para.unicode)
        offsets = source_glyph_offsets(para)
        curve, form = NS(box=chars[1].box), NS(box=chars[1].box)
        original = NS(
            pdf_character=[chars[1]],
            box=chars[1].box,
            pdf_curve=[curve],
            pdf_form=[form],
        )
        para.pdf_paragraph_composition = [
            NS(pdf_line=NS(pdf_character=[chars[0], chars[2]])),
            NS(pdf_formula=original),
        ]
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb, offsets=offsets
        )
        self.assertEqual(source, "A!")
        [item] = [row for row in items if row.get("protected")]
        self.assertEqual(item["object_source"], " \u0301")
        self.assertIs(
            para.pdf_paragraph_composition[item["composition_index"]].pdf_formula,
            original,
        )
        self.assertIs(original.pdf_curve[0], curve)
        self.assertIs(original.pdf_form[0], form)
        self.assertIs(original.pdf_character[0], chars[1])

    def test_native_boundaries_count_code_points_and_keep_adjacent_objects_separate(
        self,
    ):
        from wenyi_babeldoc_bridge._native import protect_source

        # One original glyph covers the space + combining mark; neither half
        # can be retained as prose. The disconnected beta is a separate object
        # at the same target insertion point; the astral character counts once.
        source = "𠀀 \u0301β文γ尾"
        tokens = [((i, i + 1), False, 0) for i in (0, 2, 3, 4, 5, 6)]
        spans = [(0, 1), (1, 3), (3, 4), (4, 5), (5, 6), (6, 7)]
        glyphs = [
            (span, (i * 20.0, 0.0, i * 20.0 + 1, 1.0), 10.0, None, None, False)
            for i, span in enumerate(spans)
        ]
        self.assertEqual(
            protect_source(source, tokens, [(2, 3), (3, 4), (5, 6)], [], glyphs),
            ("𠀀文尾", [(1, 3), (3, 4), (5, 6)], [0, 1, 1, 1, 1, 2, 2, 3]),
        )

    def test_expanded_regions_do_not_duplicate_a_glyph_or_consume_adjacent_prose(self):
        para, chars, fonts, bb = self.paragraph("A´¨!", math_letters="´¨")
        para.unicode = unicodedata.normalize("NFKC", para.unicode)
        source, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "A!")
        frozen = [
            char
            for item in items
            if item.get("protected")
            for char in para.pdf_paragraph_composition[
                item["composition_index"]
            ].pdf_formula.pdf_character
        ]
        self.assertEqual([id(char) for char in frozen], [id(c) for c in chars[1:3]])

    def test_failed_preparation_restores_original_compositions_and_link_bindings(self):
        para, chars, fonts, bb = self.paragraph("Use x<1.", math_letters="x")
        original = para.pdf_paragraph_composition
        links = [
            {"id": "absent", "from": [0, 10, 8, 22]},
            {"id": "false", "from": [0, 10, 8, 22], "text_bound": False},
            {"id": "true", "from": [0, 10, 8, 22], "text_bound": True},
        ]
        before = [dict(link) for link in links]

        def fail_after_regrouping(para, links, **kwargs):
            self.assertIsNot(para.pdf_paragraph_composition, original)
            for link in links:
                link["text_bound"] = True
            raise ValueError("synthetic mapping failure after regrouping")

        with (
            patch(
                "wenyi_babeldoc_bridge.protected_objects.extract_inline_annotations",
                side_effect=fail_after_regrouping,
            ),
            self.assertRaisesRegex(ValueError, "synthetic mapping failure"),
        ):
            prepare_protected_annotations(para, links, fallback_fonts=fonts, bb=bb)
        self.assertIs(para.pdf_paragraph_composition, original)
        self.assertEqual(original[0].pdf_line.pdf_character, chars)
        self.assertEqual(links, before)

    def test_math_only_has_no_editable_source_and_retains_frozen_glyphs(self):
        para, chars, fonts, bb = self.paragraph("|g|<1")
        link = {"id": "math", "from": [0, 10, 5, 22]}
        source, items, _ = prepare_protected_annotations(
            para, [link], fallback_fonts=fonts, bb=bb
        )
        self.assertEqual(source, "")
        self.assertTrue(items[0]["protected"])
        self.assertFalse(link.get("text_bound"))
        self.assertEqual(
            para.pdf_paragraph_composition[-1].pdf_formula.pdf_character, chars
        )

    def test_coincident_objects_require_unique_target_order(self):
        items = [
            dict(
                id=f"formula:{i}",
                kind="formula",
                mode="point",
                source_start=i,
                source_end=i,
                composition_index=i,
                protected=True,
            )
            for i in range(2)
        ]
        rows = [
            dict(
                id=item["id"],
                mode="point",
                target_start=0,
                target_end=0,
                target_order=0,
                status="aligned",
            )
            for item in items
        ]
        with self.assertRaisesRegex(ValueError, "protected"):
            validate_annotation_placements(
                items,
                "文",
                {
                    "target_digest": hashlib.sha256("文".encode()).hexdigest(),
                    "placements": rows,
                },
            )

    def test_extraction_freezes_baseline_from_original_prose_not_formula_bottom(self):
        para, chars, fonts, bb = self.paragraph("We use x<1.", math_letters="x")
        chars[9].box.y -= 4
        chars[9].box.y2 -= 4
        original_boxes = [vars(char.box).copy() for char in chars[7:10]]
        prepare_protected_annotations(para, [], fallback_fonts=fonts, bb=bb)
        formula = para.pdf_paragraph_composition[-1].pdf_formula
        self.assertEqual(formula.y_offset, -4)
        self.assertEqual(
            [vars(char.box) for char in formula.pdf_character], original_boxes
        )

    def test_baseline_uses_same_source_line_and_preserves_corner_marks(self):
        from wenyi_babeldoc_bridge.protected_objects import (
            restore_legacy_formula_baselines,
        )

        para, chars, fonts, bb = self.paragraph("First x<1. More", math_letters="x")
        for char in chars[11:]:
            char.box.y -= 16
            char.box.y2 -= 16
            char.box.x -= 6
            char.box.x2 -= 6
        chars[8].box.y -= 3
        chars[8].box.y2 -= 3
        _, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        formula = para.pdf_paragraph_composition[-1].pdf_formula
        self.assertEqual(formula.y_offset, -3)
        formula.is_corner_mark = True
        formula.y_offset = 5
        restore_legacy_formula_baselines(para, items)
        self.assertEqual(formula.y_offset, 5)

    def test_baseline_keeps_tall_glyphs_subscripts_and_graphics_together(self):
        from wenyi_babeldoc_bridge.annotations import source_glyph_offsets

        para, chars, fonts, bb = self.paragraph("Given x+1<2.", math_letters="x")
        chars[6].box.y += 5
        chars[6].box.y2 += 10
        chars[6].pdf_style.font_size = 18
        chars[8].box.y -= 7
        chars[8].box.y2 -= 7
        chars[8].pdf_style.font_size = 8
        # Rebuild around an existing native object without reconstructing its graphics.
        curve = NS(box=NS(x=6, y=9, x2=9, y2=9), relocation_transform=[])
        form = NS(box=NS(x=6, y=8, x2=9, y2=12))
        offsets = source_glyph_offsets(para)
        para.pdf_paragraph_composition = [
            NS(
                pdf_formula=NS(
                    pdf_character=chars[6:8], pdf_curve=[curve], pdf_form=[form]
                )
            ),
            NS(pdf_line=NS(pdf_character=chars[:6] + chars[8:])),
        ]
        prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb, offsets=offsets
        )
        formula = para.pdf_paragraph_composition[-1].pdf_formula
        self.assertEqual(formula.y_offset, -7)
        self.assertEqual(formula.pdf_character, chars[6:11])
        self.assertIs(formula.pdf_curve[0], curve)
        self.assertIs(formula.pdf_form[0], form)

    def test_baseline_does_not_invent_an_anchor_or_change_legacy_objects(self):
        from wenyi_babeldoc_bridge.protected_objects import (
            restore_legacy_formula_baselines,
        )

        para, _, fonts, bb = self.paragraph("Given x<1.", math_letters="x")
        _, items, _ = prepare_protected_annotations(
            para, [], fallback_fonts=fonts, bb=bb
        )
        formula = para.pdf_paragraph_composition[-1].pdf_formula
        formula.y_offset = 2
        for char in formula.pdf_character:
            char.box.y += 40
            char.box.y2 += 40
        restore_legacy_formula_baselines(para, items)
        self.assertEqual(formula.y_offset, 2)
        for char in formula.pdf_character:
            char.box.y -= 40
            char.box.y2 -= 40
        [item] = [item for item in items if item.get("protected")]
        item["protected"] = False
        restore_legacy_formula_baselines(para, items)
        self.assertEqual(formula.y_offset, 2)
        item["protected"] = True
        para.vertical = True
        restore_legacy_formula_baselines(para, items)
        self.assertEqual(formula.y_offset, 2)
        para.vertical = False
        para.pdf_paragraph_composition = [para.pdf_paragraph_composition[-1]]
        item["composition_index"] = 0
        restore_legacy_formula_baselines(para, items)
        self.assertEqual(formula.y_offset, 2)
