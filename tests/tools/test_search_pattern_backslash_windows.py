from itertools import pairwise
import json
import shutil
import sys

import pytest

from terminal_backends.local import LocalEnvironment, _quote_bash_path
from tools.file_operations import ShellFileOperations


@pytest.mark.platforms("windows")
def test_search_patterns_reach_git_bash_tools_verbatim(tmp_path, monkeypatch):
    if not shutil.which("rg"):
        pytest.skip("ripgrep is required")
    env = LocalEnvironment(cwd=str(tmp_path))
    ops = ShellFileOperations(env)
    calls = tmp_path / "argv.jsonl"
    recorder = tmp_path / "record.py"
    recorder.write_text(
        "import json, sys\n"
        f"with open({str(calls)!r}, 'a', encoding='utf-8') as out:\n"
        "    out.write(json.dumps(sys.argv[1:]) + '\\n')\n",
        encoding="utf-8",
    )
    execute = ops._exec
    python = _quote_bash_path(sys.executable)

    def record(command, *args, **kwargs):
        prefix = (
            f'rg() {{ {python} record.py rg "$@"; command rg "$@"; }}; '
            f'grep() {{ {python} record.py grep "$@"; command grep "$@"; }}; '
            f'find() {{ {python} record.py find "$@"; command find "$@"; }}; '
        )
        return execute(prefix + command, *args, **kwargs)

    pattern = r"a\\nb"
    glob = r"*\(test\).txt"
    (tmp_path / "sample(test).txt").write_bytes(b"x" * 800 + b"a\\nb\na\nb\n")
    monkeypatch.setattr(ops, "_exec", record)
    try:
        result = ops._search_with_rg(pattern, ".", glob, 10, 0, "content", 0, "rg")
        across = ops._search_with_rg(r"a\nb", ".", glob, 10, 0, "content", 0, "rg")
        ops._search_with_grep("sample", "sample(test).txt", glob, 10, 0, "content", 0)
        has_command = ops._has_command
        monkeypatch.setattr(ops, "_has_command", lambda name: name != "rg" and has_command(name))
        ops._search_files(glob, ".", 10, 0)
        argv = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
        rg, multiline = [args for args in argv if args[0] == "rg" and "--glob" in args]
        grep = next(args for args in argv if args[0] == "grep" and "--include" in args)
        assert grep[grep.index("--include") + 1] == glob
        find = next(args for args in argv if args[0] == "find" and "-name" in args)
        names = [value for option, value in pairwise(find) if option == "-name"]
        assert (rg[rg.index("--glob") + 1], names[-1]) == (glob, glob)
        assert rg[rg.index("-e") + 1] == pattern
        assert "--multiline" not in rg
        assert result.total_count == 1, result.error
        assert r"a\nb" in result.matches[0].content
        assert "multiline" not in (result.warning or "")
        assert "--multiline" in multiline
        assert multiline[multiline.index("-e") + 1] == r"a\nb"
        assert across.total_count > 0, across.error
        assert "multiline" in (across.warning or "")
    finally:
        env.cleanup()
