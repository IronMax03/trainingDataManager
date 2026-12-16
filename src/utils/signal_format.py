"""Recording IDs and sampling rates shared by the CLI and EEG preprocessing."""

from pathlib import Path

import polars as pl

# One Parquet footer entry per recording. A rate column would be treated as an EEG channel.
RATE_PREFIX = "tdm.sample_rate_hz."


def cli_record_id(patient_id: int, recording_id: int) -> str:
    """Like chb01_03, but both numbers come from PostgreSQL, never from a patient's file name."""
    return f"patient_{patient_id}_{recording_id}"


def recording_rates(path: Path) -> dict[str, str]:
    return {k: v for k, v in pl.read_parquet_metadata(path).items() if k.startswith(RATE_PREFIX)}


def sampling_rate(path: Path, record_ids: pl.Series, patients_path: Path) -> int:
    """A single .npy array needs the same number of samples in every window."""
    ids = record_ids.unique().to_list()
    if not ids or any(not isinstance(key, str) or "_" not in key for key in ids):
        raise ValueError("Expected recording IDs in <subject>_<recording> format.")

    if any(key.startswith("patient_") for key in ids):
        metadata = recording_rates(path)
        if any(RATE_PREFIX + key not in metadata for key in ids):
            raise ValueError("Incomplete sampling rate metadata or mixed recording formats.")
        rates = {int(metadata[RATE_PREFIX + key]) for key in ids}
    else:
        # CHB-MIT imports use IDs such as chb01_03 and a rate per patient.
        subjects = {key.rsplit("_", 1)[0] for key in ids}
        patients = pl.read_parquet(patients_path, columns=["id", "sampling_rate"])
        matches = patients.filter(pl.col("id").is_in(list(subjects)))
        if matches["id"].n_unique() != len(subjects) or matches["sampling_rate"].null_count():
            raise ValueError("Missing sampling_rate for one or more recordings.")
        rates = set(matches["sampling_rate"].to_list())

    if len(rates) != 1:
        raise ValueError("Recordings have different sampling rates. Process them separately.")
    rate = rates.pop()
    if rate <= 0:
        raise ValueError("The sampling rate must be positive.")
    return rate
