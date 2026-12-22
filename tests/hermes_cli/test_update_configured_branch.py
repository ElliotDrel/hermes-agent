"""``updates.branch`` decides which branch a plain ``hermes update`` follows (HERMES-FORK-037).

The tests run ``main.cmd_update`` against a real temporary git origin that has ``main`` and
``live`` (live carries a fork patch), with a real config.yaml in a temp HERMES_HOME.
"""
import argparse
import subprocess
from types import SimpleNamespace

import pytest

from hermes_cli import main, update_cmd
from hermes_cli.subcommands.update import build_update_parser


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL).stdout.strip()


def commit(root, name):
    (root / "content.txt").write_text(name)
    git(root, "add", "content.txt")
    git(root, "commit", "-m", name)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def install(tmp_path, monkeypatch):
    """An install checked out on ``live``, one commit behind origin/live; origin/main has moved too."""
    home, origin, checkout = (tmp_path / name for name in ("home", "origin", "checkout"))
    home.mkdir()
    origin.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_INSTALL_ROOT", str(checkout))
    monkeypatch.delenv("HERMES_MANAGED", raising=False)
    git(origin, "init", "-b", "main")
    for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid"),
                       ("commit.gpgsign", "false")):
        git(origin, "config", key, value)
    base = commit(origin, "base")
    git(origin, "checkout", "-b", "live")
    installed = commit(origin, "fork patch")
    git(tmp_path, "clone", str(origin), str(checkout))
    git(checkout, "checkout", "live")
    git(origin, "checkout", "live")
    live_tip = commit(origin, "fork patch 2")
    git(origin, "checkout", "main")
    main_tip = commit(origin, "upstream moved")

    monkeypatch.setattr(main, "PROJECT_ROOT", checkout)
    # The test interpreter belongs to another checkout, which this fixture must never update.
    monkeypatch.setattr("hermes_cli.update_owning_install.retarget_to_owning_install", lambda root: None)
    monkeypatch.setattr("hermes_cli.config.get_project_root", lambda: checkout)
    parser = argparse.ArgumentParser()
    build_update_parser(parser.add_subparsers(), cmd_update=main.cmd_update)
    opts = update_cmd._UpdateOptions(pre_update_version=None, gw_input_fn=None,
        assume_yes=True, keep_stash=False, switch_branch=False, discard_local_changes=False)
    monkeypatch.setattr(update_cmd, "_resolve_update_options", lambda *_: opts)
    monkeypatch.setattr(update_cmd, "_begin_update_receipt_and_plan", lambda *_: None)
    monkeypatch.setattr(update_cmd, "_prepare_git_command", lambda **_: (False, ["git"], False))
    monkeypatch.setattr(update_cmd, "_complete_source_update", lambda request: None)
    monkeypatch.setattr(main, "_run_pre_update_backup", lambda *_: None)
    touched = []
    monkeypatch.setattr(main, "_pause_windows_gateways_for_update", lambda: touched.append("pause"))
    monkeypatch.setattr(main, "_resume_windows_gateways_after_update", lambda *a, **k: touched.append("resume"))

    def run(*argv):
        main.cmd_update(parser.parse_args(["update", *argv]))

    return SimpleNamespace(home=home, root=checkout, run=run, touched=touched, parser=parser,
                           installed=installed, live_tip=live_tip, main_tip=main_tip, base=base)


def configure(install, text):
    (install.home / "config.yaml").write_text(text, encoding="utf-8")


def test_plain_update_follows_the_configured_branch(install, capsys):
    configure(install, "updates:\n  branch: live\n")
    install.run("--yes")
    assert git(install.root, "branch", "--show-current") == "live"
    assert git(install.root, "rev-parse", "HEAD") == install.live_tip
    assert "Following branch: live (updates.branch)" in capsys.readouterr().out


def test_check_follows_the_configured_branch(install, capsys):
    configure(install, "updates:\n  branch: live\n")
    install.run("--check")
    out = capsys.readouterr().out
    assert "Following branch: live" in out
    assert "origin/live" in out and "origin/main" not in out
    assert git(install.root, "rev-parse", "HEAD") == install.installed


@pytest.mark.parametrize("source", ["environment", "managed"])
def test_the_setting_is_read_like_any_other(install, monkeypatch, tmp_path, source):
    """``${VAR}`` expansion and the managed overlay apply."""
    if source == "environment":
        monkeypatch.setenv("FIXTURE_UPDATE_BRANCH", "live")
        configure(install, "updates:\n  branch: ${FIXTURE_UPDATE_BRANCH}\n")
    else:
        managed = tmp_path / "managed"
        managed.mkdir()
        (managed / "config.yaml").write_text("updates:\n  branch: live\n", encoding="utf-8")
        monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    args = install.parser.parse_args(["update"])
    main._follow_configured_update_branch(args)
    assert args.branch == "live"


def test_without_the_setting_the_update_still_goes_to_main(install, capsys):
    install.run("--yes")
    assert git(install.root, "branch", "--show-current") == "main"
    assert git(install.root, "rev-parse", "HEAD") == install.main_tip
    assert "Following branch" not in capsys.readouterr().out


def test_explicit_branch_beats_the_setting(install):
    configure(install, "updates:\n  branch: live\n")
    install.run("--yes", "--branch", "main")
    assert git(install.root, "rev-parse", "HEAD") == install.main_tip


def test_explicit_channel_beats_the_setting_and_never_reads_it(install):
    configure(install, "updates:\n  branch: [broken\n")
    args = install.parser.parse_args(["update", "--channel", "stable"])
    main._follow_configured_update_branch(args)
    assert args.branch is None


@pytest.mark.parametrize("config", ["updates:\n  branch: [a, b]\n", "updates:\n  branch: 7\n",
                                    "updates:\n  branch: ''\n", "updates: live\n", "updates:\n  branch: [broken\n"])
def test_unusable_setting_stops_before_the_checkout_or_gateway_is_touched(install, config, capsys):
    configure(install, config)
    with pytest.raises(SystemExit) as stopped:
        install.run("--yes")
    assert stopped.value.code not in (0, None)
    assert "updates.branch" in str(stopped.value.code) or "updates.branch" in capsys.readouterr().out
    assert git(install.root, "branch", "--show-current") == "live"
    assert git(install.root, "rev-parse", "HEAD") == install.installed
    assert install.touched == []


@pytest.mark.parametrize("content", [b"updates:\n  branch: live\nbroken: [\n", b"- updates:\n    branch: live\n",
                                     b"updates:\n  branch: live\n# \xff\n"])
def test_unusable_managed_config_stops_the_update(install, monkeypatch, tmp_path, content):
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "config.yaml").write_bytes(content)
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    with pytest.raises(SystemExit) as stopped:
        install.run("--yes")
    assert "updates.branch" in str(stopped.value.code)
    assert git(install.root, "rev-parse", "HEAD") == install.installed
    assert install.touched == []


def test_install_id_ignores_a_bad_config(install):
    configure(install, "updates:\n  branch: [broken\n")
    with pytest.raises(SystemExit) as done:
        install.run("--install-id")
    assert done.value.code in (0, None)


@pytest.mark.parametrize("argv", [["--set-channel", "main"], ["--plan"], ["--list-venv-holders"],
                                  ["--activate-stage", "abc"]])
def test_calls_that_update_nothing_never_read_the_setting(install, argv):
    configure(install, "updates:\n  branch: [broken\n")
    args = install.parser.parse_args(["update", *argv])
    main._follow_configured_update_branch(args)
    assert args.branch is None


def test_missing_branch_stops_the_update_like_a_typed_one(install, capsys):
    outcomes = []
    for flags in (["--branch", "typo"], []):
        if not flags:
            configure(install, "updates:\n  branch: typo\n")
        with pytest.raises(SystemExit) as stopped:
            install.run("--yes", *flags)
        outcomes.append((stopped.value.code, list(install.touched)))
        install.touched.clear()
        assert git(install.root, "rev-parse", "HEAD") == install.installed
        assert git(install.root, "branch", "--show-current") == "live"
    assert outcomes[0] == outcomes[1]
    assert outcomes[1][0] not in (0, None)


def test_a_named_profile_follows_the_install_roots_setting(install, monkeypatch):
    configure(install, "updates:\n  branch: live\n")
    profile = install.home / "profiles" / "work"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text("updates:\n  branch: elsewhere\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(profile))
    args = install.parser.parse_args(["update"])
    main._follow_configured_update_branch(args)
    assert args.branch == "live"
