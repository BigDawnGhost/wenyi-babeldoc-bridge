"""BabelDOC's render-verified occluded text stage, on generated PDFs."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf

from wenyi_babeldoc_bridge import _native
from wenyi_babeldoc_bridge.native import Document, filter_occluded_text

CONTROL = "This control paragraph stays visible and is never covered."
ERASED = "Original wording that the editor later erased."
CORRECTED = "Corrected wording printed over it."
MINUTES = [
    "The committee reviewed the annual budget in detail.",
    "Several members questioned the travel expenses again.",
    "The final report was approved after a short debate.",
]


def covered_pdf() -> bytes:
    """An erased line under an opaque white box, corrected text on top."""
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        page.insert_text((72, 120), CONTROL, fontsize=12)
        page.insert_text((72, 300), ERASED, fontsize=12)
        page.draw_rect(pymupdf.Rect(66, 284, 380, 306), color=None, fill=(1, 1, 1))
        page.insert_text((72, 300), CORRECTED, fontsize=12, color=(0, 0, 0.85))
        return pdf.tobytes()


def annotated_pdf() -> bytes:
    """A visible highlighted line with a flattened typed comment over it."""
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        page.insert_text((72, 120), CONTROL, fontsize=12)
        for index, line in enumerate(MINUTES):
            page.insert_text((72, 300 + 16 * index), line, fontsize=12)
        mark = page.search_for(MINUTES[1])[0]
        page.add_highlight_annot(mark)
        note = pymupdf.Rect(mark.x0 + 2, mark.y0 - 1, mark.x0 + 60, mark.y1 + 3)
        comment = page.add_freetext_annot(
            note, "check", fontsize=12, text_color=(0.85, 0, 0), border_width=0
        )
        comment.update()
        pdf.bake()
        return pdf.tobytes()


def letters(text: str) -> str:
    return "".join(text.split())


class FailingScan:
    def begin_case3_chunk(self, path):
        raise RuntimeError("render backend unavailable")

    def end_case3_chunk(self):
        return None


class OccludedTextTests(unittest.TestCase):
    def parse(self, data: bytes):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "input.pdf"
        path.write_bytes(data)
        native = _native.Document.parse(str(path), [0])
        config = SimpleNamespace(
            remove_occluded_text=True,
            skip_form_render=False,
            skip_curve_render=False,
            get_working_file_path=lambda name: str(path.with_name(name)),
        )
        return native, config

    @staticmethod
    def state(native) -> tuple[str, list[int]]:
        docs = Document(native)
        [page] = docs._ir["pages"]
        text = "".join(c.char_unicode or "" for c in docs.page[0].pdf_character)
        return letters(text), page["case3_candidates"]

    def test_verified_covered_glyphs_are_removed(self):
        native, config = self.parse(covered_pdf())
        text, candidates = self.state(native)
        self.assertIn(letters(ERASED), text)
        self.assertTrue(candidates)

        filter_occluded_text(native, config)

        text, candidates = self.state(native)
        self.assertEqual(candidates, [])
        self.assertNotIn(letters(ERASED), text)
        self.assertEqual(text, letters(CONTROL + CORRECTED))

    def test_visible_text_under_a_flattened_comment_is_kept(self):
        native, config = self.parse(annotated_pdf())
        before, candidates = self.state(native)
        self.assertIn(letters(MINUTES[1]), before)
        self.assertTrue(candidates)

        filter_occluded_text(native, config)

        after, candidates = self.state(native)
        self.assertEqual((after, candidates), (before, []))

    def test_failed_verification_keeps_candidate_text(self):
        native, config = self.parse(covered_pdf())
        before, _ = self.state(native)
        with (
            patch("babeldoc.rust_scan_service.ScanFileService", FailingScan),
            self.assertLogs("wenyi_babeldoc_bridge.native", "WARNING") as logs,
        ):
            filter_occluded_text(native, config)

        after, candidates = self.state(native)
        self.assertEqual((after, candidates), (before, []))
        self.assertIn("render backend unavailable", logs.output[0])

    def test_pages_without_candidates_do_not_render(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72, 100), CONTROL, fontsize=12)
            data = pdf.tobytes()
        native, config = self.parse(data)
        with patch("babeldoc.rust_scan_service.ScanFileService", FailingScan):
            with self.assertNoLogs("wenyi_babeldoc_bridge.native", "WARNING"):
                filter_occluded_text(native, config)
        self.assertEqual(self.state(native), (letters(CONTROL), []))


@unittest.skipUnless(
    os.environ.get("WENYI_BABELDOC_INTEGRATION") == "1",
    "Set WENYI_BABELDOC_INTEGRATION=1 to run real BabelDOC (may download assets)",
)
class OccludedTextIntegrationTests(unittest.TestCase):
    def extract(self, client, data: bytes) -> dict:
        reply = client.post("/extract", files={"file": ("page.pdf", data)})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()

    def test_covered_text_is_not_extracted_drawn_or_restored(self):
        from fastapi.testclient import TestClient

        from wenyi_babeldoc_bridge import server

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(server, "_BASE", Path(directory)),
            patch.object(server, "_SESSIONS", {}),
            TestClient(server.app) as client,
        ):
            session = self.extract(client, covered_pdf())
            units = session["paragraphs"]["paragraphs"]
            sources = [letters(unit["source"]) for unit in units]
            self.assertEqual(sources, [letters(CONTROL), letters(CORRECTED)])
            # Fillback after recovery must use the same filtered page.
            server._SESSIONS.clear()
            targets = dict(zip((u["id"] for u in units), ("对照段落。", "更正文字。")))
            out = client.post(
                "/fillback",
                json={"session_id": session["session_id"], "translations": targets},
            )
            self.assertEqual(out.status_code, 200, out.text[:200])
            with pymupdf.open(stream=out.content, filetype="pdf") as rendered:
                text = rendered[0].get_text()
            for target in targets.values():
                self.assertIn(target, text)
            self.assertNotIn("erased", text)
            self.assertEqual(
                client.delete(f"/session/{session['session_id']}").status_code, 200
            )

    def test_visible_text_under_a_comment_is_extracted(self):
        from fastapi.testclient import TestClient

        from wenyi_babeldoc_bridge import server

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(server, "_BASE", Path(directory)),
            patch.object(server, "_SESSIONS", {}),
            TestClient(server.app) as client,
        ):
            session = self.extract(client, annotated_pdf())
            sources = letters(
                "".join(u["source"] for u in session["paragraphs"]["paragraphs"])
            )
            for line in MINUTES:
                self.assertIn(letters(line), sources)
            self.assertEqual(
                client.delete(f"/session/{session['session_id']}").status_code, 200
            )


if __name__ == "__main__":
    unittest.main()
