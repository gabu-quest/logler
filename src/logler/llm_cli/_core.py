"""
What every llm command shares: the ``llm`` group, the exit codes, the JSON output and error
helpers, the ``command`` decorator (error handling and ``--pretty``), level-word options,
glob expansion, the time filter options and how they resolve to bounds, and the max-bytes
truncation.
"""

import functools
import json
import os
import re
import sys
from collections.abc import Callable
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import click

from .._search_core import (
    InvalidPatternError,
    LineNotFoundError,
    _parse_levels,
    level_text,
    parse_duration,
)
from ..config import FormatFileError
from ..parser import format_time, to_utc


def _usage_error_json(e: click.UsageError, err: bool) -> NoReturn:
    """A usage error (a wrong flag, a missing argument, an unknown command) as the JSON
    error object with exit code 2, never click's plain text."""
    where = f" (run `{e.ctx.command_path} --help` for its arguments)" if e.ctx else ""
    _error_json(f"{e.format_message()}{where}", EXIT_USER_ERROR, err=err)


class LlmGroup(click.Group):
    """The ``llm`` group and its subgroups: a usage error under them (a wrong flag, a
    missing argument, an unknown command) is the JSON error object with exit code 2.
    ``logler llm`` alone still prints the help.

    Parsing itself still raises click's ``UsageError`` (a test may parse a command line
    without running it); the group turns it into JSON when it runs the command. A command
    made with ``command(stream=True)`` gets it on stderr.
    """

    group_class = type  # a subgroup is an LlmGroup

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except click.exceptions.NoArgsIsHelpError:
            raise
        except click.UsageError as e:
            _usage_error_json(e, False)

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except click.exceptions.NoArgsIsHelpError:
            raise
        except click.UsageError as e:
            stream = bool(e.ctx and getattr(e.ctx.command, "stream", False))
            _usage_error_json(e, stream)


@click.group(cls=LlmGroup)
def llm():
    """
    LLM-first CLI commands - optimized for AI agents.

    An agent starts with `logler llm guide`.

    All commands output structured JSON by default.
    Answers are bounded: a command that returns one item per match returns the
    first 100 and says how many there are (--limit 0 returns all), and
    --max-bytes caps what is printed.

    Exit codes:
      0 - Success with results
      1 - Success but no results found
      2 - User error (invalid args, file not found)
      3 - Internal error
    """
    pass


# Exit codes
EXIT_SUCCESS = 0  # Success with results
EXIT_NO_RESULTS = 1  # Success but no results found
EXIT_USER_ERROR = 2  # Invalid arguments, file not found
EXIT_INTERNAL_ERROR = 3  # Unexpected exception


def _dumps(data: Any, pretty: bool = False) -> str:
    """The JSON text a command prints for ``data`` (without the closing newline)."""
    return json.dumps(data, indent=2 if pretty else None, default=str)


def _output_json(
    data: dict[str, Any],
    pretty: bool = False,
    err: bool = False,
    max_bytes: int | None = None,
    after_cut: "AfterCut | None" = None,
    count_maps: tuple[str, ...] = (),
) -> None:
    """Output JSON to stdout (or to stderr, for a command whose stdout is its data stream).

    ``max_bytes`` caps what is printed, the closing newline included (``_apply_max_bytes``);
    ``after_cut`` lets the command put its own counts right after a cut.
    """
    if max_bytes is not None:
        data = _apply_max_bytes(data, max_bytes, pretty, after_cut, count_maps)
    click.echo(_dumps(data, pretty), err=err)


def file_error_message(e: BaseException) -> str | None:
    """The one sentence for a file a command cannot open, read or write: ``<file>: <reason>``.

    ``None`` when ``e`` is not an ``OSError`` that names a file and a reason; the caller then
    treats it as any other failure. Both the ``llm`` commands and the plain ones take the
    sentence from here.
    """
    if isinstance(e, OSError) and e.filename and e.strerror:
        return f"{e.filename}: {e.strerror}"
    return None


def _error_json(
    message: str,
    code: int = EXIT_USER_ERROR,
    err: bool = False,
    file: str | None = None,
) -> NoReturn:
    """Output error as JSON and exit; ``file`` adds the key that names the file."""
    data: dict[str, Any] = {"error": message, "code": code}
    if file is not None:
        data["file"] = file
    _output_json(data, err=err)
    sys.exit(code)


def command(
    name: str | None = None,
    *,
    group: click.Group | None = None,
    stream: bool = False,
):
    """Declare an llm command: the one owner of what every command shares.

    Registers the function on ``group`` (default ``llm``) under ``name``, gives it the
    ``--pretty`` option (passed to it as ``pretty``) and turns an exception it does not
    handle into the JSON internal error with exit code 3, except a formats.yaml that cannot
    be used (``FormatFileError``) and a file that cannot be opened, read or written (an
    ``OSError`` that names a file) and a line number the file has no entry for
    (``LineNotFoundError``) and a ``--query`` or ``--exclude-query`` that is not a regex
    (``InvalidPatternError``), which are the user's to put right (exit code 2, the message is the file
    and the reason).
    ``sys.exit`` passes through.
    ``stream=True`` is for a command whose stdout is a stream of one JSON object per line:
    it has no ``--pretty``, and that error goes to stderr.
    """

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except FormatFileError as e:
                _error_json(f"Unusable format file: {e}", err=stream)
            except (LineNotFoundError, InvalidPatternError) as e:
                _error_json(str(e), err=stream)
            except OSError as e:
                message = file_error_message(e)
                if message is not None:
                    _error_json(message, err=stream, file=str(e.filename))
                _error_json(f"Internal error: {e}", EXIT_INTERNAL_ERROR, err=stream)
            except Exception as e:
                _error_json(f"Internal error: {e}", EXIT_INTERNAL_ERROR, err=stream)

        if not stream:
            wrapper = click.option("--pretty", is_flag=True, help="Pretty-print JSON output")(
                wrapper
            )
        cmd = (group or llm).command(name)(wrapper)
        setattr(cmd, "stream", stream)  # read by LlmGroup.invoke for a usage error  # noqa: B010
        return cmd

    return decorate


def _check_level_words(ctx, param, value):
    """Click callback for an option that takes level words: a word that names no level is
    the user's error. ``_parse_levels`` is the one reader of a list of level words."""
    if value:
        try:
            _parse_levels(value)
        except ValueError as e:
            _error_json(str(e))
    return value


def _level_texts(value: str | None) -> set[str] | None:
    """The texts of an entry's level (``WARN``) that a comma list of level words names."""
    return {level_text(name) for name in _parse_levels(value)} if value else None


def _expand_globs(patterns: list[str]) -> list[str]:
    """The files the patterns name. A folder a pattern matches is not a log file."""
    import glob

    files = []
    for pattern in patterns:
        matches = [m for m in glob.glob(pattern, recursive=True) if Path(m).is_file()]
        if matches:
            files.extend(matches)
        elif Path(pattern).is_file():
            files.append(pattern)
    return sorted(set(files))


# A command's own counts to put right after a cut: called with the trimmed answer (its dicts
# are copies, so it may set keys in place) and the cuts, ``{path: (returned, total)}``.
AfterCut = Callable[[dict[str, Any], dict[str, tuple[int, int]]], None]

_Path = tuple[str | int, ...]


def _path_text(path: _Path) -> str:
    text = ""
    for part in path:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else part)
    return text


def _cut(node: Any, cuts: dict[_Path, int], prefix: _Path) -> Any:
    """``node`` with every cut under ``prefix`` applied; every dict is a copy, lists that no
    cut reaches are shared."""
    if isinstance(node, dict):
        items = list(node.items())
        keep = cuts.get(prefix)
        if keep is not None:
            items = items[:keep]
        return {k: _cut(v, cuts, (*prefix, k)) for k, v in items}
    if isinstance(node, list):
        keep = cuts.get(prefix)
        out = node[:keep] if keep is not None else node
        inner = [p for p in cuts if len(p) > len(prefix) and p[: len(prefix)] == prefix]
        if not inner:
            return out if keep is not None else node
        reached = {p[len(prefix)] for p in inner}
        return [_cut(v, cuts, (*prefix, i)) if i in reached else v for i, v in enumerate(out)]
    return node


def _trimmable(node: Any, count_maps: tuple[str, ...], prefix: _Path = ()):
    """Every list, and every dict named in ``count_maps``, under ``node`` that still holds
    something: what a cut can shorten. The cap's own keys are never cut."""
    if isinstance(node, dict):
        if node and prefix and prefix[-1] in count_maps:
            yield prefix, node
            return
        for k, v in node.items():
            if not prefix and k in _CAP_KEYS:
                continue
            yield from _trimmable(v, count_maps, (*prefix, k))
    elif isinstance(node, list) and node:
        yield prefix, node
        for i, v in enumerate(node):
            yield from _trimmable(v, count_maps, (*prefix, i))


def _length_at(node: Any, path: _Path) -> int | None:
    for part in path:
        try:
            node = node[part]
        except (KeyError, IndexError, TypeError):
            return None
    return len(node) if isinstance(node, list | dict) else None


_CAP_KEYS = ("truncated", "truncation")


def _apply_max_bytes(
    data: dict[str, Any],
    max_bytes: int,
    pretty: bool = False,
    after_cut: AfterCut | None = None,
    count_maps: tuple[str, ...] = (),
) -> dict[str, Any]:
    """``data`` cut until its printed JSON, the closing newline included, is at most
    ``max_bytes`` bytes.

    The largest list is cut first, each by as little as fits; nothing else changes. A
    dict is cut (its first keys kept) only when its key is in ``count_maps``: a map of
    counts that grows with the log, such as one count per message. A cut answer says so:
    ``truncated`` is true and ``truncation`` names each list cut, how many items it
    returns and how many it held before this cut (``before_cut``: the items left by the
    command's limit, not every match); ``after_cut`` puts the command's own counts right.
    When even the answer with every list empty is larger, the value is too small for any
    answer: a JSON error, exit 2, naming the smallest value that works.
    """
    if len(_dumps(data, pretty).encode()) + 1 <= max_bytes:
        return data

    totals: dict[_Path, int] = {}
    cuts: dict[_Path, int] = {}

    def build(trial_cuts: dict[_Path, int]) -> tuple[dict[str, Any], int]:
        trial = _cut(data, trial_cuts, ())
        live = {
            p: (k, totals[p]) for p, k in trial_cuts.items() if _length_at(trial, p) is not None
        }
        if after_cut is not None:
            after_cut(trial, {_path_text(p): v for p, v in live.items()})
        trial["truncated"] = True
        trial["truncation"] = [
            {"path": _path_text(p), "returned": k, "before_cut": n} for p, (k, n) in live.items()
        ]
        return trial, len(_dumps(trial, pretty).encode()) + 1

    trial, size = build(cuts)
    while size > max_bytes:
        current = _cut(data, cuts, ())
        candidates = list(_trimmable(current, count_maps))
        if not candidates:
            _error_json(
                f"--max-bytes {max_bytes} is too small for any answer of this command: "
                f"the smallest that works is --max-bytes {size}"
            )
        path, node = max(candidates, key=lambda c: len(_dumps(c[1]).encode()))
        totals.setdefault(path, len(node))
        # The most items of this list that fit, the others as they are now.
        lo, hi, best = 0, len(node) - 1, 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if build({**cuts, path: mid})[1] <= max_bytes:
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        cuts[path] = best
        trial, size = build(cuts)
    return trial


def time_filter_options(f):
    """Add --last, --after, --before to a command."""
    f = click.option(
        "--last", "last_duration", help="Only entries in last N duration (e.g., 30m, 2h)"
    )(f)
    f = click.option(
        "--after", help="Only entries after this time (ISO8601 or relative: -1h, -30m)"
    )(f)
    f = click.option(
        "--before", help="Only entries before this time (ISO8601 or relative: -1h, -30m)"
    )(f)
    return f


def _resolve_time_filters(
    last_duration: str | None, after: str | None, before: str | None
) -> tuple[str | None, str | None]:
    """Resolve time filter options into (time_start, time_end) ISO strings.

    Supports relative time with '-' prefix: --after=-1h --before=-30m
    means "between 1 hour ago and 30 minutes ago".
    """
    if last_duration:
        now = datetime.now(UTC)
        return (format_time(_before(now, last_duration, "--last")), format_time(now))

    time_start = None
    time_end = None
    if after:
        time_start = _parse_time_arg(after, "--after")
    if before:
        time_end = _parse_time_arg(before, "--before")
    return (time_start, time_end)


def _resolve_time_bounds(
    last_duration: str | None, after: str | None, before: str | None
) -> tuple[datetime | None, datetime | None]:
    """The same bounds as aware datetimes, for a command that compares entry times itself."""
    start, end = _resolve_time_filters(last_duration, after, before)
    return (to_utc(start), to_utc(end))


def _outside_bounds(ts: datetime | None, start: datetime | None, end: datetime | None):
    """Whether an entry's time lies outside the (inclusive) bounds.

    An entry with no time is inside any bounds, as it is for the search engine: nothing
    says it is too early or too late.
    """
    return ts is not None and ((start is not None and ts < start) or (end is not None and ts > end))


def _time_text_outside_bounds(ts: str | None, start: datetime | None, end: datetime | None):
    """``_outside_bounds`` for an engine entry, whose time is text."""
    return _outside_bounds(to_utc(ts), start, end)


def _before(now: datetime, duration: str, flag_name: str) -> datetime:
    """``now`` minus a relative duration (``30m``, ``2h``, ``1d``). Text that is no duration,
    or one that reaches back past the calendar's first year, is the user's error."""
    try:
        return now - parse_duration(duration)
    except (ValueError, OverflowError):
        _error_json(
            f"Invalid duration for {flag_name}: {duration}. Use format like '30m', '2h', '1d'"
        )


def _parse_time_arg(value: str, flag_name: str) -> str:
    """Parse a time argument, supporting both ISO8601 and relative durations.

    Relative format: -30m, -2h, -1d (dash prefix + duration)
    """
    if value.startswith("-"):
        return format_time(_before(datetime.now(UTC), value[1:], flag_name))
    else:
        # Absolute ISO8601 timestamp. Without a zone it is UTC, as a log timestamp without
        # one is; every entry's time is zone-aware, so the bound must be too.
        parsed = to_utc(value)
        if parsed is None:
            _error_json(f"Invalid timestamp format for {flag_name}: {value}")
        return format_time(parsed)


def _extract_patterns(values: list[str]) -> list[str]:
    """Extract regex-like patterns from a list of values."""
    if not values:
        return []

    patterns = set()

    # Common patterns
    for val in values[:50]:
        # worker-N pattern
        if re.match(r"^[a-z]+-\d+$", val, re.I):
            patterns.add(r"[a-z]+-\d+")
        # UUID-like
        elif re.match(r"^[a-f0-9-]{36}$", val, re.I):
            patterns.add(r"uuid")
        # req-xxx pattern
        elif re.match(r"^req-[a-z0-9]+$", val, re.I):
            patterns.add(r"req-[a-z0-9]+")
        # trace-xxx pattern
        elif re.match(r"^trace-[a-z0-9]+$", val, re.I):
            patterns.add(r"trace-[a-z0-9]+")
        else:
            # Just add a sample
            if len(patterns) < 5:
                patterns.add(val)

    return sorted(list(patterns))[:10]


def db_source_option(f):
    """Add --db option to a command."""
    return click.option(
        "--db",
        "db_path",
        type=click.Path(exists=True, file_okay=True, dir_okay=False),
        help="sqler database file to use as log source",
    )(f)


class SourceFiles(list[str]):
    """The files a command reads; ``shown`` names them as the user knows them (a ``--db``
    source by its database, not by the temporary file it is read through)."""

    shown: list[str]


@contextmanager
def _db_file_source(files, db_path, default_glob=None):
    """Resolve files + optional --db into a file list with cleanup.

    Args:
        files: File paths or glob patterns from CLI.
        db_path: Optional sqler database path.
        default_glob: If set, use as fallback when neither files nor --db given; the
            command's answer then names the files it read (``SourceFiles.shown``).
    """
    db_jsonl_path = None
    try:
        if not files and not db_path:
            if default_glob:
                files = [default_glob]
            else:
                _error_json("Either FILES or --db is required", EXIT_USER_ERROR)
        file_list = SourceFiles(_expand_globs(list(files)) if files else [])
        file_list.shown = list(file_list)
        if db_path:
            from ..db_source import db_to_jsonl

            db_jsonl_path = db_to_jsonl(db_path)
            file_list.insert(0, db_jsonl_path)
            file_list.shown.insert(0, str(db_path))
        if not file_list:
            if files == [default_glob]:
                _error_json(f"No FILES given and no {default_glob} in the current folder")
            _error_json(f"No files found matching: {files}")
        yield file_list
    finally:
        if db_jsonl_path:
            with suppress(OSError):
                os.unlink(db_jsonl_path)


def files_arguments(f):
    """FILES as plain arguments and as ``--files``/``-f`` (globs allowed), the command
    getting them all as ``files``: an agent may give them either way."""

    @functools.wraps(f)
    def wrapper(*args, file_args: tuple = (), files: tuple = (), **kwargs):
        return f(*args, files=tuple(files) + tuple(file_args), **kwargs)

    wrapper = click.option(
        "--files", "-f", multiple=True, help="Files to read (globs allowed); or give them as FILES"
    )(wrapper)
    return click.argument("file_args", nargs=-1, metavar="[FILES]...")(wrapper)


# How many items a command that returns one item per match or per id gives when no --limit
# is given. ``--limit 0`` gives every one.
DEFAULT_LIMIT = 100


def limit_option(what: str, default: int = DEFAULT_LIMIT):
    """``--limit``: at most N of ``what`` (default ``default``, 0 for all). A command with
    its own default passes it here and to ``_effective_limit``."""
    return click.option(
        "--limit",
        type=click.IntRange(min=0),
        default=None,
        help=f"Return at most N {what} (default {default}; 0 returns all)",
    )


def _effective_limit(limit: int | None, default: int = DEFAULT_LIMIT) -> int | None:
    """The limit a command applies: ``None`` is every item."""
    if limit is None:
        return default
    return limit or None


def _more_text(
    total: int,
    returned: int,
    offset: int | None = None,
    capped: bool = False,
    tail: bool = False,
) -> str | None:
    """The flag that returns the rest, when an answer holds fewer than ``total`` items.

    ``offset`` is given by a command that pages; ``capped`` when ``--max-bytes`` cut the
    items, so a larger limit would not bring more; ``tail`` when the items are the last
    ones (``--tail``), so none come after them and an offset would not page.
    """
    if (offset or 0) + returned >= total:
        return None
    if capped:
        text = f"{returned} of {total} returned to fit --max-bytes"
        if offset is not None and returned and not tail:
            return f"{text}; --offset {offset + returned} returns the ones after these"
        return f"{text}; a larger --max-bytes returns more"
    if tail:
        return f"the last {returned} of {total} returned; a larger --tail returns more"
    text = f"{returned} of {total} returned; --limit 0 returns all"
    if offset is not None:
        text += f", --offset {offset + returned} the ones after these"
    return text


def max_bytes_option(f):
    """``--max-bytes``: a cap on the bytes the command prints (``_apply_max_bytes``)."""
    return click.option(
        "--max-bytes",
        type=click.IntRange(min=1),
        help="Print at most N bytes: lists are cut to fit, and the answer says what was cut",
    )(f)


def _log_time_range(file_list: list[str]) -> dict[str, str] | None:
    """The first and last timestamps of the files, with no filter: ``{"start", "end"}``,
    or ``None`` when no entry has a time."""
    from .. import investigate

    return investigate.search(files=file_list, output_format="count").get("time_range")


def _has_time_filter(last_duration: str | None, after: str | None, before: str | None) -> bool:
    return bool(last_duration or after or before)
