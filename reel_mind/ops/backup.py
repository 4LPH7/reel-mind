"""SQLite-safe backup and restore for Reel Mind state, config, and Obsidian vault."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from reel_mind.config import AppConfig


@dataclass(frozen=True)
class BackupResult:
    """Summary of a created backup archive."""

    archive_path: Path
    file_count: int
    size_bytes: int


@dataclass(frozen=True)
class RestoreResult:
    """Summary of restoring from a backup archive."""

    archive_path: Path
    restored_files: int


def create_backup(cfg: AppConfig, *, output_path: Path | None = None) -> BackupResult:
    """Create a secret-free zip backup using sqlite3.Connection.backup()."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    backups_dir = cfg.resolved_db_path.parent / "backups"
    target = output_path or (backups_dir / f"reel-mind-backup-{stamp}.zip")
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    file_count = 0
    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_dir = Path(tmp_str)
        db_path = cfg.resolved_db_path
        tmp_db: Path | None = None
        if db_path.exists():
            tmp_db = tmp_dir / "state.db"
            src_conn = sqlite3.connect(db_path, timeout=10.0)
            dst_conn = sqlite3.connect(tmp_db)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

        tmp_zip = tmp_dir / "backup.zip"
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if tmp_db is not None and tmp_db.exists():
                zf.write(tmp_db, arcname="data/state.db")
                file_count += 1

            cfg_file = cfg.base_dir / "config.yaml"
            if cfg_file.exists():
                zf.write(cfg_file, arcname="config.yaml")
                file_count += 1

            vault_dir = cfg.resolved_vault_dir
            if vault_dir.exists():
                for path in sorted(vault_dir.rglob("*")):
                    if not path.is_file():
                        continue
                    rel = path.relative_to(vault_dir)
                    # Skip Obsidian workspace caches & temp files
                    if ".obsidian" in rel.parts or path.name.startswith(".tmp_"):
                        continue
                    zf.write(path, arcname=f"vault/{rel.as_posix()}")
                    file_count += 1

        shutil.move(str(tmp_zip), str(target))

    return BackupResult(
        archive_path=target,
        file_count=file_count,
        size_bytes=target.stat().st_size,
    )


def restore_backup(
    cfg: AppConfig,
    archive_path: Path,
    *,
    force: bool = False,
) -> RestoreResult:
    """Restore state.db, config.yaml, and vault/ safely with path traversal checks."""
    src = archive_path.resolve()
    if not src.exists():
        raise FileNotFoundError(f"Backup archive not found: {src}")

    db_path = cfg.resolved_db_path
    if db_path.exists() and not force:
        raise FileExistsError(
            f"Database already exists at {db_path}; pass --force to overwrite."
        )

    restored = 0
    vault_dir = cfg.resolved_vault_dir
    base_dir = cfg.base_dir.resolve()

    with zipfile.ZipFile(src, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            parts = Path(member.filename).parts
            if ".." in parts or Path(member.filename).is_absolute():
                raise ValueError(f"Unsafe archive entry: {member.filename!r}")

            if member.filename == "data/state.db":
                dest = db_path.resolve()
                for suffix in ("-wal", "-shm"):
                    Path(f"{dest}{suffix}").unlink(missing_ok=True)
            elif member.filename == "config.yaml":
                dest = (base_dir / "config.yaml").resolve()
            elif parts and parts[0] == "vault" and len(parts) > 1:
                rel = Path(*parts[1:])
                dest = (vault_dir.resolve() / rel).resolve()
                if not dest.is_relative_to(vault_dir.resolve()):
                    raise ValueError(f"Unsafe vault entry: {member.filename!r}")
            else:
                continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src_stream, dest.open("wb") as out_stream:
                shutil.copyfileobj(src_stream, out_stream)
            restored += 1

    return RestoreResult(archive_path=src, restored_files=restored)
