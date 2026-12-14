"""Real parsing/typesetting regressions for conservatively repaired math ownership."""

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch


@unittest.skipUnless(
    os.environ.get("WENYI_BABELDOC_INTEGRATION") == "1",
    "Set WENYI_BABELDOC_INTEGRATION=1 to run real BabelDOC",
)
class MathAttachmentIntegrationTests(unittest.TestCase):
    def test_transferred_page_script_has_one_owner_after_cold_fillback(self):
        import pymupdf
        from babeldoc.format.pdf.document_il.il_version_1 import Box, PageLayout

        from wenyi_babeldoc_bridge import fillback, pipeline, sessions
        from wenyi_babeldoc_bridge.probe_extract import create_session

        class BaselineLayout:
            def __init__(self, cfg):
                pass

            def process(self, docs, pdf):
                [page] = docs.page
                two = next(c for c in page.pdf_character if c.char_unicode == "2")
                # The marker starts above the detection: it belongs to the
                # page, not to *any* original paragraph composition.
                page.page_layout = [
                    PageLayout(
                        id=1,
                        box=Box(40, 665, 500, two.visual_bbox.box.y - 0.02),
                        class_name="plain text",
                    )
                ]
                return docs

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "loose.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page(width=612, height=792)
                x = 70.0
                for text, font in (("Consider ", "tiro"), ("k", "tiit")):
                    page.insert_text((x, 100), text, fontname=font, fontsize=12)
                    x += pymupdf.get_text_length(text, fontname=font, fontsize=12)
                page.insert_text((x + 0.3, 94), "2", fontname="tiro", fontsize=7.2)
                page.insert_text(
                    (x + 5, 100), "=m and proceed.", fontname="tiro", fontsize=12
                )
                pdf.save(path)
            bb = pipeline.require_babeldoc()
            bb["LayoutParser"] = BaselineLayout
            with patch.object(pipeline, "require_babeldoc", return_value=bb):
                session = create_session(path, None, Path(directory) / "session")
            session, docs = sessions.restore_session_with_docs(
                session_id=session.session_id, out_dir=session.out_dir
            )
            [unit] = session.paragraphs.paragraphs
            [obj] = [item for item in unit.annotations if item.get("protected")]
            self.assertIn("k2", obj["object_source"])
            text = "我们改用这个表达式。"
            ann = {
                unit.id: dict(
                    target_digest=hashlib.sha256(text.encode()).hexdigest(),
                    placements=[
                        dict(
                            id=obj["id"],
                            mode="point",
                            target_start=6,
                            target_end=6,
                            status="aligned",
                        )
                    ],
                )
            }
            for pristine in (docs, None):
                out = fillback.fillback_session(
                    session, {unit.id: text}, ann, _pristine_docs=pristine
                )
                with pymupdf.open(out) as pdf:
                    positions = [
                        c[2]
                        for span in pdf[0].get_texttrace()
                        for c in span["chars"]
                        if c[0] == ord("2")
                    ]
                    self.assertEqual(len(positions), 1, positions)
                    self.assertNotAlmostEqual(positions[0][0], x + 0.3, places=1)

            # If protection cannot commit the transfer, both original owners
            # must survive: the page still paints the marker, exactly once.
            with (
                patch.object(pipeline, "require_babeldoc", return_value=bb),
                patch(
                    "wenyi_babeldoc_bridge.extract.prepare_protected_annotations",
                    side_effect=ValueError("ambiguous"),
                ),
                self.assertLogs("wenyi_babeldoc_bridge.extract", level="WARNING"),
            ):
                skipped = create_session(path, None, Path(directory) / "ambiguous")
            self.assertFalse(skipped.paragraphs.paragraphs)
            restored = sessions.restore_session(
                session_id=skipped.session_id, out_dir=skipped.out_dir
            )
            with pymupdf.open(fillback.fillback_session(restored, {})) as pdf:
                [position] = [
                    c[2]
                    for span in pdf[0].get_texttrace()
                    for c in span["chars"]
                    if c[0] == ord("2")
                ]
                self.assertAlmostEqual(position[0], x + 0.3, places=2)

    def test_stacked_fraction_keeps_its_original_bar_after_fillback_and_restore(self):
        for kind in ("stencil", "stroke"):
            for native_owner in (True, False):
                with self.subTest(kind=kind, native_owner=native_owner):
                    self._assert_fraction_roundtrip(kind, native_owner)

    def _assert_fraction_roundtrip(self, kind, native_owner):
        import pymupdf
        from babeldoc.format.pdf.document_il.il_version_1 import Box, PageLayout
        from fastapi.testclient import TestClient

        from wenyi_babeldoc_bridge import server
        from wenyi_babeldoc_bridge.pipeline import require_babeldoc

        class FixedLayout:
            def __init__(self, config):
                pass

            def process(self, docs, pdf):
                docs.page[0].page_layout = [
                    PageLayout(
                        id=1, box=Box(50, 675, 450, 714), class_name="plain text"
                    )
                ]
                if native_owner:
                    docs.page[0].page_layout.append(
                        PageLayout(
                            id=2,
                            box=Box(x - 0.4, 681, x + 4.5, 708),
                            class_name="formula",
                        )
                    )
                return docs

        with pymupdf.open() as original:
            page = original.new_page(width=612, height=792)
            prefix = "Assume m + "
            x = 64 + pymupdf.get_text_length(prefix, fontname="tiro", fontsize=12)
            page.insert_text((64, 100), prefix, fontname="tiro", fontsize=12)
            page.insert_text((x, 96), "d", fontname="tiit", fontsize=8)
            # Both representations paint the bar between the two text draws.
            stream = original.get_new_xref()
            original.update_object(stream, "<<>>")
            original.update_stream(
                stream,
                f"q .3 w {x} 694.4 m {x + 4} 694.4 l S Q".encode()
                if kind == "stroke"
                else f"q 4 0 0 -.4 {x} 694.6 cm BI /IM true /W 1 /H 1 /BPC 1 ID ".encode()
                + b"\0\nEI Q",
            )
            contents = [*page.get_contents(), stream]
            original.xref_set_key(
                page.xref,
                "Contents",
                "[" + " ".join(f"{n} 0 R" for n in contents) + "]",
            )
            page.insert_text((x, 105), "2", fontname="tiro", fontsize=8)
            page.insert_text(
                (x + 7, 100), " remains bounded.", fontname="tiro", fontsize=12
            )
            pdf_bytes = original.tobytes()

        native = require_babeldoc()
        native["LayoutParser"] = FixedLayout
        stages = native["StylesAndFormulas"]
        check_count = self.assertEqual

        class ObserveOwnership(stages):
            def process(self, docs):
                super().process(docs)
                [pg] = docs.page
                check_count(
                    len(pg.pdf_curve) + len(pg.pdf_form), 0 if native_owner else 1
                )

        native["StylesAndFormulas"] = ObserveOwnership
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(server, "_BASE", Path(directory)),
            patch.object(server, "_SESSIONS", {}),
            patch(
                "wenyi_babeldoc_bridge.pipeline.require_babeldoc", return_value=native
            ),
            TestClient(server.app) as client,
        ):
            extracted = client.post(
                "/extract", files={"file": ("fraction.pdf", pdf_bytes)}
            )
            self.assertEqual(extracted.status_code, 200, extracted.text)
            payload = extracted.json()
            [unit] = payload["paragraphs"]["paragraphs"]
            [obj] = [a for a in unit["annotations"] if a.get("protected")]
            self.assertIn("d/2", obj["object_source"])
            self.assertNotIn("2", unit["source"])
            target = "假设这个表达式有界。"
            filled = {
                "session_id": payload["session_id"],
                "translations": {unit["id"]: target},
                "annotations": {
                    unit["id"]: {
                        "target_digest": hashlib.sha256(target.encode()).hexdigest(),
                        "placements": [
                            {
                                "id": obj["id"],
                                "mode": "point",
                                "target_start": 4,
                                "target_end": 4,
                                "status": "aligned",
                            }
                        ],
                    }
                },
            }
            for restore in (False, True):
                if restore:
                    server._SESSIONS.clear()
                response = client.post("/fillback", json=filled)
                self.assertEqual(response.status_code, 200, response.text[:200])
                with pymupdf.open(stream=response.content, filetype="pdf") as pdf:
                    if kind == "stroke":
                        [stroke] = pdf[0].get_drawings()
                        rule_box = stroke["rect"]
                    else:
                        [rule] = pdf[0].get_image_info()
                        rule_box = pymupdf.Rect(rule["bbox"])
                    origins = {
                        chr(c[0]): c[2]
                        for span in pdf[0].get_texttrace()
                        for c in span["chars"]
                        if chr(c[0]) in "d2"
                    }
                    self.assertLess(origins["d"][1], rule_box.y0)
                    self.assertLess(rule_box.y1, origins["2"][1])
                    self.assertAlmostEqual(rule_box.x0, origins["d"][0], places=2)
                    self.assertNotAlmostEqual(rule_box.x0, x, places=1)
            self.assertEqual(
                client.delete(f"/session/{payload['session_id']}").status_code, 200
            )

    def test_opposed_scripts_keep_their_glyphs_and_geometry_in_chinese_fillback(self):
        import pymupdf
        from babeldoc.format.pdf.document_il.il_version_1 import Box, PageLayout

        from wenyi_babeldoc_bridge import fillback, pipeline, sessions
        from wenyi_babeldoc_bridge.probe_extract import create_session

        class FixedLayout:
            def __init__(self, config):
                pass

            def process(self, docs, pdf):
                docs.page[0].page_layout = [
                    PageLayout(
                        id=1, box=Box(50, 675, 450, 710), class_name="plain text"
                    )
                ]
                return docs

        def trace(page):
            return [
                (chr(code), gid, span["font"], span["size"], origin)
                for span in page.get_texttrace()
                for code, gid, origin, _ in span["chars"]
            ]

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "opposed-scripts.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page(width=612, height=792)
                x = 64.0
                for text, y, font, size in (
                    ("We check ", 100, "tiro", 12),
                    ("f", 100, "tiit", 12),
                    ("n", 95, "tiit", 8.8),
                    ("-5/2", 95, "tiro", 8.8),
                ):
                    page.insert_text((x, y), text, fontname=font, fontsize=size)
                    if text == "n":
                        script_x = x
                    x += pymupdf.get_text_length(text, fontname=font, fontsize=size)
                page.insert_text((script_x, 104), "Q", fontname="tiit", fontsize=8.8)
                page.insert_text((x + 4, 100), "grows.", fontname="tiro", fontsize=12)
                original = trace(page)
                doc.save(path)

            bb = pipeline.require_babeldoc()
            bb["LayoutParser"] = FixedLayout
            with patch.object(pipeline, "require_babeldoc", return_value=bb):
                session = create_session(path, None, Path(directory) / "probe")
                [unit] = session.paragraphs.paragraphs
                self.assertNotIn("Q", unit.source)
                [obj] = [a for a in unit.annotations if a.get("protected")]
                self.assertEqual(obj["object_source"], "fn-5/2 Q")

                target = "验证该项是否增长。"
                session, docs = sessions.restore_session_with_docs(
                    session_id=session.session_id, out_dir=session.out_dir
                )
                output = fillback.fillback_session(
                    session,
                    {unit.id: target},
                    {
                        unit.id: {
                            "target_digest": hashlib.sha256(
                                target.encode()
                            ).hexdigest(),
                            "placements": [
                                {
                                    "id": obj["id"],
                                    "mode": "point",
                                    "target_start": 4,
                                    "target_end": 4,
                                    "status": "aligned",
                                }
                            ],
                        }
                    },
                    _pristine_docs=docs,
                )
            with pymupdf.open(output) as pdf:
                rendered = trace(pdf[0])

        self.assertTrue(any(row[0] == "增" for row in rendered))
        first_base = next(row for row in original if row[0] == "f")
        [new_base] = [row for row in rendered if row[0] == "f"]
        self.assertNotAlmostEqual(first_base[4][0], new_base[4][0], places=1)
        for letter in "fn-5/2Q":
            before = next(row for row in original if row[0] == letter)
            [after] = [row for row in rendered if row[0] == letter]
            self.assertEqual(after[:3], before[:3])
            self.assertAlmostEqual(after[3] / new_base[3], before[3] / first_base[3])
            for axis in (0, 1):
                self.assertAlmostEqual(
                    (after[4][axis] - new_base[4][axis]) / new_base[3],
                    (before[4][axis] - first_base[4][axis]) / first_base[3],
                    places=3,
                )

    def test_detached_accents_and_page_script_survive_reflow_and_restore(self):
        for side in ("left", "right"):
            for vertical in ("upper", "lower"):
                with self.subTest(side=side, vertical=vertical):
                    self._assert_reflow_and_restore(side, vertical)

    def _assert_reflow_and_restore(self, side, vertical):
        import pymupdf
        from babeldoc.format.pdf.document_il.il_version_1 import Box, PageLayout
        from fastapi.testclient import TestClient

        from wenyi_babeldoc_bridge import server
        from wenyi_babeldoc_bridge.pipeline import require_babeldoc

        class FixedLayout:
            def __init__(self, config):
                pass

            def process(self, docs, pdf):
                for page in docs.page:
                    page.page_layout = [
                        PageLayout(
                            id=1,
                            box=Box(50, 630, 430, 715),
                            conf=1,
                            class_name="plain text",
                        )
                    ]
                return docs

        def chars(page: Any) -> list[tuple[str, tuple[float, float], float]]:
            return [
                (c["c"], c["origin"], span["size"])
                for block in page.get_text("rawdict")["blocks"]
                if "lines" in block
                for line in block["lines"]
                for span in line["spans"]
                for c in span["chars"]
            ]

        with pymupdf.open() as source:
            page = source.new_page(width=612, height=792)
            x = 64
            runs = []
            variables = {}
            for text, font, key in (
                ("Before ", "tiro", None),
                ("M", "tiit", "left-M"),
                ("=", "tiro", None),
                ("M", "tiit", "right-M"),
                (". Next C=", "tiro", None),
                ("k", "tiit", "k"),
                ("S", "tiit", None),
                (", after.", "tiro", None),
            ):
                if key == "k" and side == "left":
                    square_x = x
                    x += 4
                if key:
                    variables[key] = x
                runs.append(((x, 100), text, font, 12))
                x += pymupdf.get_text_length(text, fontname=font, fontsize=12)
                if key == "k":
                    if side == "right":
                        square_x = x + 0.4
                    # Keep the ordinary-font variables distinct from a prose word.
                    x += 4
            # Paint attachments before the baseline text, as many PDFs do.
            page.insert_text(
                (variables["right-M"] + 2, 97), "^", fontname="tiro", fontsize=12
            )
            page.insert_text((variables["k"], 97), "~", fontname="tiro", fontsize=12)
            page.insert_text(
                (square_x, 94 if vertical == "upper" else 104),
                "2",
                fontname="tiro",
                fontsize=7.2,
            )
            for origin, text, font, size in runs:
                page.insert_text(origin, text, fontname=font, fontsize=size)
            original_chars = chars(page)
            pdf_bytes = source.tobytes()
        original_k = next(c for c in original_chars if c[0] == "k")
        original_square = next(c for c in original_chars if c[0] == "2")
        original_tilde = next(c for c in original_chars if c[0] == "~")
        native = require_babeldoc()
        native["LayoutParser"] = FixedLayout
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(server, "_BASE", Path(directory)),
            patch.object(server, "_SESSIONS", {}),
            patch(
                "wenyi_babeldoc_bridge.pipeline.require_babeldoc", return_value=native
            ),
            TestClient(server.app) as client,
        ):
            response = client.post(
                "/extract", files={"file": ("attachments.pdf", pdf_bytes)}
            )
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            [unit] = payload["paragraphs"]["paragraphs"]
            objects = [a for a in unit["annotations"] if a.get("protected")]
            self.assertEqual(len(objects), 2, objects)
            self.assertIn("^", objects[0]["object_source"])
            self.assertTrue(
                all(c in objects[1]["object_source"] for c in ("k", "~", "2", "S"))
            )
            self.assertNotIn("^", unit["source"])
            self.assertNotIn("~", unit["source"])
            self.assertNotIn("2", unit["source"])
            for prefix in (
                "条件",
                "为了检验重新排版时数学符号是否跟随基字移动，我们先加入一段较长的中文说明，然后使用条件",
            ):
                target = prefix + "；接着，继续。"
                placements = [
                    {
                        "id": item["id"],
                        "mode": "point",
                        "target_start": position,
                        "target_end": position,
                        "target_order": order,
                        "status": "aligned",
                    }
                    for order, (item, position) in enumerate(
                        zip(objects, (len(prefix), len(prefix) + 4))
                    )
                ]
                body = {
                    "session_id": payload["session_id"],
                    "translations": {unit["id"]: target},
                    "annotations": {
                        unit["id"]: {
                            "target_digest": hashlib.sha256(
                                target.encode()
                            ).hexdigest(),
                            "placements": placements,
                        }
                    },
                }
                attempts = []
                for attempt in range(2):
                    if attempt:
                        server._SESSIONS.clear()
                    filled = client.post("/fillback", json=body)
                    self.assertEqual(filled.status_code, 200, filled.text[:200])
                    with pymupdf.open(stream=filled.content, filetype="pdf") as output:
                        self.assertEqual(len(output), 1)
                        rendered = chars(output[0])
                    for letter in ("^", "~", "k", "2", "S"):
                        self.assertEqual(
                            sum(c[0] == letter for c in rendered), 1, rendered
                        )
                    k = next(c for c in rendered if c[0] == "k")
                    square = next(c for c in rendered if c[0] == "2")
                    tilde = next(c for c in rendered if c[0] == "~")
                    for actual, original in (
                        (square, original_square),
                        (tilde, original_tilde),
                    ):
                        for axis in (0, 1):
                            self.assertAlmostEqual(
                                (actual[1][axis] - k[1][axis]) / k[2],
                                (original[1][axis] - original_k[1][axis])
                                / original_k[2],
                                places=3,
                            )
                        self.assertAlmostEqual(
                            actual[2] / k[2], original[2] / original_k[2], places=3
                        )
                    hat = next(c for c in rendered if c[0] == "^")
                    matrices = [c for c in rendered if c[0] == "M"]
                    self.assertEqual(len(matrices), 2)
                    right = max(matrices, key=lambda c: c[1][0])
                    self.assertLess(abs(hat[1][0] - right[1][0]), right[2] * 0.3)
                    self.assertLess(hat[1][1], right[1][1])
                    self.assertTrue(any(c[0] == "继" for c in rendered))
                    attempts.append(rendered)
                self.assertEqual(attempts[0], attempts[1])
            deleted = client.delete(f"/session/{payload['session_id']}")
            self.assertEqual(deleted.status_code, 200)
            self.assertFalse((Path(directory) / payload["session_id"]).exists())
