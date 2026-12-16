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
    if not ids or any(not isinstance(key, str) or not key for key in ids):
        raise ValueError("Expected at least one recording with a valid record_id.")

    metadata = recording_rates(path)
    rates = {int(metadata[RATE_PREFIX + key]) for key in ids if RATE_PREFIX + key in metadata}
    missing = [key for key in ids if RATE_PREFIX + key not in metadata]
    if missing:
        if all(key.isdecimal() for key in missing):
            # Older CLI downloads have numeric recording IDs and no footer entries.
            table = path.parent.parent / "recordings.parquet"
            if not table.is_file():
                raise ValueError("Use tdm download to get recordings.parquet alongside raw_signals/.")
            rows = pl.read_parquet(table, columns=["recording_id", "sample_rate_hz"])
            rates.update(_lookup(rows, "recording_id", [int(key) for key in missing], "sample_rate_hz"))
        elif any(key.isdecimal() or key.startswith("patient_") for key in missing) or rates:
            raise ValueError("Incomplete sampling rate metadata or mixed recording formats.")
        else:
            # Original CHB-MIT imports use IDs such as chb01_03 and a rate per patient.
            patients = pl.read_parquet(patients_path, columns=["id", "sampling_rate"])
            subjects = {key.rsplit("_", 1)[0] for key in missing}
            rates.update(_lookup(patients, "id", list(subjects), "sampling_rate"))

    if len(rates) != 1:
        raise ValueError("Recordings have different sampling rates. Process them separately.")
    rate = rates.pop()
    if rate <= 0:
        raise ValueError("The sampling rate must be positive.")
    return rate


def _lookup(table: pl.DataFrame, key: str, ids: list, column: str) -> set[int]:
    matches = table.filter(pl.col(key).is_in(ids))
    if matches[key].n_unique() != len(ids) or matches[column].null_count():
        raise ValueError(f"Missing {column} for one or more recordings.")
    return set(matches[column].to_list())
