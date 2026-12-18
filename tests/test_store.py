import pytest

from redaction_gateway.store import Store, _percentile


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "g.db"))
    s.start_call("c1")
    return s


def utterance(store, lag, tags=None, call="c1"):
    store.add_event(call, "utterance", {"lag_ms": lag, "tags": tags or {}})


def test_percentiles_pick_ranks_not_averages():
    values = list(range(1, 101))
    assert (_percentile(values, 50), _percentile(values, 95), _percentile(values, 100)) == (51, 95, 100)
    assert _percentile([7], 95) == 7
    assert _percentile([3, 1, 2], 50) == 2  # input need not be sorted


def test_lag_stats_ignore_calls_without_lag_and_empty_logs(store):
    assert store.lag_stats() == {"utterances": 0}
    utterance(store, None)  # not a real-time caller
    assert store.lag_stats() == {"utterances": 0}
    for lag in (100, 200, 300, 400, 5000):
        utterance(store, lag)
    stats = store.lag_stats()
    assert stats["utterances"] == 5 and stats["p50_ms"] == 300 and stats["max_ms"] == 5000


def test_a_call_collects_counts_and_events_in_order(store):
    utterance(store, 10, {"name": 1, "ssn": 2})
    utterance(store, 20, {"phi": 1})
    store.add_event("c1", "trip", {"reason": "stall"})
    store.end_call("c1", "blocked", "stall", 1234)
    call = store.call("c1")
    assert (call["status"], call["reason"], call["utterances"], call["redactions"]) == ("blocked", "stall", 2, 4)
    assert [e["kind"] for e in call["events"]] == ["utterance", "utterance", "trip"]
    assert store.call("nope") is None


def test_calls_are_listed_newest_first(store):
    store.start_call("c2")
    assert [c["id"] for c in store.calls(10)] == ["c2", "c1"]
    assert len(store.calls(1)) == 1


def test_a_file_log_uses_wal_and_the_dump_includes_recent_events(store):
    assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    utterance(store, 1, {"name": 1})
    assert "utterance" in store.dump()  # recent rows may still sit in the WAL file, so tests read through SQL
