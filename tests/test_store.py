"""The ledger and the versioned records (STACK 4.1, 4.2)."""

from datetime import timedelta

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pallas.model import Op, PallasError
from tests.conftest import T0, TEST_DSN, Clock, agent, fresh_store


def day(n: int):
    return T0 + timedelta(days=n)


def write(store, *ops: Op):
    with store.transaction() as tx:
        return tx.append("test", agent("t"), "test", ops=list(ops))


def put(id: str, value, start=None, end=None, kind="thing") -> Op:
    return Op(op="put", kind=kind, id=id, data={"v": value}, start=start, end=end)


def end(id: str, start=None, kind="thing") -> Op:
    return Op(op="end", kind=kind, id=id, start=start)


def get(store, id: str, **when):
    with store.reader() as r:
        found = r.get("thing", id, **when)
    return found and found["v"]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger SET principal = 'someone else'",
        "DELETE FROM ledger",
        "TRUNCATE ledger CASCADE",
    ],
)
def test_the_ledger_cannot_be_rewritten(store, statement):
    write(store, put("a", 1))
    with psycopg.connect(TEST_DSN) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE record SET data = '{}'",
        "UPDATE record SET effective = tstzrange(NULL, NULL)",
        "UPDATE record SET recorded = tstzrange(now() - interval '1 day', NULL)",
    ],
)
def test_a_version_is_never_edited(store, statement):
    write(store, put("a", 1))
    with psycopg.connect(TEST_DSN) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="never edited"):
            conn.execute(statement)


def test_a_closed_version_cannot_be_reopened_or_closed_again(store):
    write(store, put("a", 1))
    write(store, put("a", 2))
    with psycopg.connect(TEST_DSN) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="never edited"):
            conn.execute("UPDATE record SET recorded = tstzrange(lower(recorded), now())")


def test_a_later_value_replaces_an_earlier_one_and_both_can_be_read(store):
    first = write(store, put("a", 1))
    second = write(store, put("a", 2))
    assert get(store, "a") == 2
    assert get(store, "a", known_at=first.recorded_at) == 1
    assert get(store, "a", known_at=second.recorded_at) == 2
    assert get(store, "a", known_at=first.recorded_at - timedelta(seconds=1)) is None


def test_a_value_can_apply_from_a_future_date(store):
    write(store, put("a", 1))
    write(store, put("a", 2, start=day(30)))
    assert get(store, "a") == 1
    assert get(store, "a", as_of=day(29)) == 1
    assert get(store, "a", as_of=day(30)) == 2


def test_a_correction_to_the_past_keeps_what_was_believed_before(store):
    write(store, put("a", 1, start=day(-100)))
    before = write(store, put("a", 2, start=day(-10)))
    # It turns out the value was 9 for a while in between.
    write(store, put("a", 9, start=day(-50), end=day(-40)))
    assert [get(store, "a", as_of=day(d)) for d in (-60, -45, -30, -5)] == [1, 9, 1, 2]
    then = before.recorded_at
    assert [get(store, "a", as_of=day(d), known_at=then) for d in (-60, -45, -30, -5)] == [
        1,
        1,
        1,
        2,
    ]


def test_ending_something_leaves_its_past_readable(store):
    write(store, put("a", 1, start=day(-10)))
    write(store, end("a", start=day(5)))
    assert get(store, "a", as_of=day(4)) == 1
    assert get(store, "a", as_of=day(5)) is None
    with store.reader() as r:
        assert [v.data["v"] for v in r.history("thing", "a")] == [1, 1]


def test_a_record_must_end_after_it_starts(store):
    with pytest.raises(PallasError):
        write(store, put("a", 1, start=day(2), end=day(2)))


def test_a_failed_transaction_leaves_no_trace(store):
    write(store, put("a", 1))
    with pytest.raises(RuntimeError):
        with store.transaction() as tx:
            tx.append("test", agent("t"), "test", ops=[put("a", 2), put("b", 1)])
            raise RuntimeError("something went wrong")
    assert get(store, "a") == 1 and get(store, "b") is None
    assert len(store.entries()) == 1


def test_recorded_time_never_repeats_even_if_the_clock_stands_still():
    store = fresh_store(clock=lambda: T0)
    write(store, put("a", 1))
    write(store, put("a", 2))
    write(store, put("a", 3))
    times = [e.recorded_at for e in store.entries()]
    assert times == sorted(set(times))
    assert get(store, "a", as_of=T0 + timedelta(seconds=1)) == 3


def test_listing_filters_on_what_the_data_contains(store):
    write(
        store,
        Op(op="put", kind="req", id="r1", data={"source": "s1", "n": 2}),
        Op(op="put", kind="req", id="r2", data={"source": "s2", "n": 1}),
        Op(op="put", kind="req", id="r3", data={"source": "s1", "n": 1}),
    )
    with store.reader() as r:
        assert [i for i, _ in r.list("req", where={"source": "s1"})] == ["r1", "r3"]
        assert [i for i, _ in r.list("req")] == ["r1", "r2", "r3"]


def test_the_records_can_be_rebuilt_from_the_ledger_alone(store):
    write(store, put("a", 1, start=day(-100)), put("b", 1))
    write(store, put("a", 2, start=day(-10)), end("b"))
    write(store, put("a", 9, start=day(-50), end=day(-40)))
    assert store.verify()["consistent"]
    with psycopg.connect(TEST_DSN) as conn:
        conn.execute("TRUNCATE record")
    assert get(store, "a") is None and not store.verify()["consistent"]
    store.rebuild()
    assert store.verify()["consistent"]
    assert [get(store, "a", as_of=day(d)) for d in (-60, -45, -5)] == [1, 9, 2]


def test_verify_notices_a_record_that_was_tampered_with(store):
    write(store, put("a", 1), put("b", 1))
    with psycopg.connect(TEST_DSN) as conn:
        conn.execute("DELETE FROM record WHERE id = 'b'")
    result = store.verify()
    assert not result["consistent"] and result["differing"] == 1
    # Checking changes nothing.
    assert get(store, "a") == 1 and get(store, "b") is None


def test_material_is_kept_whole_by_the_hash_of_its_content(store):
    with store.transaction() as tx:
        one = tx.put_material(b"the text", "text/plain", "https://example.org/a")
        two = tx.put_material(b"the text", "text/plain", "https://example.org/b")
    assert one == two and one.startswith("sha256:")
    assert store.get_material(one) == b"the text"
    assert store.get_material("sha256:nothing") is None


# --- against a model -----------------------------------------------------------

DAYS = st.integers(min_value=-20, max_value=20)
OPS = st.tuples(
    st.sampled_from(["put", "end"]),
    st.sampled_from(["a", "b"]),
    DAYS,
    st.one_of(st.none(), st.integers(min_value=1, max_value=15)),
)


def model_apply(segments: list, kind: str, start: int, length, value: int) -> list:
    """The same rule in plain Python: cut the span out, then lay the value in."""
    stop = float("inf") if length is None or kind == "end" else start + length
    out = []
    for lo, hi, v in segments:
        if lo < start:
            out.append((lo, min(hi, start), v))
        if hi > stop:
            out.append((max(lo, stop), hi, v))
    if kind == "put":
        out.append((start, stop, value))
    return out


def model_get(segments: list, at: float):
    return next((v for lo, hi, v in segments if lo <= at < hi), None)


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(steps=st.lists(st.lists(OPS, min_size=1, max_size=3), min_size=1, max_size=6))
def test_any_history_reads_back_as_written_and_rebuilds(steps):
    store = fresh_store(Clock())
    state: dict[str, list] = {"a": [], "b": []}
    beliefs = []
    value = 0
    for step in steps:
        ops = []
        for kind, id, start, length in step:
            value += 1
            stop = None if length is None or kind == "end" else day(start + length)
            if kind == "put":
                ops.append(put(id, value, start=day(start), end=stop))
            else:
                ops.append(end(id, start=day(start)))
            state[id] = model_apply(state[id], kind, start, length, value)
        entry = write(store, *ops)
        beliefs.append((entry.recorded_at, {k: list(v) for k, v in state.items()}))

    for known_at, believed in beliefs:
        for id in ("a", "b"):
            for d in range(-22, 40, 3):
                expected = model_get(believed[id], d + 0.5)
                at = day(d) + timedelta(hours=12)
                assert get(store, id, as_of=at, known_at=known_at) == expected
    assert store.verify()["consistent"]


def test_two_changes_to_one_thing_in_one_entry_leave_the_last(store):
    write(store, put("a", 1))
    write(store, put("a", 2), put("a", 3))
    assert get(store, "a") == 3
    with store.reader() as r:
        # 1 as first held, 1 for the time before the change, then 3. The 2 was
        # never held for any length of time and leaves no version.
        assert [v.data["v"] for v in r.history("thing", "a")] == [1, 1, 3]
    assert store.verify()["consistent"]
