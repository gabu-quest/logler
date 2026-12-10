"""``correlate-events`` and ``correlation run`` answer with 10 clusters of 10 entries each.

``--limit`` (default 10, 0 for all) and ``--entries`` (default 10, 0 for all) shape the
answer; ``entry_count`` stays the cluster's real size, ``entries_returned`` is what it
lists, and ``more_entries`` is there while any cluster lists fewer than it has. The
library functions still return every entry. Sizes are measured by running the commands.

Sample: ``examples/logs/live_follow_demo.log``, 239 ERROR entries, 193 trigger clusters.
"""

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from logler.llm_cli import llm
from logler.llm_cli._correlation import _pick_entries

ROOT = Path(__file__).parent.parent
DEMO = "examples/logs/live_follow_demo.log"


def run_llm(*args: str, cwd: Path = ROOT) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-m", "logler.cli", "llm", *args],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(cwd),
    )
    return result.returncode, result.stdout


def entry_at(second: float, line: int) -> dict:
    return {"timestamp": f"2024-01-15T10:00:{second:06.3f}Z", "line_number": line}


class TestPickEntries:
    def test_the_nearest_in_time_order_a_tie_goes_to_the_earlier(self):
        entries = [entry_at(s, i) for i, s in enumerate([6, 8, 9, 10, 11, 12, 14], 1)]
        picked = _pick_entries(entries, "2024-01-15T10:00:10Z", 4)
        assert [e["line_number"] for e in picked] == [2, 3, 4, 5]  # 8, 9, 10, 11; not 12

    def test_the_input_order_does_not_matter(self):
        entries = [entry_at(s, i) for i, s in enumerate([14, 12, 11, 10, 9, 8, 6], 1)]
        picked = _pick_entries(entries, "2024-01-15T10:00:10Z", 4)
        assert [e["line_number"] for e in picked] == [6, 5, 4, 3]  # 8, 9, 10, 11

    def test_no_anchor_keeps_the_first_in_time_order(self):
        entries = [entry_at(s, i) for i, s in enumerate([14, 12, 11, 10, 9], 1)]
        assert [e["line_number"] for e in _pick_entries(entries, None, 3)] == [5, 4, 3]

    def test_an_entry_with_no_time_is_the_farthest_and_the_last(self):
        timed = [entry_at(s, i) for i, s in enumerate([9, 10, 11], 1)]
        entries = [{"line_number": 99}, *timed]
        anchor = "2024-01-15T10:00:10Z"
        assert [e["line_number"] for e in _pick_entries(entries, anchor, 2)] == [1, 2]
        assert [e["line_number"] for e in _pick_entries(entries, anchor, 4)] == [1, 2, 3, 99]
        assert [e["line_number"] for e in _pick_entries(entries, None, 4)] == [1, 2, 3, 99]

    def test_zero_keeps_every_entry_as_given(self):
        entries = [{"line_number": 3}, entry_at(5, 1), entry_at(1, 2)]
        assert _pick_entries(entries, "2024-01-15T10:00:10Z", 0) is entries


class TestCorrelateEventsDefaults:
    def test_a_bare_trigger_run_is_10_clusters_of_10_entries(self):
        code, out = run_llm("correlate-events", DEMO, "--trigger-level", "ERROR")
        assert code == 0
        assert len(out.encode()) == 17551  # it was 987 995 bytes
        data = json.loads(out)
        assert (data["total_clusters"], data["returned"], len(data["clusters"])) == (193, 10, 10)
        assert [c["entries_returned"] for c in data["clusters"]] == [10] * 10
        assert [len(c["entries"]) for c in data["clusters"]] == [10] * 10
        assert [c["entry_count"] for c in data["clusters"]] == [
            61, 67, 67, 67, 67, 67, 67, 67, 67, 67
        ]  # fmt: skip
        assert data["more"] == "10 of 193 returned; --limit 0 returns all"
        assert data["more_entries"] == (
            "some clusters list fewer entries than they have (see entry_count); "
            "--entries 0 returns every entry"
        )

    def test_entry_counts_of_all_clusters_are_as_before(self):
        code, out = run_llm("correlate-events", DEMO, "--trigger-level", "ERROR", "--limit", "0")
        assert code == 0
        data = json.loads(out)
        assert data["returned"] == 193
        counts = [c["entry_count"] for c in data["clusters"]]
        assert (min(counts), max(counts)) == (36, 67)
        assert sum(counts) == 12873
        assert {c["entries_returned"] for c in data["clusters"]} == {10}
        assert "more" not in data

    def test_entries_0_lists_every_entry_and_has_no_more_entries(self):
        code, out = run_llm("correlate-events", DEMO, "--trigger-level", "ERROR", "--entries", "0")
        assert code == 0
        data = json.loads(out)
        assert data["returned"] == 10
        for cluster in data["clusters"]:
            assert cluster["entries_returned"] == cluster["entry_count"] == len(cluster["entries"])
        assert "more_entries" not in data

    def test_limit_0_entries_0_is_all_193_clusters_with_every_entry(self):
        code, out = run_llm(
            "correlate-events", DEMO, "--trigger-level", "ERROR", "--limit", "0", "--entries", "0"
        )
        assert code == 0
        assert len(out.encode()) == 1909876
        data = json.loads(out)
        assert (data["total_clusters"], data["returned"], len(data["clusters"])) == (193, 193, 193)
        for cluster in data["clusters"]:
            assert cluster["entries_returned"] == cluster["entry_count"] == len(cluster["entries"])
        assert "more" not in data
        assert "more_entries" not in data

    def test_the_anchor_timestamp_mode_is_one_cluster_of_the_10_nearest(self):
        anchor = "2025-12-04T02:43:00Z"
        code, out = run_llm("correlate-events", DEMO, "--anchor-timestamp", anchor)
        assert code == 0
        assert len(out.encode()) == 1893
        data = json.loads(out)
        assert (data["total_clusters"], data["returned"], len(data["clusters"])) == (1, 1, 1)
        cluster = data["clusters"][0]
        assert (cluster["entry_count"], cluster["entries_returned"]) == (67, 10)
        lines = [e["line_number"] for e in cluster["entries"]]
        assert lines == sorted(lines)
        assert "more" not in data
        assert "more_entries" in data

    def test_the_ten_listed_are_the_nearest_to_the_anchor(self):
        anchor = "2025-12-04T02:43:00Z"
        _, out = run_llm("correlate-events", DEMO, "--anchor-timestamp", anchor, "--entries", "0")
        full = json.loads(out)["clusters"][0]["entries"]
        _, out = run_llm("correlate-events", DEMO, "--anchor-timestamp", anchor)
        listed = json.loads(out)["clusters"][0]["entries"]
        distance = {e["line_number"]: abs(_secs(e["timestamp"]) - _secs(anchor)) for e in full}
        expected = sorted(
            sorted(full, key=lambda e: (distance[e["line_number"]], e["line_number"]))[:10],
            key=lambda e: e["line_number"],
        )
        assert listed == expected


def _secs(text: str) -> float:
    from logler.parser import to_utc

    return to_utc(text).timestamp()


class TestNearestOnASmallLog:
    def test_the_kept_lines_are_the_nearest_in_time_order_with_a_tie(self, tmp_path):
        log = tmp_path / "app.log"
        lines = [
            "2024-01-15T10:00:06Z INFO six",
            "2024-01-15T10:00:08Z INFO eight",
            "2024-01-15T10:00:09Z INFO nine",
            "2024-01-15T10:00:10Z ERROR ten boom",
            "2024-01-15T10:00:11Z INFO eleven",
            "2024-01-15T10:00:12Z INFO twelve",
            "2024-01-15T10:00:14Z INFO fourteen",
        ]
        log.write_text("\n".join(lines) + "\n")
        code, out = run_llm(
            "correlate-events", str(log), "--trigger-level", "ERROR", "--entries", "4"
        )
        assert code == 0
        data = json.loads(out)
        cluster = data["clusters"][0]
        assert cluster["entry_count"] == 7
        assert cluster["entries_returned"] == 4
        # 9, 10 and 11 are nearest; 8 and 12 tie at 2 s and the earlier one stays
        assert [e["message"].split()[-1] for e in cluster["entries"]] == [
            "eight", "nine", "boom", "eleven"
        ]  # fmt: skip
        assert "more_entries" in data


class TestMaxBytesAfterTheNewKeys:
    @pytest.mark.parametrize(
        "args",
        [
            ["--trigger-level", "ERROR", "--limit", "0", "--entries", "0"],
            ["--trigger-level", "ERROR", "--limit", "1", "--entries", "0"],
            ["--trigger-level", "ERROR"],
        ],
        ids=["all", "one-cluster-all-entries", "default"],
    )
    @pytest.mark.parametrize("cap", [2500, 9000])
    def test_the_cap_holds_and_entries_returned_is_the_listed_length(self, args, cap):
        code, out = run_llm("correlate-events", DEMO, *args, "--max-bytes", str(cap))
        assert code == 0
        assert len(out.encode()) <= cap
        data = json.loads(out)
        assert data["truncated"] is True
        assert data["returned"] == len(data["clusters"])
        for cluster in data["clusters"]:
            assert cluster["entries_returned"] == len(cluster["entries"])
        short = any(c["entries_returned"] < c["entry_count"] for c in data["clusters"])
        assert ("more_entries" in data) is short

    def test_a_cap_below_one_whole_cluster_drops_it_rather_than_cutting_its_entries(self):
        # _apply_max_bytes cuts the largest list, the clusters, first and to what fits
        code, out = run_llm(
            "correlate-events", DEMO, "--trigger-level", "ERROR", "--limit", "1", "--entries", "0",
            "--max-bytes", "3000",
        )  # fmt: skip
        assert code == 0
        data = json.loads(out)
        assert [t["path"] for t in data["truncation"]] == ["clusters"]
        assert (data["returned"], data["clusters"]) == (0, [])
        assert "more_entries" not in data

    def test_more_entries_is_put_right_for_the_clusters_left(self, capsys):
        from logler.llm_cli._correlation import _clusters_answer

        def cluster(count, listed):
            return {
                "entry_count": count,
                "entries_returned": listed,
                "entries": [{"message": "m" * 40}] * listed,
            }

        clusters = [cluster(3, 3), cluster(12, 2)]
        _clusters_answer({}, clusters, 2, False, None)
        full = json.loads(capsys.readouterr().out)
        assert full["returned"] == 2 and "more_entries" in full

        _clusters_answer({}, clusters, 2, False, 500)
        cut = json.loads(capsys.readouterr().out)
        assert (cut["returned"], len(cut["clusters"])) == (1, 1)
        assert cut["clusters"][0]["entries_returned"] == 3
        assert "more_entries" not in cut  # the short cluster is the one that was cut
        assert (
            cut["more"] == "1 of 2 returned to fit --max-bytes; a larger --max-bytes returns more"
        )


@pytest.fixture
def rules_dir(tmp_path: Path) -> Path:
    config_dir = tmp_path / ".logler"
    config_dir.mkdir()
    (config_dir / "correlations.yaml").write_text(
        textwrap.dedent(
            """\
            correlations:
              batch-tracking:
                description: "Link MES batch IDs to PLC lot numbers"
                rules:
                  - type: field_match
                    source:
                      file_pattern: "mes_*.log"
                      field: batch_id
                    target:
                      file_pattern: "plc_*.log"
                      field: lot_number
              pressure-alarm:
                description: "Pressure drops"
                rules:
                  - type: temporal
                    anchor:
                      file_pattern: "sensor_*.log"
                      field: pressure
                      condition: "< 2.0"
                    window: "5s"
            """
        )
    )
    return tmp_path


def _invoke_run(tmp_path: Path, mock_entries: dict, *extra: str):
    def mock_search(files, **kwargs):
        return {"results": [{"entry": e} for e in mock_entries.get(files[0], [])]}

    for name in mock_entries:
        Path(name).write_text("x\n")

    with patch("logler.investigate.search", side_effect=mock_search):
        return CliRunner().invoke(
            llm,
            [
                "correlation", "run", *[a for f in mock_entries for a in ("-f", f)],
                "--config-dir", str(tmp_path), *extra,
            ],
        )  # fmt: skip


class TestCorrelationRunDefaults:
    def _batches(self, tmp_path: Path) -> dict:
        mes, plc = str(tmp_path / "mes_a.log"), str(tmp_path / "plc_a.log")
        entries: dict = {mes: [], plc: []}
        for batch in range(12):
            for k in range(7):  # 14 entries in each of 12 clusters; listed out of time order
                entries[mes].append(
                    {
                        "file": mes,
                        "line_number": batch * 100 + k,
                        "timestamp": f"2024-01-15T10:{batch:02d}:{30 - k:02d}Z",
                        "fields": {"batch_id": f"B-{batch:02d}"},
                    }
                )
                entries[plc].append(
                    {
                        "file": plc,
                        "line_number": batch * 100 + k,
                        "timestamp": f"2024-01-15T10:{batch:02d}:{40 + k:02d}Z",
                        "fields": {"lot_number": f"B-{batch:02d}"},
                    }
                )
        return entries

    def test_field_match_clusters_default_to_10_of_10_first_in_time_order(
        self, tmp_path, rules_dir
    ):
        result = _invoke_run(rules_dir, self._batches(rules_dir), "--rule", "batch-tracking")
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert (data["total_clusters"], data["returned"], len(data["clusters"])) == (12, 10, 10)
        assert data["more"] == "10 of 12 returned; --limit 0 returns all"
        assert "more_entries" in data
        for cluster in data["clusters"]:
            assert (cluster["entry_count"], cluster["entries_returned"]) == (14, 10)
            times = [e["timestamp"] for e in cluster["entries"]]
            assert times == sorted(times)
            assert len(cluster["entries"]) == 10
        # no anchor: the 10 earliest of 14 (the 7 mes lines 30..24 s, then the first 3 plc)
        first = data["clusters"][0]["entries"]
        assert [e["timestamp"][-3:-1] for e in first] == [
            "24", "25", "26", "27", "28", "29", "30", "40", "41", "42"
        ]  # fmt: skip

    def test_limit_0_entries_0_lists_everything(self, tmp_path, rules_dir):
        result = _invoke_run(
            rules_dir, self._batches(rules_dir), "--rule", "batch-tracking",
            "--limit", "0", "--entries", "0",
        )  # fmt: skip
        data = json.loads(result.output)
        assert data["returned"] == 12
        assert [len(c["entries"]) for c in data["clusters"]] == [14] * 12
        assert "more" not in data
        assert "more_entries" not in data

    def test_a_temporal_cluster_keeps_the_entries_nearest_its_anchor(self, tmp_path, rules_dir):
        sensor = str(tmp_path / "sensor_a.log")
        seconds = [3, 5, 7, 8, 9, 10, 11, 12, 13, 15, 17, 20]
        rows = [
            {
                "file": sensor,
                "line_number": i,
                "timestamp": f"2024-01-15T10:00:{s:02d}Z",
                "fields": {"pressure": 1.0 if s == 10 else 3.0},
            }
            for i, s in enumerate(seconds, 1)
        ]
        result = _invoke_run(
            rules_dir, {sensor: rows}, "--rule", "pressure-alarm", "--entries", "5"
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        cluster = data["clusters"][0]
        assert cluster["anchor_timestamp"].startswith("2024-01-15T10:00:10")
        assert (cluster["entry_count"], cluster["entries_returned"]) == (9, 5)
        # window 5..15 s holds 9 entries; 9, 10, 11 then 8 and 12 (1 s and 2 s away)
        assert [e["line_number"] for e in cluster["entries"]] == [4, 5, 6, 7, 8]
        assert "more_entries" in data
