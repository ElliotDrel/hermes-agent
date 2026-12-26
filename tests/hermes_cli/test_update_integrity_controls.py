"""Coverage boundaries for mandatory update backups."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile

import pytest

from hermes_cli import mcp_security
from hermes_cli.config_defaults import DEFAULT_CONFIG
from hermes_cli.config_migrations import SUPPORT_FLOOR_VERSION
from hermes_cli.update_protection import archive, records


@pytest.mark.parametrize("version", [SUPPORT_FLOOR_VERSION - 1, DEFAULT_CONFIG["_config_version"]])
def test_mcp_safety_change_preserves_other_settings(tmp_path, monkeypatch, version):
    monkeypatch.setattr(mcp_security, "validate_mcp_server_entry", lambda *_: ["flagged"])
    config = {"_config_version": version, "mcp_servers": {"example": {"enabled": True}}, "other": 1}
    path = tmp_path / "config.yaml"
    with ZipFile(tmp_path / "saved.zip", "w") as saved:
        saved.writestr(path.name, json.dumps(config))
        config["mcp_servers"]["example"]["enabled"] = False
        path.write_text(json.dumps(config), encoding="utf-8")
        assert archive._config_migration(saved, path.name, path)
        del config["other"]
        path.write_text(json.dumps(config), encoding="utf-8")
        assert not archive._config_migration(saved, path.name, path)


def test_keyless_table_cannot_hide_implicit_row_identity():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("ATTACH DATABASE ':memory:' AS saved")
        for schema in ("main", "saved"):
            db.execute(f"CREATE TABLE {schema}.entries (RowId, _rowid_, oid)")
        with pytest.raises(ValueError, match="entries"):
            records._check_table(db, "entries", exact=True, state=False)


def test_unarchivable_memory_blocks_update(tmp_path, monkeypatch):
    account = tmp_path / "account"
    root = account / "home"
    root.mkdir(parents=True)
    outside = tmp_path / "external"
    outside.touch()
    monkeypatch.setattr(Path, "home", lambda: account)
    monkeypatch.setattr(archive.update_receipt, "_profile_homes", lambda: [("default", root)])
    monkeypatch.setattr(archive.backup, "_collect_memory_provider_external_paths", lambda **kw: [outside])
    with pytest.raises(ValueError, match="outside the OS account home"):
        archive._inventory(root, account / "backup.zip")
