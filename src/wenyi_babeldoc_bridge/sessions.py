"""Durable extract sessions: the frozen snapshot, its manifest and recovery."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wenyi_babeldoc_bridge import pipeline
from wenyi_babeldoc_bridge.schema import (
    is_debug_overlay_paragraph,
    is_passthrough_paragraph,
    make_paragraph_id,
)

SESSION_SNAPSHOT_SCHEMA = "wenyi-babeldoc-session/v4"
_LEGACY_BASELINE_SCHEMA = "wenyi-babeldoc-session/v3"
SESSION_MANIFEST_NAME = "session.json"
SESSION_IL_NAME = "styles_and_formulas.native.json.gz"
SESSION_MEDIABOX_NAME = "mediabox.json"


class UnusableSessionError(RuntimeError):
    """A saved session that no retry can load; only a new extraction helps."""


@dataclass
class ExtractSession:
    """Holds one durable frozen IL snapshot for later fillback."""

    session_id: str
    pdf_path: str
    pages_spec: str | None
    work_dir: Path
    out_dir: Path
    bb: dict[str, Any]
    cfg: Any
    docs: Any | None
    temp_pdf_path: str
    mediabox_data: Any
    pm: Any
    paragraphs: Any
    styles_path: Path
    snapshot_path: Path
    snapshot_sha256: str
    restored: bool = False
    preserved_paragraph_ids: tuple[str, ...] = ()
    legacy_formula_baselines: bool = False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def _atomic_write_native(path: Path, value: Any) -> str:
    temp_path = path.with_name(path.name + ".tmp")
    try:
        digest = value.write_checkpoint(temp_path)
        os.replace(temp_path, path)
        return digest
    finally:
        temp_path.unlink(missing_ok=True)


def persist_session_snapshot(session: ExtractSession) -> None:
    """Atomically publish the immutable IL and metadata needed after restart."""
    from wenyi_babeldoc_bridge import _native

    if session.docs is None:
        raise RuntimeError("cannot snapshot a session without IL")

    out_dir = session.out_dir.resolve()
    snapshot_path = out_dir / SESSION_IL_NAME
    mediabox_path = out_dir / SESSION_MEDIABOX_NAME
    paragraphs_path = out_dir / "paragraphs.json"
    pdf_path = Path(session.pdf_path).resolve()
    temp_pdf_path = Path(session.temp_pdf_path).resolve()

    snapshot_digest = _atomic_write_native(snapshot_path, session.docs)
    atomic_write_json(mediabox_path, session.mediabox_data or {})

    files = {
        "source_pdf": pdf_path.relative_to(out_dir).as_posix(),
        "working_pdf": temp_pdf_path.relative_to(out_dir).as_posix(),
        "il_snapshot": snapshot_path.name,
        "mediabox": mediabox_path.name,
        "paragraphs": paragraphs_path.name,
    }
    hashes = {
        name: snapshot_digest
        if name == "il_snapshot"
        else _sha256(out_dir / relative_path)
        for name, relative_path in files.items()
    }
    manifest = {
        "schema": SESSION_SNAPSHOT_SCHEMA,
        "session_id": session.session_id,
        "pages_spec": session.pages_spec,
        "babeldoc_version": pipeline.babeldoc_version(),
        "engine_revision": _native.BABELDOC_REVISION,
        "preserved_paragraph_ids": list(session.preserved_paragraph_ids),
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        "files": files,
        "sha256": hashes,
    }
    atomic_write_json(out_dir / SESSION_MANIFEST_NAME, manifest)
    session.snapshot_path = snapshot_path
    session.snapshot_sha256 = hashes["il_snapshot"]


def load_session_docs(session: ExtractSession) -> Any:
    """Load a fresh copy of the pristine IL so repeated fillback is idempotent."""
    from wenyi_babeldoc_bridge.native import Document

    if not session.snapshot_path.is_file():
        raise UnusableSessionError(
            f"session IL snapshot missing: {session.snapshot_path}"
        )
    try:
        return Document.restore_checkpoint(
            session.snapshot_path, session.snapshot_sha256
        )
    except RuntimeError as error:
        # The native reader rejects damaged data and data of another version.
        raise UnusableSessionError(str(error)) from error


def _resolve_session_file(out_dir: Path, relative_path: object) -> Path:
    if not isinstance(relative_path, str) or not relative_path:
        raise UnusableSessionError("session snapshot contains an invalid file path")
    resolved = (out_dir / relative_path).resolve()
    if resolved != out_dir and out_dir not in resolved.parents:
        raise UnusableSessionError(
            "session snapshot file escapes its session directory"
        )
    return resolved


def _paragraph_pairs_from_docs(
    docs: Any, *, exported_ids: set[str]
) -> list[tuple[str, str]]:
    from wenyi_babeldoc_bridge.schema import (  # type: ignore
        is_translatable_unicode,
        make_paragraph_id,
    )

    pairs: list[tuple[str, str]] = []
    for page in docs.page:
        for index, para in enumerate(page.pdf_paragraph or []):
            pid = make_paragraph_id(int(page.page_number), index)
            # Older sessions exported fixed glyphs too. Validate those entries,
            # but allow new sessions to omit them without renumbering the IL.
            if is_passthrough_paragraph(para) and pid not in exported_ids:
                continue
            if (
                pid not in exported_ids
                and para.pdf_paragraph_composition
                and all(
                    getattr(comp, "pdf_formula", None) is not None
                    for comp in para.pdf_paragraph_composition
                )
            ):
                continue
            source = para.unicode or ""
            if not is_debug_overlay_paragraph(para) and is_translatable_unicode(source):
                pairs.append((pid, str(source)))
    return pairs


def _validate_docs_against_paragraphs(
    docs: Any, paragraphs: Any, preserved_ids: tuple[str, ...] = ()
) -> None:
    exported_ids = {unit.id for unit in paragraphs.paragraphs}
    original_ids = {
        make_paragraph_id(int(page.page_number), index)
        for page in docs.page
        for index, _ in enumerate(page.pdf_paragraph or [])
    }
    preserved = set(preserved_ids)
    if (
        len(preserved) != len(preserved_ids)
        or preserved - original_ids
        or preserved & exported_ids
    ):
        raise UnusableSessionError("session preserved paragraph inventory is invalid")
    expected = [
        (
            unit.id,
            unit.original_source if unit.original_source is not None else unit.source,
        )
        for unit in paragraphs.paragraphs
    ]
    actual = [
        pair
        for pair in _paragraph_pairs_from_docs(docs, exported_ids=exported_ids)
        if pair[0] not in preserved
    ]
    if actual == expected:
        return
    mismatch = next(
        (
            index
            for index, (left, right) in enumerate(zip(actual, expected))
            if left != right
        ),
        min(len(actual), len(expected)),
    )
    raise UnusableSessionError(
        "session IL does not match paragraphs.json "
        f"(IL={len(actual)}, paragraphs={len(expected)}, first mismatch={mismatch})"
    )


def restore_session(*, session_id: str, out_dir: Path) -> ExtractSession:
    """Restore a frozen session without rerunning BabelDOC layout analysis."""
    session, _ = restore_session_with_docs(session_id=session_id, out_dir=out_dir)
    return session


def restore_session_with_docs(
    *, session_id: str, out_dir: Path
) -> tuple[ExtractSession, Any]:
    """Return metadata and the validated graph separately; only cache metadata."""
    from wenyi_babeldoc_bridge import _native
    from wenyi_babeldoc_bridge.schema import ParagraphDocument  # type: ignore

    out_dir = out_dir.resolve()
    manifest_path = out_dir / SESSION_MANIFEST_NAME
    if not manifest_path.is_file():
        if (out_dir / "styles_and_formulas.json").exists():
            raise UnusableSessionError(
                "Legacy BabelDOC session is incompatible; extract the PDF again"
            )
        raise FileNotFoundError(f"durable session not found: {session_id}")

    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") not in (
        SESSION_SNAPSHOT_SCHEMA,
        _LEGACY_BASELINE_SCHEMA,
    ):
        raise UnusableSessionError(
            "unsupported session snapshot schema; extract the PDF again"
        )
    if payload.get("session_id") != session_id:
        raise UnusableSessionError("session snapshot id mismatch")
    preserved_ids = payload.get("preserved_paragraph_ids", [])
    if not isinstance(preserved_ids, list) or any(
        not isinstance(pid, str) for pid in preserved_ids
    ):
        raise UnusableSessionError("session preserved paragraph inventory is invalid")
    if payload.get("babeldoc_version") != pipeline.babeldoc_version():
        raise UnusableSessionError(
            "session BabelDOC version mismatch: "
            f"snapshot={payload.get('babeldoc_version')}, current={pipeline.babeldoc_version()}; "
            "extract the PDF again"
        )
    if payload.get("engine_revision") != _native.BABELDOC_REVISION:
        raise UnusableSessionError(
            "session engine revision mismatch; extract the PDF again"
        )
    current_python = f"{sys.version_info.major}.{sys.version_info.minor}"
    if payload.get("python_version") != current_python:
        raise UnusableSessionError(
            "session Python version mismatch: "
            f"snapshot={payload.get('python_version')}, current={current_python}"
        )

    files = payload.get("files")
    hashes = payload.get("sha256")
    if not isinstance(files, dict) or not isinstance(hashes, dict):
        raise UnusableSessionError("session snapshot file manifest is invalid")
    resolved = {
        name: _resolve_session_file(out_dir, path) for name, path in files.items()
    }
    required = {"source_pdf", "working_pdf", "il_snapshot", "mediabox", "paragraphs"}
    if set(resolved) != required:
        raise UnusableSessionError("session snapshot file manifest is incomplete")
    for name, path in resolved.items():
        expected_hash = hashes.get(name)
        if not path.is_file() or not isinstance(expected_hash, str):
            raise UnusableSessionError(f"session snapshot file missing: {name}")
        # Native restore checks the IL before decompressing it.
        if name != "il_snapshot" and _sha256(path) != expected_hash:
            raise UnusableSessionError(f"session snapshot checksum mismatch: {name}")

    paragraphs = ParagraphDocument.read_json(resolved["paragraphs"])
    raw_mediabox = json.loads(resolved["mediabox"].read_text(encoding="utf-8"))
    if not isinstance(raw_mediabox, dict):
        raise UnusableSessionError("session mediabox snapshot is invalid")
    mediabox_data = {int(key): value for key, value in raw_mediabox.items()}
    bb = pipeline.require_babeldoc()
    work_dir = out_dir / "working"
    cfg, pm = pipeline.build_translation_config(
        bb,
        pdf_path=resolved["source_pdf"],
        pages_spec=payload.get("pages_spec"),
        out_dir=out_dir,
        work_dir=work_dir,
        load_layout_model=False,
    )
    session = ExtractSession(
        session_id=session_id,
        pdf_path=str(resolved["source_pdf"]),
        pages_spec=payload.get("pages_spec"),
        work_dir=work_dir,
        out_dir=out_dir,
        bb=bb,
        cfg=cfg,
        docs=None,
        temp_pdf_path=str(resolved["working_pdf"]),
        mediabox_data=mediabox_data,
        pm=pm,
        paragraphs=paragraphs,
        styles_path=out_dir / "styles_and_formulas.json",
        snapshot_path=resolved["il_snapshot"],
        snapshot_sha256=hashes["il_snapshot"],
        restored=True,
        preserved_paragraph_ids=tuple(preserved_ids),
        legacy_formula_baselines=payload["schema"] == _LEGACY_BASELINE_SCHEMA,
    )
    docs = load_session_docs(session)
    _validate_docs_against_paragraphs(docs, paragraphs, session.preserved_paragraph_ids)
    return session, docs
