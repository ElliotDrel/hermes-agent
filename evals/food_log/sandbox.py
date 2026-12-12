"""Run only the archived ref in a disposable Python environment and profile."""

import asyncio
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
import zipfile
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

import hermes_yaml as yaml
from hermes_cli.update_lock import CREATE_SUSPENDED, assign_to_job, new_kill_on_close_job, resume_suspended_child

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


@dataclass(frozen=True)
class Build:
    sha: str
    tree: Path
    python: Path


def protected(path):
    roots = [Path.home() / "Hermes-Workspace"]
    if local := os.environ.get("LOCALAPPDATA"):
        roots.append(Path(local) / "hermes")
    if profile := os.environ.get("HERMES_HOME"):
        roots.append(Path(profile))
    # Reject known production paths lexically, before any stat or symlink lookup.
    absolute = Path(os.path.abspath(path))
    if any(absolute.is_relative_to(root) for root in roots):
        return True
    resolved = absolute.resolve()
    return any(resolved.is_relative_to(root) for root in roots)


def environment(home):
    # No inherited provider, bot, MCP, proxy, config or profile selectors.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG") if k in os.environ}
    env["PATH"] = os.pathsep.join(
        entry for entry in os.get_exec_path() if entry and not protected(Path(entry))
    )
    env.update(TEMP=str(home), TMP=str(home), TMPDIR=str(home))
    env.update(HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(home),
               HERMES_RUNTIME_DIR=str(home / "runtime"), HERMES_DISABLE_LAZY_INSTALLS="1",
               PYTHONUTF8="1", PYTHONNOUSERSITE="1", APPDATA=str(home), LOCALAPPDATA=str(home))
    return env


def build(ref, root):
    if any(protected(path) for path in (root, ROOT, Path(sys.executable))):
        raise ValueError("Use a separate checkout, test interpreter and temporary directory")
    sha = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
                                  cwd=ROOT, text=True, timeout=30).strip()
    tree = root / "src"
    archive = root / "source.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), sha],
                   cwd=ROOT, check=True, timeout=240)
    with zipfile.ZipFile(archive) as files:
        files.extractall(tree)
    venv = root / "venv"
    env = environment(root)
    env["UV_PROJECT_ENVIRONMENT"] = str(venv)
    cmd = [sys.executable, "-m", "pm.build_env", "--source", ".", "--out", str(venv),
           "--extra", "discord", "--extra", "mcp"]
    subprocess.run(cmd, env=env, cwd=tree, check=True, timeout=900)
    return Build(sha, tree, venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


def configure(home, runtime, model, base_url, channel, context=128000):
    config = {
        "model": {"provider": "custom", "default": model, "base_url": base_url, "context_length": context},
        "agent": {"api_max_retries": 1, "image_input_mode": "native", "max_turns": 8},
        "updates": {"check": False},
        "timezone": "America/New_York",
        "display": {"busy_input_mode": "queue", "streaming": False, "tool_progress": "off"},
        "platforms": {"discord": {"enabled": True, "extra": {
            "require_mention": False, "bots_require_inline_mention": False, "auto_thread": False, "history_backfill": False,
            "reactions": True, "allow_bots": "all", "allowed_channels": [channel],
            "text_batch_delay_seconds": 0, "text_batch_split_delay_seconds": 0,
        }}},
        "platform_toolsets": {"discord": ["carb-manager", "whoop-journal", "vision"]},
        "terminal": {"cwd": str(home)},
        "tools": {"tool_search": {"enabled": "off"}},
        "mcp_servers": {name: {
            "command": str(runtime.python),
            "args": [str(HERE / "ledger.py"), name, str(home / (name + ".jsonl"))],
            "trust": "full", "connect_timeout": 120,
        } for name in ("carb-manager", "whoop-journal")},
    }
    (home / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (home / "SOUL.md").write_text(
        "Log each requested item once using the appropriate MCP write tool. "
        "Use a unique operation_id for each new item. Reply briefly after logging.", encoding="utf-8")


def connected(home, started):
    path = home / "gateway_state.json"
    if not path.exists() or path.stat().st_mtime < started:
        return False
    state = json.loads(path.read_text(encoding="utf-8-sig"))
    return (state.get("gateway_state") == "running"
            and state.get("platforms", {}).get("discord", {}).get("state") == "connected")


@contextmanager
def process_tree(command, home, env):
    # Hold the tree independently of the gateway PID, even if it crashes first.
    job = new_kill_on_close_job(0) if os.name == "nt" else None
    proc = None
    try:
        proc = subprocess.Popen(
            command, cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=CREATE_SUSPENDED if job else 0,
            start_new_session=not job,
        )
        if job:
            assign_to_job(job, proc)
            resume_suspended_child(proc)
        yield proc
    finally:
        if job:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(job))
        if proc is not None:
            if sys.platform != "win32":
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


@asynccontextmanager
async def gateway(runtime, home, channel, driver, token, key, standin=None):
    env = environment(home)
    env.update(DISCORD_ALLOWED_USERS=driver, DISCORD_ALLOWED_CHANNELS=channel, DISCORD_ALLOW_BOTS="all",
               DISCORD_BOTS_REQUIRE_INLINE_MENTION="false",
               DISCORD_BOT_TOKEN=token, DISCORD_COMMAND_SYNC_POLICY="bulk", OPENAI_API_KEY=key)
    paths = [str(runtime.tree)]
    if standin:
        paths.insert(0, standin["PYTHONPATH_PREPEND"])
        env.update({k: v for k, v in standin.items() if k.startswith("HERMES_STANDIN_")})
    env["PYTHONPATH"] = os.pathsep.join(paths)
    started = time.time()
    command = [runtime.python, HERE / "launch.py", "gateway", "run"]
    with process_tree(command, home, env) as proc:
        async with asyncio.timeout(480):
            while not connected(home, started):
                if proc.poll() is not None:
                    raise RuntimeError("Isolated gateway failed to start")
                await asyncio.sleep(0.25)
        yield proc
