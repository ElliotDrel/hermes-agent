"""The Windows gateway launcher starts the gateway again after a crash the gateway recorded itself.

``<home>\\gateway-service\\<task>.vbs`` (run by the Scheduled Task and chained by the Startup entry)
waits for the gateway. A liveness watchdog that finds the gateway wedged exits 75 for "the supervisor"
to restart it, and on Windows nothing did: the task's ``RestartOnFailure`` does not fire on a non-zero
exit code. So the launcher is that supervisor, for that one case.

Exit 75 alone proves nothing: an update's pause, a refused second gateway and a downgrade stop exit
75 too, and their owner starts the replacement. The launcher relaunches only when all of these hold,
and stays off when any cannot be read:

* the gateway exited 75 and its lifecycle ledger, written during this run, names a liveness watchdog;
* after the pause, no stop request and no update marker exists (a watchdog can fire while either is
  waiting), and the launcher file is still there (``hermes gateway uninstall`` removes it);
* fewer than :data:`MAX_RELAUNCHES` relaunches since a run that lasted :data:`HEALTHY_RUN_S`.

Each relaunch, and giving up, is one line in ``logs\\gateway-exit-diag.log``.
"""

from __future__ import annotations

import re

from gateway.restart import GATEWAY_SERVICE_RESTART_EXIT_CODE
from hermes_cli.update_lock import MARKER_NAME
from hermes_constants import get_default_hermes_root

#: Relaunches in a row before the launcher gives up; a run of :data:`HEALTHY_RUN_S` starts the count again.
MAX_RELAUNCHES = 3
HEALTHY_RUN_S = 3600
#: Pause between a crash and the last checks before its relaunch.
RELAUNCH_DELAY_MS = 5_000
#: ``gateway.lifecycle_ledger.mark_exited`` reasons that mean "wedged, restart me".
WATCHDOG_REASONS = ("loop_liveness_watchdog", "startup_liveness_watchdog")

_LITERAL = r'"(?:[^"\r\n]|"")*"'
_RUN_LINE = re.compile(rf"  code = sh\.Run\(({_LITERAL}), 0, True\)")


def run_lines(command: str, hermes_home: str) -> list[str]:
    """The launcher's run block for the gateway of *hermes_home*; *command* is a quoted VBScript literal."""
    # The update marker of the install this home belongs to (``update_lock.update_marker_path``).
    marker = str(get_default_hermes_root(home=hermes_home) / MARKER_NAME).replace('"', '""')
    recorded = " And ".join(f'InStr(record, """exit_reason"":""{reason}""") = 0' for reason in WATCHDOG_REASONS)
    return [
        "Dim fso, home, ledger, began, before, stamp, record, crashes, tag, at",
        'Set fso = CreateObject("Scripting.FileSystemObject")',
        'home = env.Item("HERMES_HOME")',
        'ledger = home & "\\state\\gateway.lifecycle.json"',
        "crashes = 0",
        "Do",
        "  began = Now",
        "  before = 0",
        "  On Error Resume Next",
        "  before = fso.GetFile(ledger).DateLastModified",
        "  On Error GoTo 0",
        # Window style 0 = hidden; bWaitOnReturn True: wscript lives as long as the gateway (#146976).
        f"  code = sh.Run({command}, 0, True)",
        f"  If code <> {GATEWAY_SERVICE_RESTART_EXIT_CODE} Then Exit Do",
        "  stamp = 0",
        '  record = ""',
        # This run's record is one the run changed, whatever the clock says. A failed read leaves
        # ``record`` empty, which is "not a recorded crash". Never inside an If: with
        # Resume Next an error in a condition runs the Then branch.
        "  On Error Resume Next",
        "  stamp = fso.GetFile(ledger).DateLastModified",
        '  record = Replace(fso.OpenTextFile(ledger, 1).ReadAll, " ", "")',
        "  On Error GoTo 0",
        f"  If stamp = before Or ({recorded}) Then Exit Do",
        # Before the checks below, so a stop, an update or an uninstall during the pause counts too.
        f"  WScript.Sleep {RELAUNCH_DELAY_MS}",
        f'  If fso.FileExists(home & "\\.gateway-planned-stop.json") Or fso.FileExists("{marker}") '
        "Or Not fso.FileExists(WScript.ScriptFullName) Then Exit Do",
        f'  If DateDiff("s", began, Now) >= {HEALTHY_RUN_S} Then crashes = 0',
        "  crashes = crashes + 1",
        '  tag = "launcher.crash_relaunch"',
        f'  If crashes > {MAX_RELAUNCHES} Then tag = "launcher.crash_relaunch_gave_up"',
        # ISO local time, spelled out: every built-in date format follows the user's locale.
        '  at = Year(Now) & "-" & Right("0" & Month(Now), 2) & "-" & Right("0" & Day(Now), 2) & "T" & '
        'Right("0" & Hour(Now), 2) & ":" & Right("0" & Minute(Now), 2) & ":" & Right("0" & Second(Now), 2)',
        "  On Error Resume Next",
        '  fso.OpenTextFile(home & "\\logs\\gateway-exit-diag.log", 8, True).WriteLine '
        '"{""ts"": """ & at & """, ""tag"": """ & tag & """, ""crashes"": " & crashes & "}"',
        "  On Error GoTo 0",
        f"  If crashes > {MAX_RELAUNCHES} Then Exit Do",
        "Loop",
    ]


def plain_run_tail(tail: list[str], hermes_home: str) -> list[str]:
    """*tail* with this installer's run block for *hermes_home*, verified whole, replaced by the one
    waiting ``Run`` line it wraps; any other *tail* is returned as it is. The ownership check
    (``gateway_runtime_service_identity._vbs_identity``) then judges the rest as before."""
    size = len(run_lines('""', hermes_home))
    run = next((match for line in tail[:size] if (match := _RUN_LINE.fullmatch(line))), None)
    if run is None or tail[:size] != run_lines(run[1], hermes_home):
        return tail
    return [f"code = sh.Run({run[1]}, 0, True)", *tail[size:]]
