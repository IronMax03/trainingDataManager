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


def test_missing_patient_rate_is_explained(processor: DataProcessor, signal: Path):
    pl.read_parquet(signal).with_columns(record_id=pl.lit("chb99_2")).write_parquet(signal)
    with pytest.raises(ValueError, match="Missing sampling_rate"):
        processor.preprocess(signal)


def test_import_seizures(tmp_path: Path):
    (tmp_path / "chb01").mkdir()
    (tmp_path / "chb01" / "chb01-summary.txt").write_text(
        "File Name: chb01_01.edf\nNumber of Seizures in File: 0\n\n"
        "File Name: chb01_03.edf\nNumber of Seizures in File: 1\n"
        "Seizure Start Time: 2996 seconds\nSeizure End Time: 3036 seconds\n\n"
        "File Name: chb01_04.edf\nNumber of Seizures in File: 2\n"
        "Seizure 1 Start Time: 10 seconds\nSeizure 1 End Time: 20 seconds\n"
        "Seizure 2 Start Time: 30 seconds\nSeizure 2 End Time: 40 seconds\n"
    )
    seizures = DataProcessor().import_seizures(tmp_path)
    assert seizures.rows() == [("chb01_03", 2996, 3036), ("chb01_04", 10, 20), ("chb01_04", 30, 40)]


def test_export_all_writes_seizures(tmp_path: Path):
    seizures = pl.DataFrame({"record_id": ["chb01_03"], "start_s": [2996], "end_s": [3036]})
    DataProcessor().export_all(pl.DataFrame({"id": ["chb01"]}), [], str(tmp_path), seizures)
    assert pl.read_parquet(tmp_path / "Metadata" / "seizures.parquet").equals(seizures)


def test_import_seizures_refuses_a_start_without_end(tmp_path: Path):
    (tmp_path / "chb01").mkdir()
    (tmp_path / "chb01" / "chb01-summary.txt").write_text(
        "File Name: chb01_03.edf\nNumber of Seizures in File: 1\nSeizure Start Time: 2996 seconds\n"
    )
    with pytest.raises(ValueError):
        DataProcessor().import_seizures(tmp_path)


def test_export_all_without_seizures_writes_no_metadata(tmp_path: Path):
    DataProcessor().export_all(pl.DataFrame({"id": ["chb01"]}), [], str(tmp_path))
    assert not (tmp_path / "Metadata").exists()
