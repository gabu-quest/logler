"""Session management commands: create, list, query, note, conclude."""

import json
import os
import sys
from datetime import datetime

import click

from ._core import (
    EXIT_NO_RESULTS,
    EXIT_SUCCESS,
    EXIT_USER_ERROR,
    _check_level_words,
    _db_file_source,
    _effective_limit,
    _error_json,
    _expand_globs,
    _more_text,
    _output_json,
    command,
    db_source_option,
    files_arguments,
    limit_option,
    llm,
)


# Session management subgroup
@llm.group()
def session():
    """
    Stateful investigation sessions for complex analyses.

    Sessions track investigation steps and can be saved/resumed.
    """
    pass


@command("create", group=session)
@files_arguments
@db_source_option
@click.option("--name", help="Session name")
def session_create(files: tuple, db_path: str | None, name: str | None, pretty: bool):
    """Create a new investigation session."""
    import uuid
    from pathlib import Path

    if not files and not db_path:
        _error_json("Either FILES (or --files) or --db is required", EXIT_USER_ERROR)

    file_list = _expand_globs(list(files)) if files else []

    # Validate DB is readable and has data
    abs_db_path = None
    if db_path:
        from ..db_source import db_to_jsonl

        test_jsonl = db_to_jsonl(db_path)
        os.unlink(test_jsonl)
        abs_db_path = os.path.realpath(db_path)

    session_id = f"sess_{uuid.uuid4().hex[:12]}"
    session_name = name or f"investigation-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

    session_data = {
        "session_id": session_id,
        "name": session_name,
        "created_at": datetime.now().isoformat(),
        "files": file_list,
        "db_path": abs_db_path,
        "status": "active",
        "log": [],
        "correlation_ids": [],
    }

    # Save session
    sessions_dir = Path.home() / ".logler" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)

    session_file = sessions_dir / f"{session_id}.json"
    with open(session_file, "w") as f:
        json.dump(session_data, f, indent=2, default=str)

    output = {
        "session_id": session_id,
        "name": session_name,
        "created_at": session_data["created_at"],
        "files": file_list,
        "db_path": abs_db_path,
        "status": "active",
        "session_file": str(session_file),
    }

    _output_json(output, pretty)
    sys.exit(EXIT_SUCCESS)


@command("list", group=session)
def session_list(pretty: bool):
    """List all investigation sessions."""
    from pathlib import Path

    sessions_dir = Path.home() / ".logler" / "sessions"

    if not sessions_dir.exists():
        _output_json({"sessions": []}, pretty)
        sys.exit(EXIT_SUCCESS)

    sessions = []
    for session_file in sessions_dir.glob("sess_*.json"):
        try:
            with open(session_file) as f:
                data = json.load(f)
                sessions.append(
                    {
                        "session_id": data.get("session_id"),
                        "name": data.get("name"),
                        "created_at": data.get("created_at"),
                        "status": data.get("status"),
                        "files_count": len(data.get("files", [])),
                        "has_db": data.get("db_path") is not None,
                        "correlation_count": len(data.get("correlation_ids", [])),
                    }
                )
        except (json.JSONDecodeError, KeyError):
            pass

    # Sort by created_at descending
    sessions.sort(key=lambda x: x.get("created_at", ""), reverse=True)

    _output_json({"sessions": sessions}, pretty)
    sys.exit(EXIT_SUCCESS)


@command("query", group=session)
@click.argument("session_id")
@db_source_option
@click.option("--level", help="Filter by level", callback=_check_level_words)
@click.option("--query", help="Search pattern")
@limit_option("results, the first in time order")
def session_query(
    session_id: str,
    db_path: str | None,
    level: str | None,
    query: str | None,
    limit: int | None,
    pretty: bool,
):
    """Query logs within a session context."""
    from pathlib import Path

    from .. import investigate

    sessions_dir = Path.home() / ".logler" / "sessions"
    session_file = sessions_dir / f"{session_id}.json"

    if not session_file.exists():
        _error_json(f"Session not found: {session_id}")

    with open(session_file) as f:
        session_data = json.load(f)

    files = tuple(session_data.get("files", []))
    # CLI --db overrides stored db_path
    effective_db = db_path or session_data.get("db_path")

    cap = _effective_limit(limit)
    with _db_file_source(files, effective_db) as file_list:
        result = investigate.search(
            files=file_list, query=query, level=level, limit=cap or 0, output_format="full"
        )
    result["returned"] = len(result.get("results", []))
    more = _more_text(result.get("total_matches", 0), result["returned"])
    if more:
        result["more"] = more

    # Track correlation IDs seen in this session
    correlations = set(session_data.get("correlation_ids", []))
    for item in result.get("results", []):
        entry = item.get("entry", item)
        cid = entry.get("correlation_id")
        if cid:
            correlations.add(cid)
    session_data["correlation_ids"] = sorted(correlations)

    # Log the query
    session_data["log"].append(
        {
            "timestamp": datetime.now().isoformat(),
            "action": "query",
            "params": {"level": level, "query": query, "limit": limit},
            "results_count": len(result.get("results", [])),
        }
    )

    with open(session_file, "w") as f:
        json.dump(session_data, f, indent=2, default=str)

    _output_json(result, pretty)
    sys.exit(EXIT_SUCCESS if result.get("results") else EXIT_NO_RESULTS)


@command("note", group=session)
@click.argument("session_id")
@click.option("--text", required=True, help="Note text")
def session_note(session_id: str, text: str, pretty: bool):
    """Add a note to a session."""
    from pathlib import Path

    sessions_dir = Path.home() / ".logler" / "sessions"
    session_file = sessions_dir / f"{session_id}.json"

    if not session_file.exists():
        _error_json(f"Session not found: {session_id}")

    with open(session_file) as f:
        session_data = json.load(f)

    note_entry = {"timestamp": datetime.now().isoformat(), "action": "note", "text": text}

    session_data["log"].append(note_entry)

    with open(session_file, "w") as f:
        json.dump(session_data, f, indent=2, default=str)

    _output_json({"status": "ok", "note": note_entry}, pretty)
    sys.exit(EXIT_SUCCESS)


@command("conclude", group=session)
@click.argument("session_id")
@click.option("--summary", required=True, help="Investigation summary")
@click.option("--root-cause", help="Root cause description")
@click.option("--confidence", type=float, default=0.8, help="Confidence level (0.0-1.0)")
def session_conclude(
    session_id: str, summary: str, root_cause: str | None, confidence: float, pretty: bool
):
    """Conclude a session with findings."""
    from pathlib import Path

    sessions_dir = Path.home() / ".logler" / "sessions"
    session_file = sessions_dir / f"{session_id}.json"

    if not session_file.exists():
        _error_json(f"Session not found: {session_id}")

    with open(session_file) as f:
        session_data = json.load(f)

    conclusion = {
        "summary": summary,
        "root_cause": root_cause,
        "confidence": confidence,
        "concluded_at": datetime.now().isoformat(),
    }

    session_data["status"] = "concluded"
    session_data["conclusion"] = conclusion
    session_data["log"].append(
        {
            "timestamp": datetime.now().isoformat(),
            "action": "conclude",
            "conclusion": conclusion,
        }
    )

    with open(session_file, "w") as f:
        json.dump(session_data, f, indent=2, default=str)

    output = {
        "session_id": session_id,
        "conclusion": conclusion,
        "investigation_log": session_data["log"],
    }

    _output_json(output, pretty)
    sys.exit(EXIT_SUCCESS)
