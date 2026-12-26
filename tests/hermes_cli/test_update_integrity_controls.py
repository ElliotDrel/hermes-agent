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


@pytest.mark.parametrize("change", ["disable", "rejoin", "unrecorded", "other_loss"])
def test_plugin_selection_requires_matching_update_record(tmp_path, change):
    from pm.plugin_eviction import _disable, _rejoin, settle_record

    plugin = tmp_path / "plugins" / "example"
    plugin.mkdir(parents=True)
    plugins = {"enabled": ["keep", "example"], "disabled": ["unrelated"]}
    config = {"_config_version": DEFAULT_CONFIG["_config_version"], "plugins": plugins}
    path = tmp_path / "config.yaml"
    if change == "rejoin":
        _disable(plugins, "example", plugin, "unsupported")
    with ZipFile(tmp_path / "saved.zip", "w") as saved:
        saved.writestr(path.name, json.dumps(config))
        if change == "rejoin":
            _rejoin(plugins, "example", plugin)
            settle_record(plugins)
        else:
            _disable(plugins, "example", plugin, "x" * 299 + " more")
            if change == "unrecorded":
                del plugins["disabled_by_update"]
            if change == "other_loss":
                plugins["enabled"].remove("keep")
        path.write_text(json.dumps(config), encoding="utf-8")
        assert archive._config_migration(saved, path.name, path) is (change in {"disable", "rejoin"})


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
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setattr(archive.update_receipt, "_profile_homes", lambda: [("default", root)])
    monkeypatch.setattr(archive.backup, "_collect_memory_provider_external_paths", lambda **kw: [outside])
    with pytest.raises(ValueError, match="outside the OS account home"):
        archive._inventory(root, account / "backup.zip")
