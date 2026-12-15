from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from _session_fakes import (
    _FakeComposition,
    _FakeDocument,
    _FakePage,
    _FakeParagraph,
    _FakeStyleRun,
)
from fastapi.testclient import TestClient

from wenyi_babeldoc_bridge import pipeline, server
from wenyi_babeldoc_bridge.fillback import _strip_debug_overlays, fillback_session
from wenyi_babeldoc_bridge.pipeline import debug_enabled
from wenyi_babeldoc_bridge.schema import (
    ParagraphDocument,
    ParagraphUnit,
    is_debug_overlay_paragraph,
)
from wenyi_babeldoc_bridge.sessions import (
    SESSION_IL_NAME,
    ExtractSession,
    _validate_docs_against_paragraphs,
    load_session_docs,
    persist_session_snapshot,
    restore_session,
)


class SessionSnapshotTests(unittest.TestCase):
    def setUp(self):
        restore = patch(
            "wenyi_babeldoc_bridge.native.Document.restore_checkpoint",
            side_effect=_FakeDocument.restore_checkpoint,
        )
        self.restore_native = restore.start()
        self.addCleanup(restore.stop)

    def _make_session(self, root: Path) -> ExtractSession:
        source = root / "book.pdf"
        source.write_bytes(b"%PDF-1.4 source")
        working = root / "working" / "book" / "input.pdf"
        working.parent.mkdir(parents=True)
        working.write_bytes(b"%PDF-1.4 fixed")
        paragraphs = ParagraphDocument(
            source_pdf=str(source),
            paragraphs=[
                ParagraphUnit(
                    id="0:0",
                    page=0,
                    index=0,
                    source="Original paragraph text.",
                )
            ],
        )
        paragraphs.write_json(root / "paragraphs.json")
        return ExtractSession(
            session_id="a" * 32,
            pdf_path=str(source),
            pages_spec=None,
            work_dir=root / "working",
            out_dir=root,
            bb={},
            cfg=object(),
            docs=_FakeDocument(
                page=[
                    _FakePage(
                        page_number=0,
                        pdf_paragraph=[_FakeParagraph("Original paragraph text.")],
                    )
                ]
            ),
            temp_pdf_path=str(working),
            mediabox_data={1: {"MediaBox": "[0 0 100 100]"}},
            pm=object(),
            paragraphs=paragraphs,
            styles_path=root / "styles_and_formulas.json",
            snapshot_path=root / SESSION_IL_NAME,
            snapshot_sha256="",
        )

    def test_snapshot_loads_a_fresh_pristine_document_each_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = self._make_session(root)
            persist_session_snapshot(session)
            session.docs = None

            first = load_session_docs(session)
            first.page[0].pdf_paragraph[0].unicode = "Modified"
            second = load_session_docs(session)

            self.assertEqual(
                second.page[0].pdf_paragraph[0].unicode,
                "Original paragraph text.",
            )
            manifest = json.loads((root / "session.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["session_id"], "a" * 32)
            self.assertIn("il_snapshot", manifest["sha256"])

    def test_legacy_sessions_are_rejected_without_loading_or_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "styles_and_formulas.json").write_text("{}")
            with self.assertRaisesRegex(RuntimeError, "extract the PDF again"):
                restore_session(session_id="a" * 32, out_dir=root)
            self.restore_native.assert_not_called()
            self.assertFalse((root / "session.json").exists())

    def test_restore_reuses_the_same_session_without_layout_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = self._make_session(root)
            persist_session_snapshot(session)
            manifest_path = root / "session.json"
            manifest = json.loads(manifest_path.read_text())
            manifest.pop("preserved_paragraph_ids", None)
            manifest_path.write_text(json.dumps(manifest))

            with (
                patch(
                    "wenyi_babeldoc_bridge.pipeline.require_babeldoc", return_value={}
                ),
                patch(
                    "wenyi_babeldoc_bridge.pipeline.build_translation_config",
                    return_value=("cfg", "pm"),
                ) as build_config,
            ):
                restored = restore_session(session_id="a" * 32, out_dir=root)

            self.assertTrue(restored.restored)
            self.assertIsNone(restored.docs)
            self.assertEqual(restored.session_id, session.session_id)
            self.assertEqual(len(restored.paragraphs.paragraphs), 1)
            self.assertEqual(
                load_session_docs(restored).page[0].pdf_paragraph[0].unicode,
                "Original paragraph text.",
            )
            build_config.assert_called_once()
            self.assertFalse(build_config.call_args.kwargs["load_layout_model"])

    def test_concurrent_lookup_hands_the_cold_graph_only_to_its_request(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / ("a" * 32)
            root.mkdir()
            session = self._make_session(root)
            persist_session_snapshot(session)
            with (
                patch.object(server, "_BASE", base),
                patch.object(server, "_SESSIONS", {}),
                patch.object(pipeline, "require_babeldoc", return_value={}),
                patch.object(
                    pipeline, "build_translation_config", return_value=("cfg", "pm")
                ),
                ThreadPoolExecutor(max_workers=2) as pool,
            ):

                def lookup():
                    with server._use_session(session.session_id) as use, use.render:
                        return server._get_or_restore_session(
                            session.session_id, for_fillback=True
                        )

                lookups = [pool.submit(lookup) for _ in range(2)]
                first, second = [lookup.result() for lookup in lookups]
                self.assertIs(first[0], second[0])
                self.assertIsNone(server._SESSIONS[session.session_id].docs)
                [cold] = [docs for _, docs in (first, second) if docs is not None]
                self.restore_native.assert_called_once()
                assert isinstance(cold, _FakeDocument)
                cold.page[0].pdf_paragraph[0].unicode = "Mutated by cold request"
                warm = load_session_docs(server._SESSIONS[session.session_id])
                self.assertEqual(
                    warm.page[0].pdf_paragraph[0].unicode, "Original paragraph text."
                )
                self.assertEqual(self.restore_native.call_count, 2)

    def test_cold_get_and_fillback_validate_before_caching_even_for_empty_request(self):
        for reason in ("path", "python", "working_pdf", "il_snapshot", "inventory"):
            with (
                self.subTest(reason=reason),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory)
                root = base / ("a" * 32)
                root.mkdir()
                session = self._make_session(root)
                persist_session_snapshot(session)
                manifest_path = root / "session.json"
                manifest = json.loads(manifest_path.read_text())
                if reason == "path":
                    manifest["files"]["il_snapshot"] = "../outside.json.gz"
                    error = "file escapes its session directory"
                elif reason == "python":
                    manifest["python_version"] = "0.0"
                    error = "Python version mismatch"
                elif reason in ("working_pdf", "il_snapshot"):
                    (root / manifest["files"][reason]).write_bytes(b"tampered")
                    error = (
                        "session snapshot checksum mismatch: working_pdf"
                        if reason == "working_pdf"
                        else "session IL snapshot checksum mismatch"
                    )
                else:
                    units = session.paragraphs
                    units.paragraphs[0].source = "Wrong paragraph with a valid checksum"
                    path = units.write_json(root / "paragraphs.json")
                    manifest["sha256"]["paragraphs"] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
                    error = "IL does not match paragraphs.json"
                manifest_path.write_text(json.dumps(manifest))
                with (
                    patch.object(server, "_BASE", base),
                    patch.object(server, "_SESSIONS", {}),
                    patch.object(pipeline, "require_babeldoc", return_value={}),
                    patch.object(
                        pipeline,
                        "build_translation_config",
                        return_value=("cfg", "pm"),
                    ),
                ):
                    with TestClient(server.app) as client:
                        for response in (
                            client.get(f"/session/{session.session_id}"),
                            client.post(
                                "/fillback", json={"session_id": session.session_id}
                            ),
                        ):
                            self.assertEqual(response.status_code, 410)
                            detail = response.json()["detail"]
                            self.assertIn("session cannot be used:", detail)
                            self.assertIn(error, detail)
                        self.assertNotIn(session.session_id, server._SESSIONS)

    def test_files_removed_under_a_running_service_need_a_new_extraction(self):
        for removed, status in (("il_snapshot", 410), ("directory", 404)):
            with (
                self.subTest(removed=removed),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory)
                root = base / ("a" * 32)
                root.mkdir()
                session = self._make_session(root)
                persist_session_snapshot(session)
                session.docs = None
                if removed == "directory":
                    shutil.rmtree(root)
                else:
                    (root / SESSION_IL_NAME).unlink()
                sessions = {session.session_id: session}
                with (
                    patch.object(server, "_BASE", base),
                    patch.object(server, "_SESSIONS", sessions),
                    TestClient(server.app) as client,
                ):
                    response = client.post(
                        "/fillback",
                        json={
                            "session_id": session.session_id,
                            "translations": {"0:0": "Translated."},
                        },
                    )
                    self.assertEqual(response.status_code, status, response.text)

    def test_a_broken_installation_does_not_condemn_the_session(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / ("a" * 32)
            root.mkdir()
            session = self._make_session(root)
            persist_session_snapshot(session)
            with (
                patch.object(server, "_BASE", base),
                patch.object(server, "_SESSIONS", {}),
                patch.object(
                    pipeline, "require_babeldoc", side_effect=RuntimeError("missing")
                ),
                TestClient(server.app) as client,
            ):
                response = client.get(f"/session/{session.session_id}")
                self.assertEqual(response.status_code, 500)
                self.assertEqual(
                    response.json()["detail"], "session load failed: missing"
                )

    def test_restore_keeps_explicitly_preserved_paragraphs_without_renumbering(self):
        for all_preserved in (False, True):
            with (
                self.subTest(all_preserved=all_preserved),
                tempfile.TemporaryDirectory() as directory,
            ):
                session = self._make_session(Path(directory))
                assert session.docs is not None
                if all_preserved:
                    session.paragraphs.paragraphs = []
                else:
                    session.docs.page[0].pdf_paragraph.insert(
                        0, _FakeParagraph("Unmappable original paragraph.")
                    )
                    session.paragraphs.paragraphs[0].id = "0:1"
                    session.paragraphs.paragraphs[0].index = 1
                session.preserved_paragraph_ids = ("0:0",)
                session.paragraphs.write_json(session.out_dir / "paragraphs.json")
                persist_session_snapshot(session)

                with (
                    patch(
                        "wenyi_babeldoc_bridge.pipeline.require_babeldoc",
                        return_value={},
                    ),
                    patch(
                        "wenyi_babeldoc_bridge.pipeline.build_translation_config",
                        return_value=("cfg", "pm"),
                    ),
                ):
                    restored = restore_session(
                        session_id=session.session_id, out_dir=session.out_dir
                    )
                self.assertEqual(restored.preserved_paragraph_ids, ("0:0",))
                self.assertEqual(
                    [unit.id for unit in restored.paragraphs.paragraphs],
                    [] if all_preserved else ["0:1"],
                )
                with self.assertRaisesRegex(RuntimeError, "IL does not match"):
                    _validate_docs_against_paragraphs(
                        load_session_docs(restored), restored.paragraphs
                    )

    def test_restore_rejects_invalid_preserved_paragraph_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self._make_session(Path(directory))
            persist_session_snapshot(session)
            manifest_path = session.out_dir / "session.json"
            manifest = json.loads(manifest_path.read_text())
            for preserved_ids in ("0:0", None, [1], ["0:9"], ["0:0"], ["0:9", "0:9"]):
                with (
                    self.subTest(preserved_ids=preserved_ids),
                    patch(
                        "wenyi_babeldoc_bridge.pipeline.require_babeldoc",
                        return_value={},
                    ),
                    patch(
                        "wenyi_babeldoc_bridge.pipeline.build_translation_config",
                        return_value=("cfg", "pm"),
                    ),
                ):
                    manifest["preserved_paragraph_ids"] = preserved_ids
                    manifest_path.write_text(json.dumps(manifest))
                    with self.assertRaisesRegex(RuntimeError, "preserved paragraph"):
                        restore_session(
                            session_id=session.session_id, out_dir=session.out_dir
                        )

    def test_upgrade_rejects_old_snapshots_before_native_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = self._make_session(root)
            with patch(
                "wenyi_babeldoc_bridge.pipeline.babeldoc_version",
                return_value="0.8.1",
            ):
                persist_session_snapshot(session)
            with (
                patch(
                    "wenyi_babeldoc_bridge.pipeline.babeldoc_version",
                    return_value="0.8.2",
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "BabelDOC version mismatch"):
                    restore_session(session_id=session.session_id, out_dir=root)
                self.restore_native.assert_not_called()

    def test_manifest_checks_engine_revision_before_opening_native_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = self._make_session(root)
            persist_session_snapshot(session)
            path = root / "session.json"
            manifest = json.loads(path.read_text())
            manifest["engine_revision"] = "another-engine"
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(RuntimeError, "engine revision mismatch"):
                restore_session(session_id=session.session_id, out_dir=root)
            self.restore_native.assert_not_called()

    def _configure_fillback(self, session: ExtractSession) -> MagicMock:
        rendered = session.out_dir / "rendered.pdf"
        rendered.write_bytes(b"%PDF-1.4 synthetic renderer output")
        session.cfg = SimpleNamespace(debug=False)
        session.pm = MagicMock()
        typesetting = MagicMock()
        creator = MagicMock()
        creator.return_value.write.return_value = SimpleNamespace(
            no_watermark_mono_pdf_path=rendered
        )
        session.bb = {"Typesetting": typesetting, "PDFCreater": creator}
        return typesetting.return_value.typesetting_document

    def test_horizontal_identity_fillback_uses_normal_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self._make_session(Path(directory))
            persist_session_snapshot(session)
            typeset = self._configure_fillback(session)
            with (
                patch(
                    "wenyi_babeldoc_bridge.fillback.inject_paragraph_translation",
                    side_effect=lambda bb, para, text: [para],
                ) as inject,
                patch(
                    "wenyi_babeldoc_bridge.fillback.inject_aligned_translation"
                ) as inject_aligned,
            ):
                for _ in range(2):
                    result = fillback_session(
                        session, {"0:0": "Original paragraph text."}
                    )
                    self.assertTrue(result.exists())
                    inject_aligned.assert_not_called()
                    self.assertEqual(
                        typeset.call_args.args[0].page[0].pdf_paragraph[0].unicode,
                        "Original paragraph text.",
                    )
                self.assertEqual(inject.call_count, 2)
            stats = json.loads((session.out_dir / "inject_stats.json").read_text())
            self.assertEqual(stats["injected"], 1)
            self.assertEqual(stats["preserved_vertical"], 0)

    def test_vertical_fillback_ignores_legacy_changes_and_keeps_frozen_glyphs(self):
        for legacy in (False, True):
            with (
                self.subTest(legacy=legacy),
                tempfile.TemporaryDirectory() as directory,
            ):
                session = self._make_session(Path(directory))
                paragraphs = [
                    _FakeParagraph(
                        "Rotated footer", ["original footer glyphs"], vertical=True
                    ),
                    _FakeParagraph("Body text", ["original body glyphs"]),
                    _FakeParagraph(
                        "Scrambled sidebar", ["original sidebar glyphs"], vertical=True
                    ),
                ]
                assert session.docs is not None
                session.docs.page[0].pdf_paragraph = paragraphs
                session.paragraphs = ParagraphDocument(
                    paragraphs=[
                        ParagraphUnit(id=f"0:{i}", page=0, index=i, source=para.unicode)
                        for i, para in enumerate(paragraphs)
                        if legacy or not para.vertical
                    ]
                )
                session.paragraphs.write_json(session.out_dir / "paragraphs.json")
                persist_session_snapshot(session)
                frozen_digest = session.snapshot_sha256
                typeset = self._configure_fillback(session)
                translations = {"0:1": "Translated body"}
                annotations = {}
                if legacy:
                    translations.update(
                        {"0:0": "Edited footer", "0:2": "Reordered sidebar"}
                    )
                    annotations = {"0:2": {"target_digest": "stale", "placements": []}}

                def inject(bb, para, text):
                    self.assertFalse(para.vertical)
                    para.unicode = text
                    para.pdf_paragraph_composition = ["translated body glyphs"]
                    return [para]

                with patch(
                    "wenyi_babeldoc_bridge.fillback.inject_paragraph_translation",
                    side_effect=inject,
                ) as inject_mock:
                    for _ in range(2):
                        self.assertTrue(
                            fillback_session(
                                session, translations, annotations
                            ).exists()
                        )
                        rendered = typeset.call_args.args[0].page[0].pdf_paragraph
                        self.assertEqual(rendered[0], paragraphs[0])
                        self.assertEqual(rendered[2], paragraphs[2])
                        self.assertEqual(rendered[1].unicode, "Translated body")
                    self.assertEqual(inject_mock.call_count, 2)
                self.assertEqual(session.snapshot_sha256, frozen_digest)
                self.assertEqual(
                    load_session_docs(session).page[0].pdf_paragraph, paragraphs
                )
                stats = json.loads((session.out_dir / "inject_stats.json").read_text())
                self.assertEqual(stats["injected"], 1)
                self.assertEqual(stats["preserved_vertical"], 2)

    def test_restore_accepts_unexported_vertical_paragraphs_without_renumbering(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self._make_session(Path(directory))
            assert session.docs is not None
            session.docs.page[0].pdf_paragraph.insert(
                0, _FakeParagraph("Rotated sidebar", ["original glyphs"], vertical=True)
            )
            session.paragraphs.paragraphs[0].id = "0:1"
            session.paragraphs.paragraphs[0].index = 1
            session.paragraphs.write_json(session.out_dir / "paragraphs.json")
            persist_session_snapshot(session)
            with (
                patch(
                    "wenyi_babeldoc_bridge.pipeline.require_babeldoc", return_value={}
                ),
                patch(
                    "wenyi_babeldoc_bridge.pipeline.build_translation_config",
                    return_value=("cfg", "pm"),
                ),
            ):
                restored = restore_session(
                    session_id=session.session_id, out_dir=session.out_dir
                )
            self.assertEqual(restored.paragraphs.paragraphs[0].id, "0:1")
            self.assertTrue(
                load_session_docs(restored).page[0].pdf_paragraph[0].vertical
            )

    def test_restore_validation_checks_legacy_vertical_text_and_requires_body(self):
        docs = _FakeDocument(
            page=[
                _FakePage(
                    page_number=0,
                    pdf_paragraph=[
                        _FakeParagraph("Rotated sidebar", vertical=True),
                        _FakeParagraph("Body text"),
                    ],
                )
            ]
        )
        sidebar = ParagraphUnit(id="0:0", page=0, index=0, source="Rotated sidebar")
        body = ParagraphUnit(id="0:1", page=0, index=1, source="Body text")
        for units in ([body], [sidebar, body]):
            _validate_docs_against_paragraphs(docs, ParagraphDocument(paragraphs=units))
        for units in (
            [],
            [sidebar],
            [
                ParagraphUnit(id="0:0", page=0, index=0, source="Changed sidebar"),
                body,
            ],
        ):
            with (
                self.subTest(units=units),
                self.assertRaisesRegex(RuntimeError, "IL does not match paragraphs"),
            ):
                _validate_docs_against_paragraphs(
                    docs, ParagraphDocument(paragraphs=units)
                )

    def test_fillback_injects_short_cells_and_reloads_pristine_il(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self._make_session(Path(directory))
            texts = ["Cis man", "Gender", "Percent", "N", "15", "22.0", "table"]
            overlay = _FakeParagraph(
                "figure_caption",
                [_FakeComposition(_FakeStyleRun(debug_info=True))],
            )
            assert session.docs is not None
            session.docs.page[0].pdf_paragraph = [
                overlay,
                *[_FakeParagraph(text) for text in texts],
            ]
            session.paragraphs = ParagraphDocument(
                paragraphs=[
                    ParagraphUnit(id=f"0:{index}", page=0, index=index, source=text)
                    for index, text in enumerate(texts, 1)
                ]
            )
            session.paragraphs.write_json(session.out_dir / "paragraphs.json")
            persist_session_snapshot(session)
            typeset = self._configure_fillback(session)
            translations = {
                unit.id: f"translated {unit.source}"
                for unit in session.paragraphs.paragraphs
            }
            seen_sources = []

            def inject(_bb, para, text):
                seen_sources.append(para.unicode)
                para.unicode = text
                return [para]

            with (
                patch(
                    "wenyi_babeldoc_bridge.fillback.inject_paragraph_translation",
                    inject,
                ),
                patch.dict(os.environ, {"WENYI_BABELDOC_DEBUG": "0"}),
            ):
                for _attempt in range(2):
                    result = fillback_session(session, translations)
                    self.assertEqual(
                        result.read_bytes(), b"%PDF-1.4 synthetic renderer output"
                    )
                    rendered_docs = typeset.call_args.args[0]
                    self.assertEqual(
                        [para.unicode for para in rendered_docs.page[0].pdf_paragraph],
                        [
                            text if text in ("15", "22.0") else f"translated {text}"
                            for text in texts
                        ],
                    )

            self.assertEqual(
                seen_sources, [text for text in texts if text not in ("15", "22.0")] * 2
            )
            self.assertEqual(
                [
                    para.unicode
                    for para in load_session_docs(session).page[0].pdf_paragraph
                ],
                ["figure_caption", *texts],
            )

    def test_numeric_fillback_keeps_frozen_glyphs_in_new_and_legacy_sessions(self):
        for legacy in (False, True):
            with (
                self.subTest(legacy=legacy),
                tempfile.TemporaryDirectory() as directory,
            ):
                session = self._make_session(Path(directory))
                paragraphs = [
                    _FakeParagraph("12,823", ["original numeric glyphs"]),
                    _FakeParagraph("Column heading", ["original text glyphs"]),
                    _FakeParagraph("116,744", ["original numeric glyphs"]),
                ]
                assert session.docs is not None
                session.docs.page[0].pdf_paragraph = paragraphs
                session.paragraphs = ParagraphDocument(
                    paragraphs=[
                        ParagraphUnit(id=f"0:{i}", page=0, index=i, source=para.unicode)
                        for i, para in enumerate(paragraphs)
                        if legacy or i == 1
                    ]
                )
                session.paragraphs.write_json(session.out_dir / "paragraphs.json")
                persist_session_snapshot(session)
                frozen_digest = session.snapshot_sha256
                _validate_docs_against_paragraphs(
                    load_session_docs(session), session.paragraphs
                )
                typeset = self._configure_fillback(session)
                translations = {"0:1": "列名"}
                annotations, rows = {}, {}
                if legacy:
                    translations.update(
                        {"0:0": "Changed number", "0:2": "Changed number"}
                    )
                    annotations["0:0"] = {"target_digest": "stale", "placements": []}
                    rows["0:2"] = [{"target_start": -1, "target_end": -1}]

                def inject(bb, para, text):
                    self.assertEqual(para.unicode, "Column heading")
                    para.unicode = text
                    para.pdf_paragraph_composition = ["translated text glyphs"]
                    return [para]

                with patch(
                    "wenyi_babeldoc_bridge.fillback.inject_paragraph_translation",
                    side_effect=inject,
                ) as inject_mock:
                    for _ in range(2):
                        self.assertTrue(
                            fillback_session(
                                session, translations, annotations, rows=rows
                            ).exists()
                        )
                        rendered = typeset.call_args.args[0].page[0].pdf_paragraph
                        self.assertEqual(rendered[0], paragraphs[0])
                        self.assertEqual(rendered[2], paragraphs[2])
                        self.assertEqual(rendered[1].unicode, "列名")
                    self.assertEqual(inject_mock.call_count, 2)
                self.assertEqual(session.snapshot_sha256, frozen_digest)
                self.assertEqual(
                    load_session_docs(session).page[0].pdf_paragraph, paragraphs
                )
                stats = json.loads((session.out_dir / "inject_stats.json").read_text())
                self.assertEqual(stats["injected"], 1)
                self.assertEqual(stats["preserved_numeric"], 2)

    def test_restore_validates_exported_numeric_text_without_renumbering(self):
        docs = _FakeDocument(
            page=[
                _FakePage(
                    page_number=0,
                    pdf_paragraph=[
                        _FakeParagraph("12,823"),
                        _FakeParagraph("Column heading"),
                        _FakeParagraph("116,744"),
                    ],
                )
            ]
        )
        number = ParagraphUnit(id="0:0", page=0, index=0, source="12,823")
        heading = ParagraphUnit(id="0:1", page=0, index=1, source="Column heading")
        for units in ([heading], [number, heading]):
            _validate_docs_against_paragraphs(docs, ParagraphDocument(paragraphs=units))
        for units in (
            [],
            [number],
            [
                ParagraphUnit(id="0:0", page=0, index=0, source="12,824"),
                heading,
            ],
        ):
            with (
                self.subTest(units=units),
                self.assertRaisesRegex(RuntimeError, "IL does not match paragraphs"),
            ):
                _validate_docs_against_paragraphs(
                    docs, ParagraphDocument(paragraphs=units)
                )

    def test_fillback_rejects_missing_unknown_and_empty_short_cell_translations(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self._make_session(Path(directory))
            session.paragraphs = ParagraphDocument(
                paragraphs=[ParagraphUnit(id="0:0", page=0, index=0, source="Cis man")]
            )
            for translations, message in (
                ({}, "missing translations"),
                ({"0:0": "译文", "0:1": "15"}, "unknown translation id"),
                ({"0:0": " "}, "empty translation"),
            ):
                with self.subTest(translations=translations):
                    with self.assertRaisesRegex(ValueError, message):
                        fillback_session(session, translations)

    def test_fillback_rejects_an_exported_id_missing_from_frozen_il(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self._make_session(Path(directory))
            persist_session_snapshot(session)
            session.docs = None
            session.paragraphs.paragraphs.append(
                ParagraphUnit(id="0:1", page=0, index=1, source="Missing cell")
            )
            typeset = self._configure_fillback(session)
            with (
                patch(
                    "wenyi_babeldoc_bridge.fillback.inject_paragraph_translation",
                    side_effect=lambda bb, para, text: [para],
                ) as inject,
                self.assertRaisesRegex(RuntimeError, "missing editable.*0:1"),
            ):
                fillback_session(session, {"0:0": "First", "0:1": "Second"})
            inject.assert_called_once()
            typeset.assert_not_called()


@dataclass
class _FakeOverlayParagraph:
    unicode: str = "plain text"
    xobj_id: int = -1
    pdf_paragraph_composition: list[_FakeComposition] = field(default_factory=list)


@dataclass
class _FakeOverlayPage:
    pdf_paragraph: list[_FakeOverlayParagraph] = field(default_factory=list)
    pdf_rectangle: list[_FakeDebugRect] = field(default_factory=list)


@dataclass
class _FakeOverlayDocument:
    page: list[_FakeOverlayPage] = field(default_factory=list)


@dataclass
class _FakeDebugRect:
    debug_info: bool = True


class DebugFlagTests(unittest.TestCase):
    def test_debug_overlay_is_off_by_default(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "WENYI_BABELDOC_DEBUG"
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertFalse(debug_enabled())

    def test_debug_overlay_can_be_opted_in(self):
        with patch.dict(os.environ, {"WENYI_BABELDOC_DEBUG": "1"}):
            self.assertTrue(debug_enabled())
        with patch.dict(os.environ, {"WENYI_BABELDOC_DEBUG": "true"}):
            self.assertTrue(debug_enabled())
        with patch.dict(os.environ, {"WENYI_BABELDOC_DEBUG": "0"}):
            self.assertFalse(debug_enabled())

    def test_debug_overlay_paragraphs_are_stripped(self):
        overlay = _FakeOverlayParagraph(
            unicode="plain text",
            pdf_paragraph_composition=[
                _FakeComposition(_FakeStyleRun(debug_info=True, unicode="plain text"))
            ],
        )
        body = _FakeOverlayParagraph(
            unicode="Long-term LLM agents need persistent memory.",
            xobj_id=0,
            pdf_paragraph_composition=[
                _FakeComposition(_FakeStyleRun(debug_info=False, unicode="body"))
            ],
        )
        docs = _FakeOverlayDocument(
            page=[
                _FakeOverlayPage(
                    pdf_paragraph=[overlay, body],
                    pdf_rectangle=[_FakeDebugRect(), _FakeDebugRect(debug_info=False)],
                )
            ]
        )

        self.assertTrue(is_debug_overlay_paragraph(overlay))
        self.assertFalse(is_debug_overlay_paragraph(body))
        self.assertEqual(_strip_debug_overlays(docs), 1)
        self.assertEqual(docs.page[0].pdf_paragraph, [body])
        self.assertEqual(len(docs.page[0].pdf_rectangle), 1)
        self.assertFalse(docs.page[0].pdf_rectangle[0].debug_info)

    def test_restore_validation_ignores_debug_overlays(self):
        docs = _FakeDocument(
            page=[
                _FakePage(
                    page_number=0,
                    pdf_paragraph=[
                        _FakeParagraph("Original paragraph text."),
                        _FakeParagraph(
                            "figure_caption",
                            [_FakeComposition(_FakeStyleRun(debug_info=True))],
                        ),
                    ],
                )
            ]
        )
        paragraphs = ParagraphDocument(
            paragraphs=[
                ParagraphUnit(
                    id="0:0",
                    page=0,
                    index=0,
                    source="Original paragraph text.",
                ),
            ]
        )
        _validate_docs_against_paragraphs(docs, paragraphs)

    def test_restore_validation_preserves_real_layout_role_text(self):
        docs = _FakeDocument(
            page=[
                _FakePage(
                    page_number=0, pdf_paragraph=[_FakeParagraph("figure_caption")]
                )
            ]
        )
        paragraphs = ParagraphDocument(
            paragraphs=[
                ParagraphUnit(id="0:0", page=0, index=0, source="figure_caption")
            ]
        )
        _validate_docs_against_paragraphs(docs, paragraphs)

    def test_restore_validation_rejects_missing_or_changed_exported_cells(self):
        paragraphs = ParagraphDocument(
            paragraphs=[ParagraphUnit(id="0:0", page=0, index=0, source="Cis man")]
        )
        for cells in ([], [_FakeParagraph("Gender")], [_FakeParagraph(" ")]):
            with self.subTest(cells=cells):
                docs = _FakeDocument(
                    page=[_FakePage(page_number=0, pdf_paragraph=cells)]
                )
                with self.assertRaisesRegex(
                    RuntimeError, "IL does not match paragraphs"
                ):
                    _validate_docs_against_paragraphs(docs, paragraphs)


if __name__ == "__main__":
    unittest.main()
