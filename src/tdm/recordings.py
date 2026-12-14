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


def add_to_parquet(edf: Path, parquet: Path, recording_id: int) -> None:
    """Add the recording's signal to the patient's parquet file (made if it doesn't exist yet), each row
    tagged with the recording ID. A temporary copy named recording_<id>.edf is converted and then
    deleted, so the original file name (which could contain a name) never goes into the parquet file."""
    processor = DataProcessor()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / f"recording_{recording_id}.edf"
        shutil.copyfile(edf, copy)
        if parquet.exists():
            processor._add_recording(copy, parquet, str(recording_id))
        else:
            signal = processor._load_edf_file(copy, str(recording_id))
            _write(signal, parquet, processor)


def remove_from_parquet(parquet: Path, target: Path, recording_id: int) -> tuple[int, int]:
    """Write the patient's parquet file without the recording's rows to target.
    Gives how many rows were removed, and how many are left."""
    rows = pl.read_parquet(parquet)
    rest = rows.filter(pl.col("record_id").ne_missing(str(recording_id)))
    _write(rest, target, DataProcessor())
    return rows.height - rest.height, rest.height


def _write(table: pl.DataFrame, parquet: Path, processor: DataProcessor) -> None:
    table.write_parquet(parquet, compression=processor.compression_type, compression_level=processor.compression_level)
