"""Drop-folder bridge tests with an injected clock (no real sleeps)."""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from doktok_worker.drop_bridge import DropBridge


class FakeUsage(NamedTuple):
    total: int
    used: int
    free: int


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_bridge(
    tmp_path: Path,
    clock: FakeClock,
    *,
    stability_seconds: float = 8.0,
    max_file_bytes: int = 200 * 1024 * 1024,
    min_free_bytes: int = 0,
    disk_usage: Callable[[str | Path], tuple[int, int, int]] = shutil.disk_usage,
) -> tuple[DropBridge, Path, Path]:
    drop = tmp_path / "drop"
    drop.mkdir(exist_ok=True)
    files_root = tmp_path / "files"
    bridge = DropBridge(
        drop_dir=drop,
        files_root=files_root,
        tenant_id="dev",
        stability_seconds=stability_seconds,
        max_file_bytes=max_file_bytes,
        min_free_bytes=min_free_bytes,
        clock=clock,
        disk_usage=disk_usage,
    )
    return bridge, drop, files_root


def test_stable_file_from_root_moves_to_ingest_with_exact_name(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock)
    src = drop / "20261228_101500.PDF"
    src.write_bytes(b"%PDF-1.4 fake scan payload")

    assert bridge.run_once(clock.now) == []
    clock.advance(8.0)
    moved = bridge.run_once(clock.now)

    target = files_root / "dev" / "ingest" / "20261228_101500.PDF"
    assert moved == [target]
    assert target.read_bytes() == b"%PDF-1.4 fake scan payload"
    assert not src.exists()
    assert not list((files_root / "dev" / "ingest").glob(".drop-*"))


def test_enhanced_subfolder_routes_to_ingest_enhanced(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock)
    enhanced = drop / "enhanced"
    enhanced.mkdir()
    (enhanced / "scan.pdf").write_bytes(b"enhanced-pdf")

    bridge.run_once(clock.now)
    clock.advance(8.0)
    bridge.run_once(clock.now)

    assert (files_root / "dev" / "ingest.enhanced" / "scan.pdf").read_bytes() == b"enhanced-pdf"
    assert not (enhanced / "scan.pdf").exists()


def test_unstable_file_resets_stability_clock_when_size_or_mtime_changes(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=10.0)
    src = drop / "scan.pdf"
    src.write_bytes(b"part-1")

    bridge.run_once(clock.now)  # t=100 first observation
    clock.advance(6.0)
    src.write_bytes(b"part-1-and-more")  # t=106 still growing
    bridge.run_once(clock.now)  # resets stability clock to t=106
    clock.advance(7.0)  # t=113: 7s since change, 13s since first sight
    assert bridge.run_once(clock.now) == []
    assert src.exists()

    clock.advance(3.0)  # t=116: full 10s since last change
    assert bridge.run_once(clock.now) == [files_root / "dev" / "ingest" / "scan.pdf"]


@pytest.mark.parametrize(
    "name",
    [
        ".hidden.pdf",
        ".DS_Store",
        "~$scan.docx",
        "partial.pdf.part",
        "partial.PDF.TMP",
        "browser.crdownload",
        "browser.download",
        ".drop-deadbeef.part",
    ],
)
def test_temporary_lock_and_dotfiles_are_ignored(tmp_path: Path, name: str) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=0.0)
    src = drop / name
    src.write_bytes(b"unfinished")

    clock.advance(60.0)
    assert bridge.run_once(clock.now) == []
    assert src.read_bytes() == b"unfinished"
    assert not (files_root / "dev" / "ingest" / name).exists()


def test_collision_suffixes_target_without_overwriting_existing_ingest_file(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=0.0)
    ingest = files_root / "dev" / "ingest"
    ingest.mkdir(parents=True)
    existing = ingest / "scan.pdf"
    existing.write_bytes(b"original")
    (drop / "scan.pdf").write_bytes(b"from-drop")

    bridge.run_once(clock.now)
    moved = bridge.run_once(clock.now)

    assert len(moved) == 1
    assert moved[0] != existing
    assert moved[0].name.startswith("scan-") and moved[0].name.endswith(".pdf")
    assert moved[0].read_bytes() == b"from-drop"
    assert existing.read_bytes() == b"original"


def test_symlink_never_follows_or_ingests_target_content(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=0.0)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"TOP-SECRET-CONTENT")
    (drop / "secret.txt").symlink_to(secret)

    assert bridge.run_once(clock.now) == []
    assert not (files_root / "dev" / "ingest" / "secret.txt").exists()
    assert secret.read_bytes() == b"TOP-SECRET-CONTENT"


def test_fifo_and_subdirectory_are_skipped_without_blocking_or_rejecting(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=0.0)
    os.mkfifo(drop / "pipe.pdf")
    subdir = drop / "subfolder.pdf"
    subdir.mkdir()
    (subdir / "inner.pdf").write_bytes(b"nested")

    assert bridge.run_once(clock.now) == []
    clock.advance(30.0)
    assert bridge.run_once(clock.now) == []
    assert stat.S_ISFIFO((drop / "pipe.pdf").lstat().st_mode)
    assert subdir.is_dir()
    assert not (drop / "_rejected").exists() or not list((drop / "_rejected").iterdir())
    assert not (files_root / "dev" / "ingest" / "pipe.pdf").exists()


def test_oversize_and_bad_extension_move_to_rejected_and_never_loop(tmp_path: Path) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(
        tmp_path, clock, stability_seconds=0.0, max_file_bytes=100
    )
    (drop / "malware.exe").write_bytes(b"MZ")
    (drop / "script.sh").write_bytes(b"#!/bin/sh")
    (drop / "huge.pdf").write_bytes(b"x" * 101)
    (drop / "ok.pdf").write_bytes(b"ok")

    bridge.run_once(clock.now)
    moved = bridge.run_once(clock.now)
    rejected = sorted(p.name for p in (drop / "_rejected").iterdir())

    assert rejected == ["huge.pdf", "malware.exe", "script.sh"]
    assert [p.name for p in moved] == ["ok.pdf"]
    assert not (files_root / "dev" / "ingest" / "malware.exe").exists()
    assert not (files_root / "dev" / "ingest" / "huge.pdf").exists()

    clock.advance(60.0)
    assert bridge.run_once(clock.now) == []
    assert sorted(p.name for p in (drop / "_rejected").iterdir()) == rejected


def test_low_disk_free_pauses_all_moves(tmp_path: Path) -> None:
    clock = FakeClock()
    usage = FakeUsage(total=10_000, used=9_900, free=100)
    bridge, drop, files_root = _make_bridge(
        tmp_path,
        clock,
        stability_seconds=0.0,
        min_free_bytes=1024,
        disk_usage=lambda _p: usage,
    )
    src = drop / "scan.pdf"
    src.write_bytes(b"pdf-bytes")

    assert bridge.run_once(clock.now) == []
    clock.advance(60.0)
    assert bridge.run_once(clock.now) == []
    assert src.exists() and src.read_bytes() == b"pdf-bytes"
    assert not (files_root / "dev" / "ingest" / "scan.pdf").exists()


def test_source_modified_during_copy_removes_published_target_and_keeps_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=0.0)
    src = drop / "scan.pdf"
    src.write_bytes(b"original-content")
    target = files_root / "dev" / "ingest" / "scan.pdf"
    real_replace = os.replace

    def replace_and_modify_source(src_path: Any, dst_path: Any) -> None:
        real_replace(src_path, dst_path)
        dst = Path(dst_path)
        if dst == target:
            # Simulate a scanner still writing over the source after our snapshot copy.
            src.write_bytes(b"original-content-plus-more-pages")

    monkeypatch.setattr(os, "replace", replace_and_modify_source)
    bridge.run_once(clock.now)
    assert bridge.run_once(clock.now) == []
    assert src.read_bytes() == b"original-content-plus-more-pages"
    assert not target.exists()
    if (files_root / "dev" / "ingest").exists():
        assert not list((files_root / "dev" / "ingest").glob(".drop-*"))


def test_invalid_tenant_id_rejected(tmp_path: Path) -> None:
    clock = FakeClock()
    with pytest.raises(ValueError):
        DropBridge(
            drop_dir=tmp_path / "drop",
            files_root=tmp_path / "files",
            tenant_id="../evil",
            clock=clock,
        )


def test_cross_filesystem_publish_never_renames_across_drop_and_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    clock = FakeClock()
    bridge, drop, files_root = _make_bridge(tmp_path, clock, stability_seconds=0.0)
    src = drop / "scan.pdf"
    src.write_bytes(b"cross-device-payload")
    ingest = files_root / "dev" / "ingest"
    real_replace = os.replace

    def no_cross_fs_replace(src_path: Any, dst_path: Any) -> None:
        # Simulate EXDEV if code ever tried to rename directly from drop into ingest.
        if Path(src_path).parent == drop and Path(dst_path).parent != drop:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(src_path, dst_path)

    monkeypatch.setattr(os, "replace", no_cross_fs_replace)
    bridge.run_once(clock.now)
    clock.advance(1.0)
    moved = bridge.run_once(clock.now)

    assert moved == [ingest / "scan.pdf"]
    assert moved[0].read_bytes() == b"cross-device-payload"
    assert not src.exists()
