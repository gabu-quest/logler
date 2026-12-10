"""The primer of ``logler llm guide`` is a contract with the real commands.

Every example line is parsed by click against the command it names, so a renamed or removed
flag fails here in the commit that renames it; and every example is run on a sample log, so
one that parses and then refuses its arguments (exit 2) fails too.
"""

import json
import shlex
import shutil
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from logler.cli import main
from logler.llm_cli import llm
from logler.llm_cli._guide import GUIDE, ORDER, SKILL


def _examples() -> list[list[str]]:
    lines = [ln for ln in GUIDE.splitlines() if ln.startswith("  logler llm ")]
    return [shlex.split(ln)[1:] for ln in lines]  # drop the program name


def _parse(args: list[str], workdir: Path) -> click.Context:
    """Resolve ``args`` (without the program name) to a command and parse its arguments."""
    for token in args:
        if token.endswith(".log"):
            (workdir / token).touch()  # a file argument must exist to parse
    ctx = click.Context(main, info_name="logler")
    cmd: click.Command = main
    rest = list(args)
    while isinstance(cmd, click.Group):
        name, sub, rest = cmd.resolve_command(ctx, rest)
        assert sub is not None, f"no command {name!r}"
        ctx = (
            sub.make_context(name, rest, parent=ctx)
            if not isinstance(sub, click.Group)
            else (click.Context(sub, info_name=name, parent=ctx))
        )
        cmd = sub
    return ctx


def test_the_primer_is_short_and_has_examples():
    assert len(GUIDE.splitlines()) <= 80
    assert len(_examples()) == 16
    # every mention of a command at the start of a line is an example the tests read
    assert [ln for ln in GUIDE.splitlines() if ln.lstrip().startswith("logler llm ")] == [
        ln for ln in GUIDE.splitlines() if ln.startswith("  logler llm ")
    ]


@pytest.mark.parametrize("args", _examples(), ids=lambda a: " ".join(a[:3]))
def test_every_example_parses_against_the_real_command(args, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _parse(args, tmp_path)


def test_every_example_runs_without_a_usage_error(tmp_path, monkeypatch):
    """Each example, as written, on a real log: results (0) or none (1), never exit 2 or 3.
    The session examples run in order, SESSION_ID standing for the id ``create`` printed."""
    # 2501 lines, so the line number of the context example exists
    sample = Path(__file__).parent.parent / "examples" / "logs" / "live_follow_demo.log"
    for name in ("app.log", "api.log", "worker.log"):
        shutil.copy(sample, tmp_path / name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    runner = CliRunner()
    session_id = None
    codes = {}
    for args in _examples():
        if "SESSION_ID" in args:
            assert session_id is not None, "the create example comes before the others"
            args = [session_id if a == "SESSION_ID" else a for a in args]
        result = runner.invoke(main, args)
        codes[" ".join(args[:3])] = result.exit_code
        if args[1:3] == ["session", "create"]:
            session_id = json.loads(result.output)["session_id"]
    assert len(codes) == 16
    assert {name: code for name, code in codes.items() if code not in (0, 1)} == {}


def test_a_misspelled_flag_in_an_example_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = next(a for a in _examples() if "--level" in a)
    bad = ["--levl" if a == "--level" else a for a in args]
    with pytest.raises(click.UsageError):
        _parse(bad, tmp_path)


def test_each_command_is_named_in_one_example_only():
    named = [
        tuple(
            a[1 : 3 if a[1] in llm.commands and isinstance(llm.commands[a[1]], click.Group) else 2]
        )
        for a in _examples()
    ]
    names = [n[0] for n in named]
    assert all(name in llm.commands for name in names)
    # `session` is one group with three examples; every other command appears once
    singles = [n for n in named if n[0] != "session"]
    assert len(singles) == len({n for n in singles})
    assert len({n for n in named if n[0] == "session"}) == len(
        [n for n in named if n[0] == "session"]
    )


def test_the_help_order_lists_every_command_once():
    names = llm.list_commands(click.Context(llm))
    assert sorted(names) == sorted(llm.commands)
    assert all(name in llm.commands for name in ORDER)
    assert names[: len(ORDER)] == list(ORDER)


def test_guide_prints_the_primer_and_the_skill():
    runner = CliRunner()
    out = runner.invoke(main, ["llm", "guide"])
    assert out.exit_code == 0
    assert out.output == GUIDE
    skill = runner.invoke(main, ["llm", "guide", "--skill"])
    assert skill.exit_code == 0
    assert skill.output == SKILL
    assert skill.output.startswith("---\nname: logler\n")
    assert len(skill.output.splitlines()) <= 20


def test_the_skill_names_only_the_guide_command():
    # Nothing here can go stale when a command changes: the one command it names is guide.
    commands = [w for w in SKILL.split("logler llm ")[1:]]
    assert commands and all(c.startswith("guide") for c in commands)
    for name in llm.commands:
        if name != "guide":
            assert f"logler llm {name}" not in SKILL


def test_help_lines_point_at_the_guide():
    runner = CliRunner()
    assert "logler llm guide" in runner.invoke(main, ["--help"]).output
    assert "logler llm guide" in runner.invoke(main, ["llm", "--help"]).output
