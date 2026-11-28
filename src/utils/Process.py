from abc import ABC, abstractmethod
from polars import DataFrame

KEYS = ["record_id", "file"]

class Preprocess(ABC):
    @abstractmethod
    def process(self, df: DataFrame, sampling_rate: int, window_seconds: float) -> DataFrame:
        pass


class DefaultPreprocess(Preprocess):
    def process(self, df: DataFrame, sampling_rate: int = 256, window_seconds: float = 1.0) -> DataFrame:
        """
        Split signals into fixed windows (default 1 s), one row per window.

        Input: one row per sample, columns record_id, file and one column per channel
        (the format produced by DataProcessor._load_edf_file).
        Output: record_id, file, window, and one list column per channel holding the window's samples.

        Windows are computed per record, so a window never spans two records.
        The trailing incomplete window of each record is dropped.
        """
        import polars as pl

        size = int(sampling_rate * window_seconds)
        channels = [c for c in df.columns if c not in KEYS]

        return (
            df.with_columns((pl.int_range(pl.len()).over(KEYS) // size).alias("window"))
            .group_by([*KEYS, "window"], maintain_order=True)
            .agg(channels)
            .filter(pl.col(channels[0]).list.len() == size)
        )
