"""The agent commands give bounded, true answers on their first call.

- ``search`` returns the first 100 results by default, without the raw line, and says how
  many matched and the flag that returns the rest; ``ids``, ``correlate`` and
  ``session query`` take the same default (``correlation run`` and ``correlate-events``
  give 10 clusters of 10 entries: ``test_llm_cluster_entries.py``).
- A time window that holds no entry is never "healthy": no data, confidence 0, the log's
  own first and last times, exit 1.
- ``--max-bytes`` is a cap on what is printed; a value no answer fits is exit 2 naming the
  smallest value that works.
- Every command that takes ``--files`` takes them as plain arguments too, and a command
  that falls back to ``*.log`` names the files it read.
- A usage error is the JSON error object with exit 2.
- ``triage``'s suggested commands run as written.

Sample logs (exact counts): ``examples/logs/live_follow_demo.log`` has 2501 entries (1766
INFO, 496 WARN, 239 ERROR), 250 thread ids, 251 correlation and trace ids, 5 services;
``examples/logs/production_incident.log`` has 41 entries (21 INFO, 5 WARN, 12 ERROR,
3 FATAL) from 2024-01-15T14:55:00.123Z to 2024-01-15T14:55:08.567Z.
"""

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
DEMO = "examples/logs/live_follow_demo.log"
INCIDENT = "examples/logs/production_incident.log"
FUTURE = "2030-01-01T00:00:00Z"


def llm(*args: str, cwd: Path = ROOT) -> tuple[int, str, str]:
    result = subprocess.run(
        [sys.executable, "-m", "logler.cli", "llm", *args],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(cwd),
    )
    return result.returncode, result.stdout, result.stderr


class TestSearchDefaults:
    def test_a_bare_search_returns_the_first_100_without_the_raw_line(self):
        code, out, _ = llm("search", DEMO)
        assert code == 0
        assert len(out.encode()) == 29914  # the whole result was 1.44 MB
        data = json.loads(out)
        assert data["summary"] == {
            "total_matches": 2501,
            "returned": 100,
            "files_searched": 1,
            "offset": 0,
            "has_more": True,
            "more": "100 of 2501 returned; --limit 0 returns all, --offset 100 the ones after these",
        }
        assert len(data["results"]) == 100
        assert [r["line_number"] for r in data["results"]] == list(range(1, 101))
        assert [r for r in data["results"] if "raw" in r] == []

    def test_the_counts_by_level_are_of_every_match_not_the_page(self):
        code, out, _ = llm("search", DEMO)
        assert code == 0
        assert json.loads(out)["aggregations"] == {
            "by_level": {"WARN": 496, "INFO": 1766, "ERROR": 239}
        }

    def test_limit_0_returns_every_match(self):
        code, out, _ = llm("search", DEMO, "--limit", "0")
        assert code == 0
        data = json.loads(out)
        assert data["summary"]["returned"] == 2501
        assert data["summary"]["has_more"] is False
        assert "more" not in data["summary"]
        assert len(data["results"]) == 2501

    def test_tail_says_it_is_the_last_ones_and_names_no_offset(self):
        code, out, _ = llm("search", DEMO, "--tail", "3")
        assert code == 0
        data = json.loads(out)
        assert [r["line_number"] for r in data["results"]] == [2499, 2500, 2501]
        assert data["summary"]["more"] == (
            "the last 3 of 2501 returned; a larger --tail returns more"
        )

    def test_include_raw_gives_the_raw_line(self):
        code, out, _ = llm("search", INCIDENT, "--limit", "1", "--include-raw")
        assert code == 0
        result = json.loads(out)["results"][0]
        assert result["raw"].startswith('{"timestamp":"2024-01-15T14:55:00.123Z","level":"INFO"')

    def test_ids_returns_the_100_most_frequent_of_each_kind_and_the_counts(self):
        code, out, _ = llm("ids", DEMO)
        assert code == 0
        assert len(out.encode()) == 38750  # it was 95 256 bytes
        data = json.loads(out)
        assert data["counts"] == {
            "thread_ids": {"total": 250, "returned": 100},
            "correlation_ids": {"total": 251, "returned": 100},
            "trace_ids": {"total": 251, "returned": 100},
            "services": {"total": 5, "returned": 5},
        }
        assert data["more"] == "--limit 0 returns every id of each kind"
        assert [len(data[k]) for k in ("thread_ids", "correlation_ids", "trace_ids")] == [100] * 3

    def test_ids_of_a_log_without_ids_is_exit_1_and_says_what_still_works(self):
        code, out, _ = llm("ids", "tests/fixtures/real_apache_clf.log")
        assert code == 1
        data = json.loads(out)
        assert data["total_entries"] == 500
        assert data["note"] == (
            "These entries have no ids: hierarchy, bottleneck, correlate and compare need ids; "
            "search, summarize and triage work without them"
        )

    def test_correlate_returns_the_first_5_entries(self):
        code, out, _ = llm("correlate", "t-auth-030", DEMO, "--type", "thread_id", "--limit", "5")
        assert code == 0
        data = json.loads(out)
        assert (data["trace"]["total_entries"], data["trace"]["returned"]) == (19, 5)
        assert data["trace"]["more"] == "5 of 19 returned; --limit 0 returns all"
        assert [e["sequence"] for e in data["timeline"]] == [1, 2, 3, 4, 5]
        # the verdict is over every entry, not the page
        assert data["trace"]["outcome"] == "error"
        assert data["error_point"]["sequence"] == 12


class TestEmptyWindow:
    def test_triage_last_1h_on_an_old_log_is_no_data_exit_1(self):
        code, out, _ = llm("triage", INCIDENT, "--last", "1h")
        assert code == 1
        data = json.loads(out)
        assert data["assessment"]["severity"] == "no_data"
        assert data["assessment"]["confidence"] == 0
        assert "healthy" not in data["assessment"]["summary"].replace("not a healthy", "")
        assert data["log_time_range"] == {
            "start": "2024-01-15T14:55:00.123Z",
            "end": "2024-01-15T14:55:08.567Z",
        }

    def test_triage_after_the_log_ends_names_the_window_and_the_log_range(self):
        code, out, _ = llm("triage", INCIDENT, "--after", FUTURE)
        assert code == 1
        assert json.loads(out) == {
            "assessment": {
                "severity": "no_data",
                "confidence": 0,
                "summary": (
                    "No entries between 2030-01-01T00:00:00Z and the end: the log runs from "
                    "2024-01-15T14:55:00.123Z to 2024-01-15T14:55:08.567Z. Nothing to assess; "
                    "this is not a healthy verdict"
                ),
            },
            "metrics": {"error_rate": 0, "error_count": 0, "total_entries": 0, "log_levels": {}},
            "suggested_actions": [
                {
                    "action": "triage_whole_log",
                    "reason": "The window holds no entry; assess the whole log",
                    "command": f"logler llm triage {INCIDENT}",
                }
            ],
            "window": {"start": FUTURE, "end": None},
            "log_time_range": {
                "start": "2024-01-15T14:55:00.123Z",
                "end": "2024-01-15T14:55:08.567Z",
            },
        }

    def test_search_of_an_empty_window_gives_the_window_and_the_log_range(self):
        code, out, _ = llm("search", INCIDENT, "--after", FUTURE)
        assert code == 1
        data = json.loads(out)
        assert data["summary"]["total_matches"] == 0
        assert data["window"] == {"start": "2030-01-01T00:00:00Z", "end": None}
        assert data["log_time_range"] == {
            "start": "2024-01-15T14:55:00.123Z",
            "end": "2024-01-15T14:55:08.567Z",
        }

    def test_search_with_no_match_inside_the_log_names_no_window(self):
        code, out, _ = llm("search", INCIDENT, "--query", "no such words here")
        assert code == 1
        assert sorted(json.loads(out)) == ["query", "results", "summary"]

    def test_summarize_of_an_empty_window_is_not_clean(self):
        code, out, _ = llm("summarize", INCIDENT, "--after", FUTURE)
        assert code == 1
        assert json.loads(out)["summary"] == (
            "No entries in the time window: the log runs from 2024-01-15T14:55:00.123Z "
            "to 2024-01-15T14:55:08.567Z"
        )

    def test_correlate_of_an_empty_window_is_no_data_not_success(self):
        code, out, _ = llm("correlate", "req-001", INCIDENT, "--after", FUTURE)
        assert code == 1
        assert json.loads(out)["trace"]["outcome"] == "no_data"

    def test_a_window_on_a_log_without_times_says_it_left_nothing_out(self):
        code, out, _ = llm("triage", "tests/fixtures/realistic_syslog.log", "--last", "1h")
        assert code == 0
        assert json.loads(out)["assessment"]["note"] == (
            "No entry has a time, so the time window cannot leave any entry out: these counts "
            "are of every entry"
        )


MAX_BYTES_COMMANDS = [
    ["search", DEMO, "--limit", "0"],
    ["ids", DEMO],
    ["triage", DEMO],
    ["summarize", DEMO, "--focus", "all"],
    ["correlate", "t-auth-030", DEMO, "--type", "thread_id"],
    ["hierarchy", "live-0001", DEMO],
    ["bottleneck", "live-0001", DEMO, "--threshold-ms", "0"],
    ["correlate-events", DEMO, "--trigger-level", "ERROR"],
    ["metrics", DEMO],
    ["templates", DEMO],
]


class TestMaxBytes:
    @pytest.mark.parametrize("args", MAX_BYTES_COMMANDS, ids=lambda a: a[0])
    @pytest.mark.parametrize("cap", [300, 1200])
    def test_the_output_is_at_most_the_cap_or_names_the_smallest_cap(self, args, cap):
        code, out, _ = llm(*args, "--max-bytes", str(cap))
        if code == 2:
            error = json.loads(out)["error"]
            prefix = f"--max-bytes {cap} is too small for any answer of this command: "
            assert error.startswith(prefix + "the smallest that works is --max-bytes ")
            smallest = int(error.rsplit(" ", 1)[1])
            assert smallest > cap
            code, out, _ = llm(*args, "--max-bytes", str(smallest))
            assert code in (0, 1)
            assert len(out.encode()) <= smallest
        else:
            assert code in (0, 1)
            assert len(out.encode()) <= cap

    def test_ids_500_was_64_kb_and_now_names_the_smallest_value(self):
        code, out, _ = llm("ids", DEMO, "--max-bytes", "500")
        assert code == 2
        assert json.loads(out) == {
            "error": "--max-bytes 500 is too small for any answer of this command: "
            "the smallest that works is --max-bytes 737",
            "code": 2,
        }
        code, out, _ = llm("ids", DEMO, "--max-bytes", "737")
        assert code == 0
        assert len(out.encode()) == 737

    def test_a_cut_search_says_there_is_more(self):
        code, out, _ = llm("search", INCIDENT, "--max-bytes", "600")
        assert code == 0
        assert len(out.encode()) == 578
        data = json.loads(out)
        assert data["summary"]["returned"] == 0
        assert data["summary"]["has_more"] is True
        assert data["summary"]["more"] == (
            "0 of 41 returned to fit --max-bytes; a larger --max-bytes returns more"
        )
        assert data["truncation"] == [{"path": "results", "returned": 0, "before_cut": 41}]

    def test_limit_0_with_max_bytes_pages_by_offset(self):
        code, out, _ = llm("search", DEMO, "--limit", "0", "--max-bytes", "3000")
        assert code == 0
        assert len(out.encode()) <= 3000
        data = json.loads(out)
        kept = data["summary"]["returned"]
        assert kept == len(data["results"]) == 8
        assert data["summary"]["more"] == (
            "8 of 2501 returned to fit --max-bytes; --offset 8 returns the ones after these"
        )
        code, out, _ = llm("search", DEMO, "--offset", "8", "--limit", "1")
        assert json.loads(out)["results"][0]["line_number"] == 9

    def test_max_bytes_1_is_a_json_error(self):
        code, out, _ = llm("triage", INCIDENT, "--max-bytes", "1")
        assert code == 2
        assert json.loads(out)["error"].startswith("--max-bytes 1 is too small")


FILE_ARGUMENT_COMMANDS = [
    ["correlate", "req-001", INCIDENT],
    ["hierarchy", "req-001", INCIDENT],
    ["bottleneck", "req-001", INCIDENT],
    ["export", "req-001", INCIDENT],
    ["compare", "req-001", "req-003", INCIDENT],
    ["sql", "SELECT count(*) AS n FROM logs", INCIDENT],
    ["correlate-events", INCIDENT, "--trigger-level", "FATAL"],
    ["format", "test", INCIDENT, "--regex", "(?P<message>.+)"],
]


class TestFiles:
    @pytest.mark.parametrize("args", FILE_ARGUMENT_COMMANDS, ids=lambda a: a[0])
    def test_files_may_be_plain_arguments(self, args):
        code, out, _ = llm(*args)
        assert code == 0
        assert "error" not in json.loads(out)

    @pytest.mark.parametrize(
        "args", [["correlate", "req-001"], ["compare", "req-001", "req-003"]], ids=str
    )
    def test_the_star_log_fallback_names_the_files_it_read(self, args, tmp_path):
        shutil.copy(ROOT / INCIDENT, tmp_path / "app.log")
        code, out, _ = llm(*args, cwd=tmp_path)
        assert code == 0
        assert json.loads(out)["files"] == ["app.log"]

    def test_no_files_and_no_star_log_says_so(self, tmp_path):
        code, out, _ = llm("hierarchy", "req-001", cwd=tmp_path)
        assert code == 2
        assert json.loads(out) == {
            "error": "No FILES given and no *.log in the current folder",
            "code": 2,
        }


class TestUsageErrors:
    # The first part of each message is click's own text, whose wording differs between
    # click releases ("No such option: --bogus" in 8.3, "No such option '--bogus'." in 8.5),
    # so these assert what logler adds: exit 2, the JSON object, the word that was wrong,
    # and the help hint for the command that failed.
    @pytest.mark.parametrize(
        "args,wrong,command",
        [
            (["search", INCIDENT, "--bogus"], "--bogus", "llm search"),
            (["hierarchy"], "IDENTIFIER", "llm hierarchy"),
            (["nosuch"], "nosuch", "llm"),
            (["search", INCIDENT, "--limit", "-1"], "--limit", "llm search"),
            # hierarchy and bottleneck build the whole trace's tree, which a time cut would
            # leave with children and no parents: they take no window rather than ignore one.
            *[
                ([cmd, "worker-2", INCIDENT, flag, value], flag, f"llm {cmd}")
                for cmd in ("hierarchy", "bottleneck")
                for flag, value in (
                    ("--last", "1h"),
                    ("--after", "2099-01-01"),
                    ("--before", "2000-01-01"),
                )
            ],
        ],
        ids=[
            "flag",
            "argument",
            "command",
            "value",
            *[
                f"{cmd}{flag}"
                for cmd in ("hierarchy", "bottleneck")
                for flag in ("--last", "--after", "--before")
            ],
        ],
    )
    def test_a_usage_error_is_the_json_error_object(self, args, wrong, command):
        code, out, err = llm(*args)
        assert code == 2
        data = json.loads(out)
        assert sorted(data) == ["code", "error"]
        assert data["code"] == 2
        assert wrong in data["error"]
        assert data["error"].endswith(f" {command} --help` for its arguments)")
        assert "Usage:" not in err

    def test_emit_gives_it_on_stderr(self):
        code, out, err = llm("emit", INCIDENT, "--bogus")
        assert (code, out) == (2, "")
        error = json.loads(err)["error"]
        assert "--bogus" in error
        assert error.endswith(" llm emit --help` for its arguments)")


class TestTriageSuggestions:
    def test_suggested_commands_run_as_written(self):
        code, out, _ = llm("triage", INCIDENT)
        assert code == 0
        actions = json.loads(out)["suggested_actions"]
        assert [a["command"] for a in actions] == [
            f"logler llm summarize {INCIDENT} --focus errors",
            f"logler llm search {INCIDENT} --level ERROR,FATAL --limit 20",
        ]
        for action in actions:
            words = shlex.split(action["command"])
            assert words[:2] == ["logler", "llm"]
            code, out, _ = llm(*words[2:])
            assert code == 0
            assert len(out.encode()) < 20000
        code, out, _ = llm(*shlex.split(actions[1]["command"])[2:])
        assert json.loads(out)["summary"]["total_matches"] == 15
