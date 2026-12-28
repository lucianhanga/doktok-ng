"""LAN SMB drop-folder bridge (ticket #1189).

Moves stable files dropped into the Samba share (``/drop`` -> ``ingest`` and
``/drop/enhanced`` -> ``ingest.enhanced``) for one configured tenant, so the normal
``worker`` folder pipeline handles MIME detection, dedup, OCR and ingestion.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import signal
import stat
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import FrameType

from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.stability import FileObservation, StabilityTracker
from doktok_core.logging_setup import configure_logging

logger = logging.getLogger("doktok.worker.drop_bridge")

ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".tif",
        ".tiff",
        ".webp",
        ".bmp",
        ".gif",
        ".heic",
        ".txt",
        ".md",
        ".csv",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".rtf",
    }
)

_IGNORED_SUFFIXES = (".part", ".tmp", ".crdownload", ".download")
_CHUNK_SIZE = 1024 * 1024
_WARNING_THROTTLE_SECONDS = 60.0
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def _is_ignored_name(name: str) -> bool:
    lowered = name.lower()
    return name.startswith(".") or name.startswith("~$") or lowered.endswith(_IGNORED_SUFFIXES)


def _unique_target(directory: Path, name: str) -> Path:
    target = directory / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    return directory / f"{stem}-{uuid.uuid4().hex[:8]}{suffix}"


def _identity(st: os.stat_result) -> tuple[int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


class DropBridge:
    def __init__(
        self,
        *,
        drop_dir: str | Path = "/drop",
        files_root: str | Path = "/data/files",
        tenant_id: str = "dev",
        stability_seconds: float = 8.0,
        poll_seconds: float = 3.0,
        max_file_bytes: int = 200 * 1024 * 1024,
        min_free_bytes: int = 1024 * 1024 * 1024,
        clock: Callable[[], float] = time.monotonic,
        disk_usage: Callable[[str | Path], tuple[int, int, int]] = shutil.disk_usage,
    ) -> None:
        if stability_seconds < 0:
            raise ValueError("stability_seconds must be >= 0")
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be > 0")
        self._layout = FilesystemLayout(files_root, tenant_id)
        self._enhanced_layout = FilesystemLayout(
            files_root, tenant_id, ingest_dir="ingest.enhanced"
        )
        self._tenant_id = tenant_id
        self._drop_dir = Path(drop_dir)
        self._rejected_dir = self._drop_dir / "_rejected"
        self._enhanced_source_dir = self._drop_dir / "enhanced"
        self._stability_seconds = stability_seconds
        self._poll_seconds = poll_seconds
        self._max_file_bytes = max_file_bytes
        self._min_free_bytes = min_free_bytes
        self._clock = clock
        self._disk_usage = disk_usage
        self._tracker = StabilityTracker(stability_seconds)
        self._known_paths: set[str] = set()
        self._last_warning_at: dict[str, float] = {}
        self._stop_event = threading.Event()

    @classmethod
    def from_env(cls) -> DropBridge:
        env = os.environ
        files_root = (
            env.get("DOKTOK_DROP_FILES_ROOT") or env.get("DOKTOK_FILES_ROOT") or "/data/files"
        )
        max_mb = float(env.get("DOKTOK_DROP_MAX_FILE_MB", "200"))
        min_free_mb = float(env.get("DOKTOK_DROP_MIN_FREE_MB", "1024"))
        if max_mb <= 0 or min_free_mb < 0:
            raise ValueError("DOKTOK_DROP_MAX_FILE_MB must be > 0 and MIN_FREE_MB >= 0")
        return cls(
            drop_dir=env.get("DOKTOK_DROP_DIR", "/drop"),
            files_root=files_root,
            tenant_id=env.get("DOKTOK_DROP_TENANT_ID", "dev"),
            stability_seconds=float(env.get("DOKTOK_DROP_STABLE_SECONDS", "8")),
            poll_seconds=float(env.get("DOKTOK_DROP_POLL_SECONDS", "3")),
            max_file_bytes=int(max_mb * 1024 * 1024),
            min_free_bytes=int(min_free_mb * 1024 * 1024),
        )

    def stop(self) -> None:
        self._stop_event.set()

    def run_forever(self) -> None:
        logger.info(
            "drop bridge started: drop_dir=%s tenant=%s stability=%.1fs poll=%.1fs",
            self._drop_dir,
            self._tenant_id,
            self._stability_seconds,
            self._poll_seconds,
        )
        while not self._stop_event.is_set():
            try:
                self.run_once(self._clock())
            except Exception:  # noqa: BLE001 - bridge must survive a bad pass and keep polling
                logger.exception("unexpected error during drop bridge pass")
            self._stop_event.wait(self._poll_seconds)

    def run_once(self, now: float | None = None) -> list[Path]:
        now = self._clock() if now is None else now
        current_seen: set[str] = set()
        stable_candidates: list[tuple[Path, Path, os.stat_result]] = []
        sources = (
            (self._drop_dir, self._layout.ingest),
            (self._enhanced_source_dir, self._enhanced_layout.ingest),
        )
        for source_dir, target_dir in sources:
            self._scan_source(source_dir, target_dir, now, current_seen, stable_candidates)
        for stale in self._known_paths - current_seen:
            self._tracker.forget(stale)
        self._known_paths = current_seen

        if not self._has_free_space(stable_candidates):
            return []

        moved: list[Path] = []
        for src, target_dir, st in stable_candidates:
            published = self._publish(src, st, target_dir)
            if published is not None:
                moved.append(published)
        return moved

    def _scan_source(
        self,
        source_dir: Path,
        target_dir: Path,
        now: float,
        current_seen: set[str],
        stable_candidates: list[tuple[Path, Path, os.stat_result]],
    ) -> None:
        try:
            entries = sorted(source_dir.iterdir())
        except FileNotFoundError:
            return
        except OSError:
            logger.warning("cannot list drop source directory %s", source_dir, exc_info=True)
            return

        for entry in entries:
            if _is_ignored_name(entry.name):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                self._handle_symlink(entry, now)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            ext = entry.suffix.lower()
            if ext not in ALLOWED_EXTENSIONS or st.st_size > self._max_file_bytes:
                self._reject(entry, st, now, reason="extension or size")
                continue
            key = str(entry)
            current_seen.add(key)
            observation = FileObservation(path=key, size=st.st_size, mtime=st.st_mtime)
            if self._tracker.is_stable(observation, now):
                stable_candidates.append((entry, target_dir, st))

    def _handle_symlink(self, entry: Path, now: float) -> None:
        self._tracker.forget(str(entry))
        try:
            entry.unlink()
        except OSError:
            self._warn_throttled(f"symlink-unlink:{entry}", now, "cannot remove symlink %s", entry)
            return
        logger.warning("removed symlink from drop folder %s (never followed)", entry.name)

    def _reject(self, src: Path, st: os.stat_result, now: float, *, reason: str) -> None:
        self._tracker.forget(str(src))
        try:
            self._rejected_dir.mkdir(parents=True, exist_ok=True)
            dest = _unique_target(self._rejected_dir, src.name)
            os.replace(src, dest)
        except OSError:
            self._warn_throttled(f"reject-err:{src.name}", now, "cannot reject %s", src.name)
            return
        self._warn_throttled(
            f"rejected:{reason}", now, "moved rejected drop file to %s (%s)", dest, reason
        )

    def _has_free_space(self, stable_candidates: list[tuple[Path, Path, os.stat_result]]) -> bool:
        required_by_target: dict[Path, int] = {}
        for _, target_dir, st in stable_candidates:
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                logger.warning("cannot create ingest directory %s", target_dir, exc_info=True)
                return False
            required_by_target[target_dir] = required_by_target.get(target_dir, 0) + max(
                st.st_size, 0
            )
        if not required_by_target:
            return True
        for target_dir, size in required_by_target.items():
            try:
                free = self._disk_usage(target_dir)[2]
            except OSError:
                logger.warning("cannot read free space for %s", target_dir, exc_info=True)
                return False
            if free < self._min_free_bytes + size:
                self._warn_throttled(
                    "low_disk",
                    self._clock(),
                    "low free disk space on %s (%d bytes free, need > %d); pausing drop bridge",
                    target_dir,
                    free,
                    self._min_free_bytes,
                )
                return False
        return True

    def _publish(self, src: Path, initial_st: os.stat_result, target_dir: Path) -> Path | None:
        fd: int | None = None
        tmp_path: Path | None = None
        published: Path | None = None
        try:
            fd = os.open(str(src), os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK)
            os.set_blocking(fd, True)
            opened_st = os.fstat(fd)
            if not stat.S_ISREG(opened_st.st_mode) or _identity(opened_st) != _identity(initial_st):
                self._tracker.forget(str(src))
                return None
            if opened_st.st_size > self._max_file_bytes:
                self._reject(src, opened_st, self._clock(), reason="size after open")
                return None

            target = _unique_target(target_dir, src.name)
            tmp_path = target_dir / f".drop-{uuid.uuid4().hex}.part"
            out_fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                total = 0
                while chunk := os.read(fd, _CHUNK_SIZE):
                    total += len(chunk)
                    if total > opened_st.st_size or total > self._max_file_bytes:
                        raise OSError(
                            errno.EFBIG,
                            "source grew beyond initial size during copy",
                            str(src),
                        )
                    view = memoryview(chunk)
                    while view:
                        written = os.write(out_fd, view)
                        view = view[written:]
                if total != opened_st.st_size:
                    raise OSError(
                        errno.EIO,
                        f"byte count mismatch ({total} != {opened_st.st_size})",
                        str(src),
                    )
                os.fsync(out_fd)
                os.fchmod(out_fd, 0o644)
            finally:
                os.close(out_fd)

            os.replace(tmp_path, target)
            published = target

            current_fd_st = os.fstat(fd)
            try:
                fresh_path_st = os.stat(src, follow_symlinks=False)
            except OSError:
                fresh_path_st = None
            if fresh_path_st is None or not (
                _identity(opened_st) == _identity(current_fd_st) == _identity(fresh_path_st)
            ):
                target.unlink(missing_ok=True)
                published = None
                self._tracker.forget(str(src))
                self._warn_throttled(
                    f"changed:{src.name}",
                    self._clock(),
                    "drop source changed during copy; removed staged target and kept %s",
                    src.name,
                )
                return None

            src.unlink()
            self._tracker.forget(str(src))
            logger.info(
                "bridged drop file %s -> tenant=%s folder=%s", src.name, self._tenant_id, target
            )
            return target
        except FileNotFoundError:
            self._tracker.forget(str(src))
            if published is not None:
                published.unlink(missing_ok=True)
            return None
        except OSError:
            self._tracker.forget(str(src))
            if published is not None:
                try:
                    published.unlink(missing_ok=True)
                except OSError:
                    logger.warning("could not clean up unpublished target %s", published)
            logger.warning("failed to bridge drop file %s", src.name, exc_info=True)
            return None
        finally:
            if fd is not None:
                with suppress(OSError):
                    os.close(fd)
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("could not clean temporary drop file %s", tmp_path)

    def _warn_throttled(self, key: str, now: float, msg: str, *args: object) -> None:
        last = self._last_warning_at.get(key)
        if last is None or (now - last) >= _WARNING_THROTTLE_SECONDS:
            self._last_warning_at[key] = now
            logger.warning(msg, *args)


def main() -> None:
    configure_logging(
        json_format=os.environ.get("DOKTOK_LOG_FORMAT", "json") == "json",
        level=os.environ.get("DOKTOK_LOG_LEVEL", "INFO"),
    )
    bridge = DropBridge.from_env()

    def _handle_stop(_signum: int, _frame: FrameType | None) -> None:
        bridge.stop()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    try:
        bridge.run_forever()
    except KeyboardInterrupt:
        pass
    finally:
        logger.info("drop bridge stopped")


if __name__ == "__main__":
    main()
