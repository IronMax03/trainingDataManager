from pathlib import Path

import numpy as np
import polars as pl
import pytest

from utils.DataProcessing import DataProcessor


@pytest.fixture
def processor(tmp_path: Path) -> DataProcessor:
    # point patients_path at a temp file so the test never needs local_dataset/
    pl.DataFrame({"id": ["chb01", "chb02"], "sampling_rate": [2, 4]}).write_parquet(tmp_path / "patients.parquet")
    dp = DataProcessor()
    dp.patients_path = tmp_path / "patients.parquet"
    dp.window_size = 1.0
    return dp


@pytest.fixture
def signal(tmp_path: Path) -> Path:
    path = tmp_path / "patient_0.parquet"
    pl.DataFrame({
        "record_id": ["chb01_2"] * 5,
        "file": ["chb01_01.edf"] * 5,
        "C1": [0.0, 1.0, 2.0, 3.0, 4.0],
        "C2": [10.0, 11.0, 12.0, 13.0, 14.0],
    }).write_parquet(path)
    return path


def test_init_reads_config():
    dp = DataProcessor()
    assert dp.window_size == 1.0
    assert dp.patients_path == dp.rootPath / "local_dataset/patients.parquet"


def test_preprocess_writes_npy(processor: DataProcessor, signal: Path, tmp_path: Path):
    out = processor.preprocess(signal, outputPath=tmp_path / "out.npy")

    assert out == tmp_path / "out.npy"
    # chb01 samples at 2 Hz: 5 samples -> 2 windows, (windows, channels, samples)
    np.testing.assert_array_equal(np.load(out), [[[0, 1], [10, 11]], [[2, 3], [12, 13]]])


def test_preprocess_default_output_next_to_input(processor: DataProcessor, signal: Path):
    out = processor.preprocess(signal)
    assert out == signal.with_suffix(".npy")
    assert np.load(out).shape == (2, 2, 2)
