"""
``logler llm guide``: the one primer for an agent that has never seen logler.

The primer is the only place the order of an investigation is written for an agent. The
skill file and every pointer in the docs say "run ``logler llm guide`` first" and repeat
nothing, so a renamed flag is fixed here and nowhere else. ``tests/test_llm_guide.py``
parses every example below against the real commands.

The examples pass their limits explicitly, so they read the same whatever a command's
default is.
"""

import click

from ._core import llm

# Example lines are the lines that start with two spaces and ``logler llm``; the test
# reads them from here. Each command is named in one example only.
GUIDE = """\
logler llm: investigate log files from the command line. Every command prints JSON.

Use it when the evidence of an incident is log files on disk. Do not paste whole logs
into your context: ask a command, bounded, and read the answer.

The order of an investigation, one example per step (app.log stands for your file):

1. How bad is it, and since when?
  logler llm triage app.log --last 1h
  logler llm summarize app.log --focus errors --max-bytes 20000
2. Which entries failed, and which request ids does the log hold?
  logler llm search app.log --level ERROR --limit 20
  logler llm ids app.log --type correlation --limit 20
3. What did one failed request do, and where did its time go? Give the id from step 2.
  logler llm hierarchy req-123 --files app.log
  logler llm bottleneck req-123 --files app.log --top-n 5
  logler llm correlate req-123 --files api.log --files worker.log
4. What was around the error? Give a line number from a search result.
  logler llm context app.log 1523 --before 20 --after 10
5. What differs from a request that worked, or from before?
  logler llm compare req-123 req-124 --files app.log
  logler llm diff app.log --baseline 1h
6. Does the evidence fit your suspected cause?
  logler llm verify-pattern app.log --pattern "timeout after (\\d+)ms" --extract-groups
  logler llm metrics app.log --compact --max-bytes 20000
  logler llm sql "SELECT level, COUNT(*) FROM logs GROUP BY level" --files app.log
7. Keep what you found.
  logler llm session create app.log --name outage
  logler llm session note SESSION_ID --text "db pool exhausted at 14:55"
  logler llm session conclude SESSION_ID --summary "pool too small" --confidence 0.8

Files: name them as arguments (app.log api.log, globs allowed). The commands that take an
id or a query first (hierarchy, bottleneck, correlate, compare, sql) also take --files, one
flag per file; given no file they read *.log in the current folder and name the files read.
Time: --last and --baseline count back from now. For a log of an earlier day give ISO times:
--after/--before (diff: --before-start --before-end --after-start --after-end). A window
that misses the log is "no_data" or zero counts with the log's own times, never "healthy".
Exit codes: 0 results, 1 none (not an error: nothing matched), 2 your mistake (bad flag,
unreadable file), 3 a bug in logler. On 2 the JSON error says what to change.
Size: search, ids and correlate return the first 100 (--limit N; 0 for all) and say how many
there are. --max-bytes N caps what a command prints, where it takes the flag. In sql put
LIMIT in the query.
No ids in the log: ids exits 1 and says so; steps 1, 4 and 6 and search still work; search
by --query instead of an id.
No timestamps in the log: time flags (--last, --after, --before) leave every entry in; leave them out.
Every flag of every command: logler llm COMMAND --help, or docs/LLM_CLI_REFERENCE.md.
"""

SKILL = """\
---
name: logler
description: Investigate log files (find the cause of an incident, follow one request across services' logs) with the logler command line. Use when the evidence is log files on disk.
---

# logler

Use `logler` when you must work out what happened from log files: an incident, a failed
request, a slow one, a change in behaviour between two periods.

Before the first command, run:

    logler llm guide

It prints the order of an investigation, one runnable example for each step, the exit codes
and what to do with a log that has no ids or no timestamps. Follow it; do not guess flags.
"""

# The commands in the order an investigation meets them; any command not listed follows
# in alphabetical order, so a new command never drops out of `logler llm --help`.
ORDER = (
    "guide",
    "triage",
    "summarize",
    "schema",
    "search",
    "ids",
    "sample",
    "hierarchy",
    "bottleneck",
    "correlate",
    "context",
    "compare",
    "diff",
    "verify-pattern",
    "metrics",
    "sql",
    "session",
)


@llm.command("guide")
@click.option("--skill", is_flag=True, help="Print a ready skill file that points here instead.")
def guide(skill: bool) -> None:
    """Print how to investigate with logler: start here if you have not used it."""
    click.echo(SKILL if skill else GUIDE, nl=False)


def _in_investigation_order(ctx: click.Context) -> list[str]:
    names = sorted(llm.commands)
    first = [name for name in ORDER if name in llm.commands]
    return first + [name for name in names if name not in first]


llm.list_commands = _in_investigation_order  # type: ignore[method-assign]
