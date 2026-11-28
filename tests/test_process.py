import polars as pl

from utils.Process import DefaultPreprocess


def signals() -> pl.DataFrame:
    """Two records: a has 5 samples, b has 3."""
    return pl.DataFrame({
        "record_id": ["a"] * 5 + ["b"] * 3,
        "file": ["a.edf"] * 5 + ["b.edf"] * 3,
        "C1": list(range(8)),
        "C2": list(range(10, 18)),
    })


def test_windows_never_span_two_records():
    out = DefaultPreprocess().process(signals(), sampling_rate=2, window_seconds=1.0)
    assert out["record_id"].to_list() == ["a", "a", "b"]
    assert out["window"].to_list() == [0, 1, 0]
    assert out["C1"].to_list() == [[0, 1], [2, 3], [5, 6]]
    assert out["C2"].to_list() == [[10, 11], [12, 13], [15, 16]]


def test_window_seconds_sets_window_length():
    out = DefaultPreprocess().process(signals(), sampling_rate=1, window_seconds=3.0)
    assert out["C1"].to_list() == [[0, 1, 2], [5, 6, 7]]


def test_record_shorter_than_a_window_gives_nothing():
    out = DefaultPreprocess().process(signals(), sampling_rate=4, window_seconds=1.0)
    assert out["record_id"].to_list() == ["a"]
