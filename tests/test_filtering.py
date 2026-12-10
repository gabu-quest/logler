"""
Tests for filtering capabilities: multi-level, exclude-level, exclude-query,
tail, service filter, multi-value IDs, field projection, max-bytes.

Fixture: filtering_log_file
- 200 entries total
- 4 levels: INFO (50), DEBUG (50), WARN (50), ERROR (50)
- 2 services: svc-alpha (100), svc-beta (100)
- 4 threads: worker-0 through worker-3 (50 each)
- 10 correlations: corr-0 through corr-9 (20 each)
- Messages include "health" for entries divisible by 10 (20 entries total)

Entry i:
  level    = [INFO, DEBUG, WARN, ERROR][i % 4]
  thread   = worker-{i % 4}
  service  = svc-alpha if i < 100 else svc-beta
  corr     = corr-{i % 10}
  message  = "health check ok" if i % 10 == 0 else "Processing task {i}"
  timestamp = 2024-01-15T10:{mm}:{ss}Z  (incrementing)
"""

import json
import tempfile
from pathlib import Path
from typing import ClassVar

import pytest

try:
    from logler.investigate import RUST_AVAILABLE, search
except ImportError as e:
    if "logler_rs" in str(e):
        RUST_AVAILABLE = False
    else:
        raise

pytestmark = pytest.mark.skipif(not RUST_AVAILABLE, reason="Rust backend required")


@pytest.fixture
def filtering_log_file():
    """200 entries across 2 services, 4 levels, 4 threads, 10 correlations."""
    levels = ["INFO", "DEBUG", "WARN", "ERROR"]
    threads = ["worker-0", "worker-1", "worker-2", "worker-3"]

    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".log") as f:
        for i in range(200):
            mm = i // 60
            ss = i % 60
            msg = "health check ok" if i % 10 == 0 else f"Processing task {i}"
            entry = json.dumps(
                {
                    "timestamp": f"2024-01-15T10:{mm:02d}:{ss:02d}Z",
                    "level": levels[i % 4],
                    "message": msg,
                    "thread_id": threads[i % 4],
                    "correlation_id": f"corr-{i % 10}",
                    "service_name": "svc-alpha" if i < 100 else "svc-beta",
                }
            )
            f.write(entry + "\n")
        temp_path = f.name

    yield temp_path
    Path(temp_path).unlink()


class TestMultiLevelFilter:
    """Multi-level comma-separated filtering."""

    @pytest.mark.parametrize(
        "levels,expected",
        [
            ("ERROR,WARN", 100),
            ("INFO", 50),
            ("ERROR,WARN,INFO", 150),
            ("DEBUG", 50),
        ],
        ids=["error_warn_100", "info_50", "three_levels_150", "debug_50"],
    )
    def test_multi_level(self, filtering_log_file, levels, expected):
        result = search(files=[filtering_log_file], level=levels, limit=200)
        assert result["total_matches"] == expected
        assert len(result["results"]) == expected

        allowed = {lvl.strip().upper() for lvl in levels.split(",")}
        for item in result["results"]:
            entry = item["entry"]
            assert entry["level"] in allowed


class TestExcludeLevel:
    """Exclude levels from results."""

    @pytest.mark.parametrize(
        "exclude,expected",
        [
            ("DEBUG", 150),
            ("DEBUG,INFO", 100),
            ("ERROR", 150),
        ],
        ids=["no_debug_150", "no_debug_info_100", "no_error_150"],
    )
    def test_exclude(self, filtering_log_file, exclude, expected):
        result = search(files=[filtering_log_file], exclude_level=exclude, limit=200)
        assert result["total_matches"] == expected

        excluded = {lvl.strip().upper() for lvl in exclude.split(",")}
        for item in result["results"]:
            entry = item["entry"]
            assert entry["level"] not in excluded


class TestExcludeQuery:
    """Exclude entries matching a regex pattern."""

    def test_exclude_health_checks(self, filtering_log_file):
        # 20 out of 200 entries have "health check ok"
        result_all = search(files=[filtering_log_file], limit=200)
        result_no_health = search(files=[filtering_log_file], exclude_query="health", limit=200)
        assert result_all["total_matches"] == 200
        assert result_no_health["total_matches"] == 180

        for item in result_no_health["results"]:
            entry = item["entry"]
            assert "health" not in entry["message"].lower()


class TestTail:
    """Tail returns last N entries by timestamp."""

    def test_tail_returns_last_n(self, filtering_log_file):
        result = search(files=[filtering_log_file], tail=10)
        assert len(result["results"]) == 10
        assert result["total_matches"] == 200

        # Verify they are the LAST 10 by timestamp value
        timestamps = [item["entry"]["timestamp"] for item in result["results"]]
        assert timestamps == sorted(timestamps)
        # Entries 190-199: mm=3, ss=10..19 → timestamps 10:03:10Z through 10:03:19Z
        assert timestamps[0] == "2024-01-15T10:03:10Z"
        assert timestamps[-1] == "2024-01-15T10:03:19Z"

    def test_tail_wins_over_limit(self, filtering_log_file):
        """When both tail and limit are set, tail wins."""
        result = search(files=[filtering_log_file], tail=5, limit=3)
        assert len(result["results"]) == 5
        assert result["total_matches"] == 200

    def test_tail_with_level_filter(self, filtering_log_file):
        result = search(files=[filtering_log_file], level="ERROR", tail=5)
        assert len(result["results"]) == 5
        assert result["total_matches"] == 50

        for item in result["results"]:
            entry = item["entry"]
            assert entry["level"] == "ERROR"


class TestServiceFilter:
    """Filter by service name."""

    def test_single_service(self, filtering_log_file):
        result = search(files=[filtering_log_file], service_name="svc-alpha", limit=200)
        assert result["total_matches"] == 100
        assert len(result["results"]) == 100

        for item in result["results"]:
            entry = item["entry"]
            assert entry["service_name"] == "svc-alpha"

    def test_other_service(self, filtering_log_file):
        result = search(files=[filtering_log_file], service_name="svc-beta", limit=200)
        assert result["total_matches"] == 100


class TestMultiValueIds:
    """Multi-value comma-separated thread/correlation/trace IDs."""

    def test_two_threads(self, filtering_log_file):
        result = search(
            files=[filtering_log_file],
            thread_id="worker-0,worker-1",
            limit=200,
        )
        assert result["total_matches"] == 100

        allowed_threads = {"worker-0", "worker-1"}
        for item in result["results"]:
            entry = item["entry"]
            assert entry["thread_id"] in allowed_threads

    def test_two_correlations(self, filtering_log_file):
        result = search(
            files=[filtering_log_file],
            correlation_id="corr-0,corr-1",
            limit=200,
        )
        assert result["total_matches"] == 40

        allowed = {"corr-0", "corr-1"}
        for item in result["results"]:
            entry = item["entry"]
            assert entry["correlation_id"] in allowed


class TestFieldProjection:
    """Fields parameter limits output keys."""

    def test_fields_limits_output(self, filtering_log_file):
        result = search(
            files=[filtering_log_file],
            level="ERROR",
            limit=5,
            fields=["timestamp", "level", "message"],
        )
        assert len(result["results"]) == 5

        for item in result["results"]:
            entry = item["entry"]
            # Should have EXACTLY the requested fields — no more, no less
            assert set(entry.keys()) == {"timestamp", "level", "message"}

    def test_fields_nonexistent_field(self, filtering_log_file):
        """Requesting a nonexistent field returns only the fields that exist."""
        result = search(
            files=[filtering_log_file],
            limit=3,
            fields=["timestamp", "nonexistent_xyz"],
        )
        assert len(result["results"]) == 3
        for item in result["results"]:
            entry = item["entry"]
            assert set(entry.keys()) == {"timestamp"}


class TestMaxBytes:
    """The byte cap: the printed JSON, its closing newline included, is at most the cap."""

    def test_truncates_when_over_budget(self, filtering_log_file):
        from logler.llm_cli import _apply_max_bytes

        data = {
            "results": [{"entry": {"message": f"msg {i}"}} for i in range(100)],
            "total_matches": 100,
        }
        assert len(json.dumps(data).encode("utf-8")) + 1 == 3426

        truncated = _apply_max_bytes(data, 2000)
        assert truncated["truncated"] is True
        assert truncated["truncation"] == [{"path": "results", "returned": 55, "before_cut": 100}]
        assert truncated["results"] == data["results"][:55]
        assert len(json.dumps(truncated).encode("utf-8")) + 1 == 1987

    def test_no_truncation_when_under(self, filtering_log_file):
        from logler.llm_cli import _apply_max_bytes

        data = {
            "results": [{"entry": {"message": "short"}}],
            "total_matches": 1,
        }
        result = _apply_max_bytes(data, 100000)
        # Should return data unchanged — same structure, same content
        assert result["results"] == [{"entry": {"message": "short"}}]
        assert result["total_matches"] == 1
        assert "truncated" not in result

    def test_max_bytes_exactly_at_limit(self, filtering_log_file):
        """The text and its newline exactly at the cap is not cut; one byte less is."""
        from logler.llm_cli import _apply_max_bytes

        data = {
            "results": [{"entry": {"message": "short"}}] * 3,
            "total_matches": 3,
        }
        printed = len(json.dumps(data, default=str).encode("utf-8")) + 1
        result = _apply_max_bytes(data, printed)
        assert "truncated" not in result
        assert result["results"] == data["results"]
        assert _apply_max_bytes(data, printed - 1)["truncation"] == [
            {"path": "results", "returned": 0, "before_cut": 3}
        ]

    def test_max_bytes_too_small_is_an_error_naming_the_smallest(self, filtering_log_file, capsys):
        """A cap no answer fits is the user's error (exit 2), naming the smallest that works."""
        from logler.llm_cli import _apply_max_bytes

        data = {
            "results": [{"entry": {"message": f"msg {i}"}} for i in range(10)],
            "total_matches": 10,
        }
        with pytest.raises(SystemExit) as exc:
            _apply_max_bytes(data, 10)
        assert exc.value.code == 2
        assert json.loads(capsys.readouterr().out) == {
            "error": "--max-bytes 10 is too small for any answer of this command: "
            "the smallest that works is --max-bytes 126",
            "code": 2,
        }
        smallest = _apply_max_bytes(data, 126)
        assert smallest["results"] == []
        assert len(json.dumps(smallest).encode("utf-8")) + 1 == 126


class TestCombinedFilters:
    """Test combining multiple filters."""

    def test_level_and_service(self, filtering_log_file):
        result = search(
            files=[filtering_log_file],
            level="ERROR",
            service_name="svc-alpha",
            limit=200,
        )
        # svc-alpha has entries 0-99, ERROR at indices 3,7,11,...99 = 25 entries
        assert result["total_matches"] == 25

        for item in result["results"]:
            entry = item["entry"]
            assert entry["level"] == "ERROR"
            assert entry["service_name"] == "svc-alpha"

    def test_exclude_level_and_tail(self, filtering_log_file):
        result = search(
            files=[filtering_log_file],
            exclude_level="DEBUG,INFO",
            tail=5,
        )
        assert len(result["results"]) == 5
        assert result["total_matches"] == 100  # WARN + ERROR = 100

        for item in result["results"]:
            entry = item["entry"]
            assert entry["level"] in ("WARN", "ERROR")

    def test_all_filters_combined(self, filtering_log_file):
        """Kitchen-sink: multiple filters compose correctly."""
        result = search(
            files=[filtering_log_file],
            level="ERROR,WARN",
            service_name="svc-alpha",
            thread_id="worker-2,worker-3",
            exclude_query="health",
            tail=5,
            fields=["timestamp", "level", "message", "service_name"],
        )
        # svc-alpha: entries 0-99
        # WARN|ERROR: i%4 in {2,3}, same indices as worker-2|worker-3
        # Within svc-alpha: entries 2,3,6,7,...,98,99 = 50 entries
        # Exclude "health": i%10==0 and i%4 in {2,3} → 10,30,50,70,90 = 5 entries
        # 50 - 5 = 45
        assert result["total_matches"] == 45
        assert len(result["results"]) == 5

        for item in result["results"]:
            entry = item["entry"]
            assert entry["level"] in ("WARN", "ERROR")
            assert set(entry.keys()) == {"timestamp", "level", "message", "service_name"}
            assert "health" not in entry["message"].lower()


class TestOneFilterBuilder:
    """``search`` and ``Investigator.search`` send the engine the same filter dict."""

    ARGS: ClassVar[dict[str, str]] = dict(
        level="ERROR,warn,crit",
        exclude_level="debug",
        exclude_query="health",
        thread_id="a, ,b",
        correlation_id=" a ",
        trace_id="",
        service_name="x,y",
        time_start="2024-01-15T10:00:00Z",
        time_end="2024-01-15T10:01:00Z",
    )

    @staticmethod
    def _sent_filters(monkeypatch, door, **kwargs):
        import logler._search_core as core

        class Stub:
            def search(self, payload):
                self.payload = json.loads(payload)
                return json.dumps({"results": []})

        stub = Stub()
        monkeypatch.setattr(core, "_investigator_for", lambda *a, **k: stub)
        door(stub, **kwargs)
        return stub.payload["filters"]

    @staticmethod
    def _function_door(stub, **kwargs):
        search(files=["x.log"], **kwargs)

    @staticmethod
    def _method_door(stub, **kwargs):
        from logler.investigate import Investigator

        inv = Investigator()
        inv._investigator = stub
        inv.search(**kwargs)

    @pytest.mark.parametrize(
        "kwargs,expected",
        [
            (
                ARGS,
                {
                    "levels": ["Error", "Warn", "Fatal"],
                    "exclude_levels": ["Debug"],
                    "exclude_pattern": "health",
                    "thread_ids": ["a", "b"],
                    "correlation_id": "a",
                    "service_names": ["x", "y"],
                    "time_range": {
                        "start": "2024-01-15T10:00:00Z",
                        "end": "2024-01-15T10:01:00Z",
                    },
                },
            ),
            ({"thread_id": "a, ,b"}, {"thread_ids": ["a", "b"]}),
            ({"thread_id": " a "}, {"thread_id": "a"}),
            ({"thread_id": ""}, {}),
            ({"trace_id": " , "}, {}),
        ],
        ids=["all", "gap", "padded", "empty", "only-commas"],
    )
    def test_both_doors_send_the_same_dict(self, monkeypatch, kwargs, expected):
        base = {"levels": [], "exclude_levels": []}
        for door in (self._function_door, self._method_door):
            assert self._sent_filters(monkeypatch, door, **kwargs) == {**base, **expected}

    @pytest.mark.parametrize("door", ["_function_door", "_method_door"])
    def test_unknown_level_word_raises_value_error(self, monkeypatch, door):
        with pytest.raises(ValueError, match="Unknown log level: nonsense"):
            self._sent_filters(monkeypatch, getattr(self, door), level="ERROR,nonsense")
