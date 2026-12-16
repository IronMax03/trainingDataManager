"""Reading .edf recordings and changing a patient's parquet file (one per patient, holding all their
recordings). The .edf -> parquet conversion itself is DataProcessor, in src/utils/DataProcessing.py."""

import hashlib
import re
import shutil
import tempfile
from pathlib import Path

import polars as pl
import pyedflib

# The conversion code in src/utils (pip install -e . makes it importable: see dev-mode-dirs in pyproject.toml)
from DataProcessing import DataProcessor
from signal_format import RATE_PREFIX, cli_record_id, recording_rates


def edf_info(edf: Path) -> dict:
    """Length, sample rate and number of channels, from the .edf header."""
    header = pyedflib.highlevel.read_edf_header(str(edf))
    channels = header["SignalHeaders"]
    return {
        "duration_s": header["Duration"],
        "sample_rate_hz": int(channels[0]["sample_frequency"]),
        "n_channels": len(channels),
    }


def seizures_in(edf: Path) -> list[tuple[int, int]] | None:
    """(start_s, end_s) of each seizure in the recording, from the summary file next to it, as in the
    CHB-MIT dataset (chb01-summary.txt). None if no summary file lists this recording."""
    for summary in edf.parent.glob("*-summary.txt"):
        for block in summary.read_text().split("File Name:")[1:]:
            if block.split()[0] == edf.name:
                starts = re.findall(r"Seizure(?: \d+)? Start Time:\s*(\d+)", block)
                ends = re.findall(r"Seizure(?: \d+)? End Time:\s*(\d+)", block)
                return [(int(start), int(end)) for start, end in zip(starts, ends, strict=True)]
    return None


def sha256_of(path: Path) -> str:
    """The file's fingerprint: two files with the same content get the same one."""
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def add_to_parquet(edf: Path, parquet: Path, patient_id: int, recording_id: int, sample_rate_hz: int) -> None:
    """Append a recording using the same subject_recording pattern as the bulk importer."""
    processor = DataProcessor()
    record_id = cli_record_id(patient_id, recording_id)
    rates = recording_rates(parquet) if parquet.exists() else {}
    rates[RATE_PREFIX + record_id] = str(sample_rate_hz)

    # The EDF reader stores the file name in every row. Only give it a pseudonymous name.
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / f"{record_id}.edf"
        shutil.copyfile(edf, copy)
        previous = pl.read_parquet(parquet) if parquet.exists() else None
        signal = processor._load_edf_file(copy, record_id, previous)
        assert isinstance(signal, pl.DataFrame)  # eager by default
        _write(signal, parquet, processor, rates)


def remove_from_parquet(parquet: Path, target: Path, patient_id: int, recording_id: int) -> tuple[int, int]:
    """Match the exact new or legacy CLI ID, leaving bulk imports and other recordings alone."""
    rows = pl.read_parquet(parquet)
    ids = [cli_record_id(patient_id, recording_id), str(recording_id)]
    rest = rows.filter(~pl.col("record_id").is_in(ids).fill_null(False))
    rates = recording_rates(parquet)
    for key in ids:
        rates.pop(RATE_PREFIX + key, None)
    _write(rest, target, DataProcessor(), rates)
    return rows.height - rest.height, rest.height


def _write(table: pl.DataFrame, path: Path, processor: DataProcessor, rates: dict[str, str]) -> None:
    table.write_parquet(path, compression=processor.compression_type,
                        compression_level=processor.compression_level, metadata=rates)
