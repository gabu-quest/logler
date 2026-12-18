"""Correlation commands (M2.4, M3.4): correlation group + correlate-events."""

import sys
from pathlib import Path
from typing import Any

import click

from ..config import config_problem, find_correlations_config, load_correlations_config
from ..parser import to_utc
from ._core import (
    EXIT_NO_RESULTS,
    EXIT_SUCCESS,
    EXIT_USER_ERROR,
    _check_level_words,
    _db_file_source,
    _effective_limit,
    _error_json,
    _more_text,
    _output_json,
    command,
    db_source_option,
    files_arguments,
    limit_option,
    llm,
    max_bytes_option,
)

# The two cluster commands show 10 clusters of 10 entries each unless told otherwise.
CLUSTER_LIMIT = 10
CLUSTER_ENTRIES = 10


def _entries_option(f):
    """``--entries``: at most N entries listed in each cluster (0 lists all)."""
    return click.option(
        "--entries",
        type=click.IntRange(min=0),
        default=CLUSTER_ENTRIES,
        show_default=True,
        help="List at most N entries in each cluster, the nearest to its anchor time (0 lists all)",
    )(f)


def _pick_entries(
    entries: list[dict[str, Any]], anchor: str | None, keep: int
) -> list[dict[str, Any]]:
    """The entries a cluster lists, in time order: the ``keep`` nearest the ``anchor`` time (a
    tie goes to the earlier entry), or the first ``keep`` when the cluster has no usable
    anchor. ``keep`` 0 lists every entry as the library gave it. An entry with no time is
    the farthest from any anchor and the last in time order: it is listed only when the
    timed ones leave room, after them, in the order it came."""
    if not keep:
        return entries
    anchor_dt = to_utc(anchor) if isinstance(anchor, str) else None
    timed = []
    untimed = []
    for index, entry in enumerate(entries):
        when = to_utc(entry.get("timestamp"))
        if when is None:
            untimed.append(entry)
        else:
            timed.append((when, index, entry))
    if anchor_dt is not None:
        timed = sorted(timed, key=lambda t: (abs(t[0] - anchor_dt), t[0], t[1]))
    else:
        timed.sort(key=lambda t: (t[0], t[1]))
    kept = sorted(timed[:keep], key=lambda t: (t[0], t[1]))
    return [t[2] for t in kept] + untimed[: keep - len(kept)]


def _more_entries_text(clusters: list[dict[str, Any]]) -> str | None:
    """One sentence naming the flag for the rest, when a cluster lists fewer entries than
    it has."""
    if all(c["entries_returned"] >= c["entry_count"] for c in clusters):
        return None
    return (
        "some clusters list fewer entries than they have (see entry_count); "
        "--entries 0 returns every entry"
    )


def _clusters_answer(
    output: dict[str, Any], clusters: list[dict[str, Any]], total: int, pretty: bool, max_bytes
) -> None:
    """Print a clustering answer: ``returned`` and, when cut, the flag for the rest.

    Each cluster has ``entry_count`` (its real size) and ``entries_returned`` (what it
    lists); ``more_entries`` is there while any listed cluster lists fewer than it has.
    ``--max-bytes`` cuts the list of clusters, never one cluster's ``entries`` (the cluster
    list is always the larger, so ``_apply_max_bytes`` shortens it first, down to what
    fits), so ``entries_returned`` stays true; ``more_entries`` is put right for the
    clusters left.
    """
    output["returned"] = len(clusters)
    more = _more_text(total, len(clusters))
    if more:
        output["more"] = more
    more_entries = _more_entries_text(clusters)
    if more_entries:
        output["more_entries"] = more_entries
    output["clusters"] = clusters

    def after_cut(trial: dict[str, Any], cuts: dict[str, tuple[int, int]]) -> None:
        more_entries = _more_entries_text(trial["clusters"])
        if more_entries:
            trial["more_entries"] = more_entries
        else:
            trial.pop("more_entries", None)
        if "clusters" in cuts:
            trial["returned"] = cuts["clusters"][0]
            trial.pop("more", None)
            more = _more_text(total, trial["returned"], capped=True)
            if more:
                trial["more"] = more

    _output_json(output, pretty, max_bytes=max_bytes, after_cut=after_cut)


@llm.group()
def correlation():
    """
    Manage and run correlation rules.

    Apply user-defined correlation rules from .logler/correlations.yaml
    to discover relationships between log entries across files.
    """
    pass


@command("list", group=correlation)
@click.option("--config-dir", help="Directory to search for .logler/correlations.yaml")
def correlation_list(config_dir: str | None, pretty: bool):
    """List available correlation rule groups.

    Shows all correlation groups defined in .logler/correlations.yaml
    with their rule types and descriptions.
    """
    search_dir = Path(config_dir) if config_dir else Path.cwd()
    config_path = find_correlations_config(search_dir)

    output: dict[str, Any] = {
        "config_path": None,
        "groups": {},
    }

    if not config_path:
        output["error"] = "No .logler/correlations.yaml found"
        _output_json(output, pretty)
        sys.exit(EXIT_NO_RESULTS)

    output["config_path"] = str(config_path)

    try:
        config = load_correlations_config(config_path)
    except (OSError, ValueError) as e:
        output["config_error"] = config_problem(e)
        _output_json(output, pretty)
        sys.exit(EXIT_USER_ERROR)

    for name, group in config.correlations.items():
        rules_summary: list[dict[str, Any]] = []
        for rule in group.rules:
            if rule.type == "field_match":
                rules_summary.append(
                    {
                        "type": "field_match",
                        "source_field": rule.source.field,
                        "target_field": rule.target.field,
                        "source_pattern": rule.source.file_pattern,
                        "target_pattern": rule.target.file_pattern,
                    }
                )
            elif rule.type == "temporal":
                anchor_desc: dict[str, str | None] = {}
                if rule.anchor.level:
                    anchor_desc["level"] = rule.anchor.level
                if rule.anchor.pattern:
                    anchor_desc["pattern"] = rule.anchor.pattern
                if rule.anchor.field:
                    anchor_desc["field"] = rule.anchor.field
                    anchor_desc["condition"] = rule.anchor.condition
                rules_summary.append(
                    {
                        "type": "temporal",
                        "anchor": anchor_desc,
                        "window": rule.window,
                    }
                )

        output["groups"][name] = {
            "description": group.description,
            "rule_count": len(group.rules),
            "rules": rules_summary,
        }

    has_groups = bool(output["groups"])
    _output_json(output, pretty)
    sys.exit(EXIT_SUCCESS if has_groups else EXIT_NO_RESULTS)


@command("run", group=correlation)
@files_arguments
@db_source_option
@click.option("--rule", "-r", "rule_name", help="Run only this named correlation group")
@click.option("--config-dir", help="Directory to search for .logler/correlations.yaml")
@limit_option("clusters", CLUSTER_LIMIT)
@_entries_option
@max_bytes_option
def correlation_run(
    files: tuple,
    db_path: str | None,
    rule_name: str | None,
    config_dir: str | None,
    limit: int | None,
    entries: int,
    max_bytes: int | None,
    pretty: bool,
):
    """Run correlation rules against log files.

    Applies rules from .logler/correlations.yaml to discover relationships
    between entries across files. Creates virtual trace IDs linking related
    entries that share field values or temporal proximity.

    Examples:
        logler llm correlation run "factory/*.log"
        logler llm correlation run -f "factory/*.log"
        logler llm correlation run -f "mes_*.log" -f "plc_*.log" --rule batch-tracking
    """
    from .. import investigate
    from ..correlator import correlate_by_rules

    with _db_file_source(files, db_path) as file_list:
        # Find and load correlation config
        search_dir = Path(config_dir) if config_dir else Path.cwd()
        config_path = find_correlations_config(search_dir)
        if not config_path:
            _error_json("No .logler/correlations.yaml found. Create one or specify --config-dir.")

        try:
            config = load_correlations_config(config_path)
        except (OSError, ValueError) as e:
            _error_json(f"Unusable correlations file: {config_path}: {config_problem(e)}")
        if not config.correlations:
            _error_json("No correlation rules defined in config.")

        # Load all entries from files
        all_entries = []
        for file_path in file_list:
            result = investigate.search(files=[file_path], output_format="full")
            for item in result.get("results", []):
                entry = item.get("entry", {})
                if entry:
                    all_entries.append(entry)

        if not all_entries:
            output = {
                "config_path": str(config_path),
                "files_searched": len(file_list),
                "entries_loaded": 0,
                "clusters": [],
                "total_clusters": 0,
            }
            _output_json(output, pretty)
            sys.exit(EXIT_NO_RESULTS)

        # Run correlation
        result = correlate_by_rules(
            entries=all_entries,
            config=config,
            group_name=rule_name,
        )

        # Strip full entries from clusters for output (keep counts and metadata)
        output_clusters = []
        for cluster in result["clusters"]:
            slim = {
                "virtual_trace_id": cluster["virtual_trace_id"],
                "group": cluster["group"],
                "rule_type": cluster["rule_type"],
                "entry_count": cluster["entry_count"],
            }
            if cluster["rule_type"] == "field_match":
                slim["shared_value"] = cluster["shared_value"]
                slim["source_field"] = cluster["source_field"]
                slim["target_field"] = cluster["target_field"]
                slim["source_count"] = cluster["source_count"]
                slim["target_count"] = cluster["target_count"]
            elif cluster["rule_type"] == "temporal":
                slim["anchor_timestamp"] = cluster["anchor_timestamp"]
                slim["anchor_message"] = cluster["anchor_message"]
                slim["window"] = cluster["window"]

            # Include condensed entry references
            picked = _pick_entries(cluster["entries"], cluster.get("anchor_timestamp"), entries)
            slim["entries_returned"] = len(picked)
            slim["entries"] = [
                {
                    "file": Path(e.get("file", "")).name,
                    "line_number": e.get("line_number"),
                    "timestamp": e.get("timestamp"),
                    "level": e.get("level"),
                    "message": (e.get("message") or "")[:200],
                }
                for e in picked
            ]

            output_clusters.append(slim)

        cap = _effective_limit(limit, CLUSTER_LIMIT)
        if cap:
            output_clusters = output_clusters[:cap]

        output = {
            "config_path": str(config_path),
            "files_searched": len(file_list),
            "entries_loaded": len(all_entries),
            "groups_applied": result["groups_applied"],
            "total_clusters": result["total_clusters"],
            "total_entries_correlated": result["total_entries_correlated"],
        }
        _clusters_answer(output, output_clusters, result["total_clusters"], pretty, max_bytes)
        sys.exit(EXIT_SUCCESS if result["total_clusters"] > 0 else EXIT_NO_RESULTS)


@command("correlate-events")
@files_arguments
@db_source_option
@click.option(
    "--anchor-timestamp",
    help="ISO8601 timestamp to correlate around",
)
@click.option(
    "--anchor-file",
    help="File path of the anchor entry",
)
@click.option(
    "--anchor-line",
    type=int,
    help="Line number of the anchor entry",
)
@click.option(
    "--trigger-level",
    help="Find trigger events by log level (e.g., ERROR)",
    callback=_check_level_words,
)
@click.option(
    "--trigger-pattern",
    help="Find trigger events by regex pattern",
)
@click.option(
    "--trigger-field",
    help="Field name for trigger condition",
)
@click.option(
    "--trigger-condition",
    help="Numeric condition for trigger field (e.g., '< 2.0')",
)
@click.option(
    "--window",
    "-w",
    default="5s",
    help="Time window around events (e.g., 5s, 1m, 500ms)",
)
@limit_option("clusters", CLUSTER_LIMIT)
@_entries_option
@max_bytes_option
def correlate_events_cmd(
    files: tuple,
    db_path: str | None,
    anchor_timestamp: str | None,
    anchor_file: str | None,
    anchor_line: int | None,
    trigger_level: str | None,
    trigger_pattern: str | None,
    trigger_field: str | None,
    trigger_condition: str | None,
    window: str,
    limit: int | None,
    entries: int,
    max_bytes: int | None,
    pretty: bool,
):
    """Find all events across files within a time window of reference events.

    Three modes of operation:

    1. Anchor entry: Specify --anchor-file and --anchor-line to correlate
       around a specific log entry.

    2. Anchor timestamp: Specify --anchor-timestamp to correlate around
       a point in time.

    3. Trigger-based: Specify --trigger-level, --trigger-pattern, or
       --trigger-field/--trigger-condition to automatically find trigger
       events and correlate around each one.

    Examples:
        logler llm correlate-events -f "*.log" --anchor-timestamp "2024-01-15T10:00:13Z" -w 5s
        logler llm correlate-events -f "*.log" --trigger-level ERROR -w 3s
        logler llm correlate-events -f "sensor_*.log" -f "plc_*.log" --trigger-field pressure --trigger-condition "< 2.0" -w 10s
    """
    from .. import investigate
    from ..event_correlator import correlate_events

    with _db_file_source(files, db_path) as file_list:
        # Build anchor_entry if file+line specified
        anchor_entry = None
        if anchor_file and anchor_line:
            try:
                result = investigate.search(files=[anchor_file])
                for item in result.get("results", []):
                    entry = item.get("entry", {})
                    if entry.get("line_number") == anchor_line:
                        anchor_entry = entry
                        break
                if anchor_entry is None:
                    _error_json(f"Could not find entry at {anchor_file}:{anchor_line}")
            except (RuntimeError, OSError) as e:  # OSError: a file the engine cannot read
                _error_json(f"Failed to read anchor file: {e}")

        # Build trigger dict if trigger options specified
        trigger = None
        has_trigger = any([trigger_level, trigger_pattern, trigger_field])
        if has_trigger:
            trigger = {}
            if trigger_level:
                trigger["level"] = trigger_level
            if trigger_pattern:
                trigger["pattern"] = trigger_pattern
            if trigger_field:
                trigger["field"] = trigger_field
            if trigger_condition:
                trigger["condition"] = trigger_condition

        # Must have at least one mode
        if anchor_entry is None and anchor_timestamp is None and trigger is None:
            _error_json(
                "Must specify one of: --anchor-file/--anchor-line, "
                "--anchor-timestamp, or --trigger-level/--trigger-pattern/--trigger-field"
            )

        # Run correlation
        result = correlate_events(
            files=file_list,
            anchor_entry=anchor_entry,
            anchor_timestamp=anchor_timestamp,
            trigger=trigger,
            window=window,
            limit=_effective_limit(limit, CLUSTER_LIMIT),
        )

        if result.get("error"):
            _error_json(result["error"])

        # Slim down entries in clusters for output
        output_clusters = []
        for cluster in result.get("clusters", []):
            slim = {
                "virtual_trace_id": cluster["virtual_trace_id"],
                "rule_type": cluster["rule_type"],
                "anchor_timestamp": cluster.get("anchor_timestamp"),
                "anchor_message": cluster.get("anchor_message"),
                "anchor_file": cluster.get("anchor_file"),
                "window": cluster["window"],
                "entry_count": cluster["entry_count"],
            }

            if cluster["rule_type"] == "event_trigger":
                slim["trigger"] = cluster.get("trigger")

            # Condensed entry references
            picked = _pick_entries(cluster["entries"], cluster.get("anchor_timestamp"), entries)
            slim["entries_returned"] = len(picked)
            slim["entries"] = [
                {
                    "file": Path(e.get("file", "")).name,
                    "line_number": e.get("line_number"),
                    "timestamp": e.get("timestamp"),
                    "level": e.get("level"),
                    "message": (e.get("message") or "")[:200],
                }
                for e in picked
            ]

            output_clusters.append(slim)

        output = {
            "files_searched": result["files_searched"],
            "window": result["window"],
            "total_clusters": result["total_clusters"],
            "total_entries_correlated": result["total_entries_correlated"],
        }
        _clusters_answer(output, output_clusters, result["total_clusters"], pretty, max_bytes)
        sys.exit(EXIT_SUCCESS if result["total_clusters"] > 0 else EXIT_NO_RESULTS)
