"""A single private, verified recovery point per source update or staged activation."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sys
import time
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


def _base(root: Path, *, create: bool) -> Path:
    # A fresh directory protects the ZIP, its unpacked databases and the local diagnostic.
    # Windows mkdir(0700) creates a protected DACL starting with Python 3.13.
    if os.name == "nt" and sys.version_info < (3, 13):
        raise OSError("Windows update backups require Python 3.13 or newer")
    base = Path.home().resolve(strict=True) / ".hermes-update-backups"
    if base.is_relative_to(root) or any(os.path.lexists(p / ".git") for p in (base, *base.parents)):
        raise OSError("Backup storage must be outside the home and source control")
    if create:
        base.mkdir(mode=0o700, exist_ok=True)
    if is_reparse_point(base) or (os.name != "nt" and (base.stat().st_uid != os.getuid()
                                                       or base.stat().st_mode & 0o077)):
        raise OSError("Unsafe backup directory")
    return base


def _destination(root: Path) -> Path:
    base = _base(root, create=True)
    directory = base / uuid4().hex
    directory.mkdir(mode=0o700)
    return directory / "home.zip"


def _inventory(root: Path, archive: Path, skipped: set[str] | None = None) -> dict[str, Path]:
    files = {rel.as_posix(): path for path, rel in backup._iter_backup_files(root, archive, skipped_dirs=skipped, strict=True)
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
            if not resolved.is_relative_to(user):
                raise ValueError("Cannot archive memory provider data outside the OS account home")
            omitted = set()
            paths = ([p for p, _ in backup._iter_backup_files(base, archive, omitted, strict=True)]
                     if base.is_dir() else [base])
            if skipped is not None:
                skipped.update(str(base / rel) for rel in omitted)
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
    # The updater writes its own progress during capture. Gateway state, cron and
    # shutdown markers remain covered until writers have been explicitly released.
    from hermes_cli.update_pause_record import record_path
    if len(parts) == 2 and parts[0] == "logs" and re.fullmatch(
            r"(agent|errors|gateway|gui|hermes|update)\.log(?:\.[1-9][0-9]*)?", parts[1]):
        return True
    return parts[:2] == ("logs", "update_receipts") or parts in {
        ("plugin-update-checks", "last-run"),
        (".update_output.txt",), (".update_exit_code",), (".update_prompt.json",), (".update_response",),
        (".update_pending.json",), (".update_pending.claimed.json",), (".hermes-update-in-progress",),
        ("fleet_restart_pending",),
    } or (len(parts) == 1 and name == record_path().name)


def _fingerprint(files: dict[str, Path]) -> dict:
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
    return result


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


def _bundled(root: Path, *, promoted: bool) -> dict[str, tuple[str, str]]:
    """Only pristine packages owned by the manifest, and after sync also by the new source."""
    from tools import skills_sync as sync

    bundled = sync._get_bundled_dir()
    result = {}
    for profile, home in update_receipt._profile_homes():
        if not (home / "skills" / ".bundled_manifest").is_file():
            continue
        token = set_hermes_home_override(home)
        try:
            manifest = sync._read_manifest()
            if not promoted:
                for md in sync._iter_active_skill_mds():
                    name = sync.read_skill_name(md, md.parent.name)
                    origin = manifest.get(name)
                    if origin and sync._matches_origin_hash(md.parent, origin):
                        result[f"{profile}/{name}"] = (md.parent.relative_to(root).as_posix() + "/", origin)
                continue
            for name, src in sync._discover_bundled_skills(bundled):
                dest = sync._compute_relative_dest(src, bundled)
                origin = manifest.get(name)
                if origin and dest.is_dir() and sync._matches_origin_hash(dest, origin):
                    if origin == sync.dir_hash(src):
                        result[f"{profile}/{name}"] = (dest.relative_to(root).as_posix() + "/", origin)
        finally:
            reset_hermes_home_override(token)
    return result


def _preview_plugin_changes(before: dict, after: dict, home: Path) -> None:
    """Replay only PM-recorded selection edits on the archived document, before migrations."""
    from pm.plugins_state import RECORD

    old = before.get("plugins") or {}
    new = after.get("plugins") or {}
    prior = old.get(RECORD) or {}
    current = new.get(RECORD) or {}
    if prior == current:
        return

    from pm.plugin_eviction import _disable, _rejoin, settle_record
    from pm.workspace import selected_plugin_dir

    # Use PM's spelling rules and append order. Unrelated selections must survive.
    for name in new.get("disabled") or ():
        if name in current and current[name] != prior.get(name):
            entry = current[name]
            directory = selected_plugin_dir(home / "plugins", name)
            if directory is None:
                raise ValueError("Missing disabled plugin")
            _disable(old, name, directory, entry["reason"], entry.get("tried"))
            # PM truncates after joining words. A second pass can strip a final space.
            old[RECORD][name]["reason"] = entry["reason"]
    removed = prior.keys() - current.keys()
    for name in dict.fromkeys([*(new.get("enabled") or ()), *removed]):
        if name in removed:
            directory = selected_plugin_dir(home / "plugins", name)
            if directory is None:
                raise ValueError("Missing re-enabled plugin")
            _rejoin(old, name, directory)
    settle_record(old)
    if old.get(RECORD, {}) != current:
        raise ValueError("Inconsistent plugin update record")
    before["plugins"] = old


def _config_migration(zf: ZipFile, name: str, path: Path) -> bool:
    import hermes_yaml as yaml
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    parts = Path(name).parts
    if parts != ("config.yaml",) and not (len(parts) == 3 and parts[0] == "profiles" and parts[2] == "config.yaml"):
        return False
    before = yaml.safe_load(zf.read(name).decode("utf-8-sig"))
    after = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    version = after.pop("_config_version", None)
    prior = before.get("_config_version", 0)
    from hermes_cli.config_migrations import SUPPORT_FLOOR_VERSION, preview_migration

    below_floor = "_config_version" in before and prior < SUPPORT_FLOOR_VERSION
    if version != (prior if below_floor else DEFAULT_CONFIG["_config_version"]) or prior > version:
        return False

    token = set_hermes_home_override(path.parent)
    try:
        _preview_plugin_changes(before, after, path.parent)
        expected = preview_migration(before)
    finally:
        reset_hermes_home_override(token)
    expected.pop("_config_version", None)
    if below_floor:
        return yaml.safe_dump(expected) == yaml.safe_dump(after)
    if prior == version and expected.keys() != after.keys():
        return False

    def preserved(old, new):
        if isinstance(old, dict) and isinstance(new, dict):
            return all(key in new and preserved(value, new[key]) for key, value in old.items())
        return yaml.safe_dump(old) == yaml.safe_dump(new)

    return preserved(expected, after)


def _owned_launchers(root: Path, checkout: Path) -> set[str]:
    """Only shared commands that demonstrably launch this installation."""
    from hermes_cli import _launchers

    owned = set()
    for name in _launchers.ENTRY_POINTS:
        if os.name == "nt":
            for suffix in (".exe", ".cmd"):
                path = root / "bin" / (name + suffix)
                if path.is_file() and _launchers._launcher_checkout(path) == checkout:
                    owned.add(f"bin/{path.name}")
        elif _launchers._owns_launcher(root / "bin" / name, checkout):
            owned.add(f"bin/{name}")
    return owned


def _compare(archive: Path, files: dict[str, Path], *, exact: bool, updated: tuple[str, ...] = (),
             launchers: frozenset[str] | None = None) -> None:
    with ZipFile(archive) as zf:
        names = set(zf.namelist())
        if not names or len(names) != len(zf.infolist()) or (exact and names != files.keys()):
            raise ValueError("Archive inventory mismatch")
        for name in files.keys() - names:
            if name.endswith(_DATABASES) and not backup.verify_sqlite_integrity(files[name], max_bytes=0)["valid"]:
                raise ValueError(f"New database failed integrity check: {name}")
        for name in names:
            if not exact and (_volatile(name) or (name.startswith(updated) and not name.endswith(_DATABASES))):
                continue
            # Publishing can delete a retired launcher or reuse its name for the next one.
            if launchers is not None and (name in launchers or (
                    os.name == "nt" and
                    re.fullmatch(r"bin/hermes(?:-acp)?\.exe(?:\.[1-9][0-9]*)?\.deleteme", name))):
                continue
            path = files[name]
            parts = Path(name).parts
            if not exact and (parts == ("skills", ".bundled_manifest") or
                              (len(parts) == 4 and parts[0] == "profiles" and parts[2:] == ("skills", ".bundled_manifest"))):
                # Generated by sync. Every skill file still requires its own comparison or proven replacement.
                continue
            try:
                if path.suffix in _DATABASES:
                    compare_database(zf, name, path, archive.parent, exact=exact)
                else:
                    with zf.open(name) as stream:
                        saved = hashlib.file_digest(stream, "sha256").hexdigest()
                    if not _volatile(name) and saved != _digest(path):
                        if exact or not _config_migration(zf, name, path):
                            raise ValueError("File content changed")
            except Exception as exc:
                raise ValueError(f"{name}: {exc}") from exc


def _failure(directory: Path | None, phase: str, error: BaseException) -> OSError:
    message = f"{phase} failed. Pause rollout and review the private backup directory."
    if phase == "post_update_integrity":
        message = f"{phase} failed. {RECOVERY_HELP}"
    if directory:
        try:
            with (directory / "verification.txt").open("a", encoding="utf-8") as report:
                print(f"{phase}: {type(error).__name__}: {error}", file=report)
            message += f" Backup ID: {directory.name}"
        except OSError:
            message += " Could not save the private diagnostic."
    update_receipt.record_step(phase, False, message)
    return OSError(message)


def capture(*, checkout: Path | None = None) -> dict[str, str]:
    """Return only JSON-safe identity data for the fresh interpreter."""
    archive = None
    try:
        active = get_hermes_home().resolve(strict=True)
        root = get_default_hermes_root().resolve(strict=True)
        if active not in {home.resolve() for _, home in update_receipt._profile_homes()}:
            raise ValueError("Active profile is not in the update inventory")
        archive = _destination(root)
        with backup._backup_operation_lock(root):
            skipped = set()
            files = _inventory(root, archive, skipped)
            (archive.parent / "verification.txt").write_text(
                "Excluded directories (review before rollout)\n" + "\n".join(sorted(skipped)) + "\n", encoding="utf-8")
            if active / "state.db" not in files.values():
                raise ValueError("Missing active state.db")
            _require_idle(files)
            before = _fingerprint(files)
            bundled = _bundled(root, promoted=False)
            checkout = (checkout or Path(__file__).parents[2]).resolve()
            launchers = _owned_launchers(root, checkout)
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
            "bundled": json.dumps(bundled), "checkout": str(checkout), "launchers": json.dumps(sorted(launchers))}


def _private_directory(backup_id: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", backup_id):
        raise ValueError("Invalid backup ID")
    directory = _base(get_default_hermes_root().resolve(strict=True), create=False) / backup_id
    if is_reparse_point(directory) or not directory.is_dir() or (
            os.name != "nt" and (directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077)):
        raise ValueError("Unsafe backup directory")
    for name in ("home.zip", "verification.txt"):
        path = directory / name
        if is_reparse_point(path) or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Unsafe backup file")
    return directory


def _checked_archive(saved: dict) -> Path:
    if (str(get_default_hermes_root().resolve(strict=True)) != saved["root"]
            or str(get_hermes_home().resolve(strict=True)) != saved["home"]):
        raise ValueError("Update home changed")
    archive = _private_directory(saved["id"]) / "home.zip"
    if _digest(archive) != saved["sha256"]:
        raise ValueError("Archive changed")
    return archive


def _recovery_path(backup_id: str, target: str | None) -> Path:
    # A second checkout move must not overwrite evidence still named by the first pause.
    if not target or not re.fullmatch("[0-9a-f]{40}", target):
        raise OSError("Missing update target identity")
    path = _private_directory(backup_id) / f"recovery-{target}.json"
    if os.path.lexists(path) and (is_reparse_point(path) or not path.is_file() or path.stat().st_nlink != 1):
        raise OSError("Unsafe recovery record")
    return path


def save_recovery(saved: dict, checkout: Path, target: str, *, mode: str = "stage") -> str:
    """Bind the private comparison inputs to the existing pause or activation record."""
    from utils import atomic_json_write

    path = _recovery_path(saved["id"], target)
    current = update_receipt._current.get()
    plan = (current.data.get("plan") or {}) if current else {}
    atomic_json_write(path, {"backup": saved, "checkout": str(checkout.resolve()), "target": target,
                             "mode": mode, "runtimes": plan.get("runtimes", [])}, mode=0o600, fsync_dir=True)
    return _digest(path)


RECOVERY_HELP = (
    "Data verification incomplete. Keep gateways stopped. Privately compare verification.txt and home.zip "
    "in the account's .hermes-update-backups/<backup ID> with the affected home. Preserve all evidence, "
    "resolve discrepancies and retry the same command from the original checkout and profile at the saved revision."
)


def load_recovery(record: dict, checkout: Path, head: str | None, *, idle: bool = True, untouched: bool = False) -> dict:
    directory = None
    try:
        path = _recovery_path(record["unverified_backup"], head)
        directory = path.parent
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != record["recovery_digest"]:
            raise ValueError("Recovery record changed")
        data = json.loads(content)
        if (head != data["target"]
                or data["checkout"] != str(checkout.resolve()) or data["backup"]["id"] != record["unverified_backup"]):
            raise ValueError("Different checkout or revision")
        archive = _checked_archive(data["backup"])
        if idle:
            files = _inventory(Path(data["backup"]["root"]), archive)
            _require_idle(files)
            if untouched:
                _compare(archive, files, exact=False)
        return data
    except (Exception, SystemExit) as exc:
        raise _failure(directory, "post_update_integrity", exc) from None


def _wait_gateway(home: Path, sha: str, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while True:
        status = read_runtime_status(home / "gateway_state.json") or {}
        pid = live_gateway_pid_for_home(home)
        if sha and pid and pid == status.get("pid") and sha == status.get("code_sha"):
            return
        if time.monotonic() >= deadline:
            raise ValueError(f"Unverified gateway for {home}")
        time.sleep(0.2)


def verify_gateways(sha: str, runtimes: list[dict]) -> None:
    homes = dict(update_receipt._profile_homes())
    for row in runtimes:
        if row["kind"] == "gateway" and row.get("pid"):
            _wait_gateway(homes[row["profile"]], sha)


def verify_data(saved: dict[str, str]) -> None:
    """Verify migration results while the entire fleet is still paused."""
    directory = None
    try:
        root = get_default_hermes_root().resolve(strict=True)
        archive = _checked_archive(saved)
        directory = archive.parent
        files = _inventory(root, archive)
        _require_idle(files)
        for _, home in update_receipt._profile_homes():
            db = home / "state.db"
            if db in files.values():
                from hermes_cli.update_protection.records import migrate_state
                token = set_hermes_home_override(home)
                try:
                    migrate_state(db)
                finally:
                    reset_hermes_home_override(token)
        files = _inventory(root, archive)
        before = json.loads(saved["bundled"])
        current = _bundled(root, promoted=True)
        # Recategorization keeps the frontmatter name, even when both path and content change.
        updated = tuple(before[key][0] for key in before.keys() & current.keys()
                        if tuple(before[key]) != current[key]
                        and (before[key][0] == current[key][0] or not (root / before[key][0]).exists()))
        owned = _owned_launchers(root, Path(saved["checkout"])) if "launchers" in saved else set()
        # Windows can retire a distlib executable in favor of the generated cmd fallback.
        launchers = frozenset(name for name in json.loads(saved.get("launchers", "[]"))
                              if name in owned or (name not in files and name.endswith(".exe")
                                                   and name[:-4] + ".cmd" in owned))
        _compare(archive, files, exact=False, updated=updated, launchers=launchers)
        _require_idle(files)
    except (Exception, SystemExit) as exc:
        raise _failure(directory, "post_update_integrity", exc) from None
    update_receipt.record_step("post_update_integrity", True, saved["id"])
