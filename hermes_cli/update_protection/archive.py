"""A single private, verified recovery point per source update or staged activation."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import sys
from uuid import uuid4
from zipfile import ZipFile

from gateway.status import live_gateway_pid_for_home, read_runtime_status
from hermes_cli import backup, update_receipt
from hermes_cli.update_protection.records import compare_database
from hermes_constants import (
    get_default_hermes_root, get_hermes_home, reset_hermes_home_override, set_hermes_home_override,
)
from hermes_dir_acl import is_reparse_point
from hermes_state_holders import foreign_state_db_holders

_DATABASES = (".db", ".sqlite", ".sqlite3")
_SIDECARS = tuple(ext + tail for ext in _DATABASES for tail in ("-wal", "-shm", "-journal"))


def _destination(root: Path) -> Path:
    # A fresh directory protects the ZIP, its unpacked databases and the local diagnostic.
    # Windows mkdir(0700) creates a protected DACL starting with Python 3.13.
    if os.name == "nt" and sys.version_info < (3, 13):
        raise OSError("Windows update backups require Python 3.13 or newer")
    base = Path.home().resolve(strict=True) / ".hermes-update-backups"
    if base.is_relative_to(root) or any(os.path.lexists(p / ".git") for p in (base, *base.parents)):
        raise OSError("Backup storage must be outside the home and source control")
    base.mkdir(mode=0o700, exist_ok=True)
    if is_reparse_point(base) or (os.name != "nt" and (base.stat().st_uid != os.getuid()
                                                       or base.stat().st_mode & 0o077)):
        raise OSError("Unsafe backup directory")
    directory = base / uuid4().hex
    directory.mkdir(mode=0o700)
    return directory / "home.zip"


def _inventory(root: Path, archive: Path) -> dict[str, Path]:
    files = {rel.as_posix(): path for path, rel in backup._iter_backup_files(root, archive, strict=True)
             if not path.name.endswith(_SIDECARS)}
    if any(name.startswith(backup._EXTERNAL_PREFIX) for name in files):
        raise ValueError("Reserved external backup namespace")
    user = Path.home().resolve(strict=True)
    for _, profile in update_receipt._profile_homes():
        token = set_hermes_home_override(profile)
        try:
            external = backup._collect_memory_provider_external_paths(strict=True)
        finally:
            reset_hermes_home_override(token)
        for base in external:
            resolved = base.resolve(strict=True)
            if resolved != base.absolute() or archive.is_relative_to(resolved):
                raise ValueError("Unsafe external memory path")
            resolved.relative_to(user)
            paths = (p for p, _ in backup._iter_backup_files(base, archive, strict=True)) if base.is_dir() else [base]
            for path in paths:
                if path.name.endswith(_SIDECARS):
                    continue
                if not path.is_file():
                    raise ValueError("Unreadable external memory file")
                if path.is_relative_to(root):
                    if path.relative_to(root).as_posix() not in files:
                        raise ValueError("Declared memory file excluded from home backup")
                else:
                    files[backup._EXTERNAL_PREFIX + path.relative_to(user).as_posix()] = path
    return files


def _volatile(name: str) -> bool:
    if name.endswith(_DATABASES):
        return False
    parts = Path(name).parts
    if parts[0] == "profiles":
        parts = parts[2:]
    return bool(parts) and (parts[0] == "logs" or parts in {
        ("gateway_state.json",), ("gateway.lock",), ("processes.json",),
        ("state", "gateway.lifecycle.json"), (".gateway-planned-stop.json",),
    })


def _fingerprint(files: dict[str, Path]) -> str:
    result = {}
    for name, path in files.items():
        if _volatile(name):
            continue
        for item in (path, Path(f"{path}-wal")) if path.suffix in _DATABASES else (path,):
            if item != path and not item.exists():
                continue
            stat = item.stat()
            if item == path or stat.st_size:
                result[str(item)] = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    return hashlib.sha256(repr(sorted(result.items())).encode("utf-8")).hexdigest()


def _require_idle(files: dict[str, Path]) -> None:
    for _, home in update_receipt._profile_homes():
        if live_gateway_pid_for_home(home) or update_receipt._socket_identity(home):
            raise ValueError("Gateway still running")
    for path in files.values():
        if path.suffix in _DATABASES and foreign_state_db_holders(path):
            raise ValueError(f"Database still in use: {path}")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _compare(archive: Path, files: dict[str, Path], *, exact: bool) -> None:
    with ZipFile(archive) as zf:
        names = set(zf.namelist())
        if not names or len(names) != len(zf.infolist()) or (exact and names != files.keys()):
            raise ValueError("Archive inventory mismatch")
        for name in files.keys() - names:
            if name.endswith(_DATABASES) and not backup.verify_sqlite_integrity(files[name], max_bytes=0)["valid"]:
                raise ValueError(f"New database failed integrity check: {name}")
        for name in names:
            if not exact and _volatile(name):
                continue
            path = files[name]
            try:
                if path.suffix in _DATABASES:
                    compare_database(zf, name, path, archive.parent, exact=exact)
                else:
                    with zf.open(name) as stream:
                        saved = hashlib.file_digest(stream, "sha256").hexdigest()
                    if not _volatile(name) and saved != _digest(path):
                        raise ValueError("File content changed")
            except Exception as exc:
                raise ValueError(f"{name}: {exc}") from exc


def _failure(directory: Path | None, phase: str, error: BaseException) -> OSError:
    message = f"{phase} failed. Pause rollout and review the private backup directory."
    if directory:
        try:
            with (directory / "verification.txt").open("a", encoding="utf-8") as report:
                print(f"{phase}: {type(error).__name__}: {error}", file=report)
            message += f" Backup ID: {directory.name}"
        except OSError:
            message += " Could not save the private diagnostic."
    update_receipt.record_step(phase, False, message)
    return OSError(message)


def capture() -> dict[str, str]:
    """Return only JSON-safe identity data for the fresh interpreter."""
    archive = None
    try:
        active = get_hermes_home().resolve(strict=True)
        root = get_default_hermes_root().resolve(strict=True)
        if active not in {home.resolve() for _, home in update_receipt._profile_homes()}:
            raise ValueError("Active profile is not in the update inventory")
        archive = _destination(root)
        with backup._backup_operation_lock(root):
            files = _inventory(root, archive)
            if active / "state.db" not in files.values():
                raise ValueError("Missing active state.db")
            _require_idle(files)
            before = _fingerprint(files)
            sizes = [p.stat().st_size for p in files.values()]
            if not sizes or shutil.disk_usage(archive.parent).free < sum(sizes) + max(sizes):
                raise OSError("Empty home or insufficient backup space")
            if backup._write_full_zip_backup_locked(
                archive, root, [], inventory=[(p, Path(name)) for name, p in files.items()],
                sqlite_suffixes=_DATABASES,
            ) != archive:
                raise OSError("Incomplete full backup")
            _compare(archive, files, exact=True)
            digest = _digest(archive)
            current = _inventory(root, archive)
            _require_idle(current)
            if before != _fingerprint(current):
                raise ValueError("Home changed during backup")
    except (Exception, SystemExit) as exc:
        update_receipt.record_stage("snapshot", "failed")
        raise _failure(archive.parent if archive else None, "pre_update_backup", exc) from None
    update_receipt.record_stage("snapshot", "success")
    update_receipt.record_step("pre_update_backup", True, archive.parent.name)
    print(f"Verified private backup ID: {archive.parent.name}")
    return {"home": str(active), "root": str(root), "id": archive.parent.name, "sha256": digest,
            "inventory": before}


def _verified_inventory(saved: dict[str, str], phase: str) -> tuple[Path, dict[str, Path]]:
    directory = None
    try:
        root = get_default_hermes_root().resolve(strict=True)
        if str(root) != saved["root"] or str(get_hermes_home().resolve(strict=True)) != saved["home"]:
            raise ValueError("Update home changed")
        base = Path.home().resolve(strict=True) / ".hermes-update-backups"
        candidate = base / saved["id"]
        if candidate.parent != base or is_reparse_point(base) or is_reparse_point(candidate):
            raise ValueError("Backup destination changed")
        directory = candidate
        archive = directory / "home.zip"
        if is_reparse_point(archive) or _digest(archive) != saved["sha256"]:
            raise ValueError("Archive changed")
        return archive, _inventory(root, archive)
    except (Exception, SystemExit) as exc:
        raise _failure(directory, phase, exc) from None


def verify_cutover(saved: dict[str, str]) -> None:
    """Fetch, prompts or a slow ownership check may have outlived our recovery point."""
    archive, files = _verified_inventory(saved, "pre_update_backup")
    try:
        _require_idle(files)
        if saved["inventory"] != _fingerprint(files):
            raise ValueError("Home changed before cutover")
    except (Exception, SystemExit) as exc:
        raise _failure(archive.parent, "pre_update_backup", exc) from None


def verify_after(saved: dict[str, str], sha: str, gateways: list[str]) -> None:
    """Verify the original recovery point after migration and native restart."""
    archive, files = _verified_inventory(saved, "post_update_integrity")
    try:
        _compare(archive, files, exact=False)
        homes = dict(update_receipt._profile_homes())
        for profile in gateways:
            home = homes[profile]
            status = read_runtime_status(home / "gateway_state.json") or {}
            pid = live_gateway_pid_for_home(home)
            if not sha or not pid or pid != status.get("pid") or sha != status.get("code_sha"):
                raise ValueError(f"Unverified gateway for {profile}")
    except (Exception, SystemExit) as exc:
        raise _failure(archive.parent, "post_update_integrity", exc) from None
    update_receipt.record_step("post_update_integrity", True, saved["id"])
