"""Keep the Windows gateway running unless it was stopped (HERMES-FORK-038).

Nothing on Windows restarts a gateway that died: the logon task's ``RestartOnFailure`` does not fire on
a non-zero exit code. So a second, small Scheduled Task asks Task Scheduler to run the gateway's own task
every :data:`INTERVAL`. ``IgnoreNew`` drops the request while the gateway runs, whatever ended it the last
time does not matter, and a gateway started without the task is found by ``gateway run`` itself.

The request is skipped while :func:`stopped_flag` exists (``hermes gateway stop`` writes it, every gateway
start removes it) and while an update holds the install. The task needs no administrator approval.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

#: A crash is repaired within this time; a gateway that dies at once is retried this often.
INTERVAL = "PT5M"
#: An update marker older than this was left by a killed updater and no longer counts.
UPDATE_MAX_MINUTES = 60


def stopped_flag(home: Path) -> Path:
    return home / "gateway-service" / "stopped"


def mark_stopped(home: Path) -> None:
    flag = stopped_flag(home)
    if not flag.parent.is_dir():  # no launchers, so no keep-alive task either
        return
    try:
        flag.touch()
    except OSError as exc:  # the stop itself must still happen
        print(f"⚠ Could not write {flag}; the gateway may start again within minutes: {exc}")


def clear_stopped(home: Path) -> None:
    try:
        stopped_flag(home).unlink(missing_ok=True)
    except OSError:  # a gateway start must not fail over this
        logger.warning("Could not remove %s: a gateway that dies now stays off", stopped_flag(home), exc_info=True)


def print_stopped(home: Path) -> None:
    if stopped_flag(home).exists():
        print("ℹ Stopped with `hermes gateway stop`; it stays off until you start it or sign in to Windows again")


def keepalive_name(task_name: str) -> str:
    """Not ``Hermes_Gateway*``: install discovery reads every task of that name as a gateway launcher."""
    return task_name.replace("Hermes_Gateway", "Hermes_KeepAlive", 1)


def _script(task_name: str, home: Path) -> str:
    from hermes_cli.gateway_windows import _quote_vbs_string as q
    from hermes_cli.update_lock import MARKER_NAME
    from hermes_constants import get_default_hermes_root

    lines = [
        "' Hermes Agent Gateway - starts the gateway again unless it was stopped",
        "Option Explicit",
        "Dim fso, age",
        'Set fso = CreateObject("Scripting.FileSystemObject")',
        # A Hermes without this module writes no ``stopped``: the task it left behind must not undo a stop.
        f"If fso.FileExists({q(str(stopped_flag(home)))}) Or Not fso.FileExists({q(__file__)}) Then WScript.Quit 0",
        f"age = {UPDATE_MAX_MINUTES}",
        "On Error Resume Next",  # no marker: ``age`` keeps its value
        f'age = DateDiff("n", fso.GetFile({q(str(get_default_hermes_root(home=str(home)) / MARKER_NAME))}).DateLastModified, Now)',
        "On Error GoTo 0",
        f"If age < {UPDATE_MAX_MINUTES} Then WScript.Quit 0",
        f'CreateObject("WScript.Shell").Run {q(f"schtasks.exe /Run /TN {task_name}")}, 0, False',
    ]
    return "\r\n".join(lines) + "\r\n"


def _task_xml(launcher: Path, user: str | None) -> str:
    """The gateway task's definition with a repeating trigger instead of the logon trigger."""
    from hermes_cli.gateway_windows import _build_scheduled_task_xml

    trigger = ("<TimeTrigger><StartBoundary>2026-01-01T00:00:00</StartBoundary>"
               f"<Repetition><Interval>{INTERVAL}</Interval></Repetition></TimeTrigger>")
    return re.sub("<LogonTrigger>.*</LogonTrigger>", trigger, _build_scheduled_task_xml("", launcher, user), flags=re.DOTALL)


def install_keepalive() -> None:
    """Write this home's keep-alive launcher and register its task beside the gateway's own task. A task
    that exists is left alone, so disabling it in Task Scheduler turns this off for good."""
    from hermes_cli import gateway_windows as w

    if not w.is_task_registered():
        return
    task_name, home = w.get_task_name(), w._hermes_home()
    name = keepalive_name(task_name)
    launcher = w.get_task_script_path().with_name(f"{name}.vbs")
    w._write_launcher_scripts([(launcher, _script(task_name, home), "utf-16")])
    if w._exec_schtasks(["/Query", "/TN", name])[0] == 0:
        return
    xml = launcher.with_suffix(".task.xml")
    try:
        xml.write_text(_task_xml(launcher, w._resolve_task_user()), encoding="utf-16", newline="")
        code, out, err = w._exec_schtasks(["/Create", "/F", "/TN", name, "/XML", str(xml)])
    finally:
        xml.unlink(missing_ok=True)
    if code:
        print(f"⚠ Could not register {name}; a gateway that crashes stays off: {(err or out).strip()}")
    else:
        print(f"✓ Created Scheduled Task {name!r} (starts the gateway again if it dies)")


def remove_keepalive() -> None:
    from hermes_cli import gateway_windows as w

    name = keepalive_name(w.get_task_name())
    if w._exec_schtasks(["/Query", "/TN", name])[0]:
        return
    code, _out, err = w._exec_schtasks(["/Delete", "/F", "/TN", name])
    if code:
        print(f"⚠ Scheduled Task {name!r} remains: {err.strip()}")
        return
    print(f"✓ Removed Scheduled Task {name!r}")
    w.get_task_script_path().with_name(f"{name}.vbs").unlink(missing_ok=True)
