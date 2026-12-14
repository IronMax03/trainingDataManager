from fnmatch import fnmatch
from pathlib import Path

import huggingface_hub
import pytest

import utils.HF_Interface as hf

CONFIG = {
    "HF_REPO_ADDRESS": "owner/dataset",
    "HF_RAW_PATH": "raw_signals/",
    "HF_PROCESSED_PATH": "Processed_signals/",
    "LOCAL_DATA_PATH": "./local_dataset",
    "preprocessing_version": 1,
    "windows_sizes": 1.0,
}
REPO_FILES = ["raw_signals/a.edf", "Processed_signals/b.parquet", "README.md"]


@pytest.fixture
def interface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> hf.Interface:
    # fake config and .env so the tests never read real files or tokens
    class FakeConfig(dict):
        find_root = staticmethod(lambda: tmp_path)

    monkeypatch.setattr(hf, "ConfigManager", lambda name: FakeConfig(CONFIG))
    monkeypatch.setattr(hf, "dotenv_values", lambda path: {"HUGGINGFACE_READ_TOKEN": "hf_test", "HUGGINGFACE_READ_WRITE_TOKEN": "hf_write"})
    return hf.Interface()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Fake snapshot_download: writes matching repo files to local_dir/<repo path>, like the real one."""
    calls = []

    def fake_snapshot_download(**kwargs):
        calls.append(kwargs)
        patterns = kwargs.get("allow_patterns") or ["*"]
        for name in REPO_FILES:
            if any(fnmatch(name, p) for p in patterns):
                target = Path(kwargs["local_dir"]) / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("data")
        return str(kwargs["local_dir"])

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot_download)
    return calls


def downloaded(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def test_init_reads_token(interface: hf.Interface):
    assert interface.read_token == "hf_test"
    assert interface.write_token == "hf_write"
    assert interface.config["HF_REPO_ADDRESS"] == "owner/dataset"


def test_download_processed(interface: hf.Interface, calls: list[dict], tmp_path: Path):
    interface.download_processed()
    assert calls[0]["repo_id"] == "owner/dataset"
    assert calls[0]["repo_type"] == "dataset"
    assert calls[0]["token"] == "hf_test"
    assert downloaded(tmp_path / "local_dataset") == {"Processed_signals/b.parquet"}


def test_download_raws(interface: hf.Interface, calls: list[dict], tmp_path: Path):
    interface.download_raws()
    assert calls[0]["token"] == "hf_test"
    assert downloaded(tmp_path / "local_dataset") == {"raw_signals/a.edf"}


def test_download_raws_replaces_old_raws(interface: hf.Interface, calls: list[dict], tmp_path: Path):
    old = tmp_path / "local_dataset" / "raw_signals" / "old.edf"
    old.parent.mkdir(parents=True)
    old.write_text("old")
    interface.download_raws()
    assert downloaded(tmp_path / "local_dataset") == {"raw_signals/a.edf"}


def test_download_all(interface: hf.Interface, calls: list[dict], tmp_path: Path):
    interface.download_all()
    assert calls[0]["token"] == "hf_test"
    assert downloaded(tmp_path / "local_dataset") == set(REPO_FILES)


def test_download_file(interface: hf.Interface, monkeypatch: pytest.MonkeyPatch):
    calls = []
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", lambda **kwargs: calls.append(kwargs))
    interface.download_file("raw_signals/a.edf")
    assert calls == [{
        "repo_id": "owner/dataset",
        "filename": "raw_signals/a.edf",
        "repo_type": "dataset",
        "token": "hf_test",
    }]


class FakeRepo:
    private = True


@pytest.fixture
def commits(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Fake HfApi.create_commit / upload_folder on a private repo: records each call and the bytes of each uploaded file."""
    commits = []

    def fake_create_commit(self, **kwargs):
        files = {op.path_in_repo: Path(op.path_or_fileobj).read_bytes() for op in kwargs["operations"]}
        commits.append({**kwargs, "token": self.token, "files": files})

    monkeypatch.setattr(huggingface_hub.HfApi, "repo_info", lambda self, repo_id, repo_type: FakeRepo())
    monkeypatch.setattr(huggingface_hub.HfApi, "create_commit", fake_create_commit)
    monkeypatch.setattr(huggingface_hub.HfApi, "upload_folder", lambda self, **kwargs: commits.append({**kwargs, "token": self.token}))
    return commits


def test_add_patient_uploads_raw(interface: hf.Interface, commits: list[dict], tmp_path: Path):
    signal = tmp_path / "patient_0.parquet"
    signal.write_bytes(b"parquet")
    interface.addPatient(signal)

    assert len(commits) == 1
    assert commits[0]["repo_id"] == "owner/dataset"
    assert commits[0]["repo_type"] == "dataset"
    assert commits[0]["token"] == "hf_write"
    assert commits[0]["files"] == {"raw_signals/patient_0.parquet": b"parquet"}


def test_add_patient_with_preprocess(interface: hf.Interface, commits: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    class FakeProcessor:
        def preprocess(self, patientPath, outputPath):
            Path(outputPath).write_bytes(b"npy")
            return Path(outputPath)

    monkeypatch.setattr(hf, "DataProcessor", FakeProcessor)
    signal = tmp_path / "patient_0.parquet"
    signal.write_bytes(b"parquet")
    interface.addPatient(signal, preprocess=True)

    assert commits[0]["files"] == {
        "raw_signals/patient_0.parquet": b"parquet",
        "Processed_signals/patient_0.npy": b"npy",
    }
    assert sorted(p.name for p in tmp_path.iterdir()) == ["patient_0.parquet"]   # the .npy was a temp file


def test_upload_refused_on_public_repo(interface: hf.Interface, commits: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(FakeRepo, "private", False)
    signal = tmp_path / "patient_0.parquet"
    signal.write_bytes(b"parquet")
    with pytest.raises(PermissionError):
        interface.addPatient(signal)
    with pytest.raises(PermissionError):
        interface.publish()
    assert commits == []
    assert not (tmp_path / "local_dataset" / "README.md").exists()   # refused before anything was written


@pytest.fixture
def local(tmp_path: Path) -> Path:
    """Local dataset with 2 raw patients, 1 .npy and the patient table."""
    import numpy as np
    import polars as pl

    local = tmp_path / "local_dataset"
    (local / "raw_signals").mkdir(parents=True)
    (local / "Processed_signals").mkdir()
    for name in ("patient_0.parquet", "patient_1.parquet"):
        (local / "raw_signals" / name).write_bytes(b"parquet")
    np.save(local / "Processed_signals" / "patient_0.npy", np.zeros((3, 2, 4), dtype=np.float16))
    pl.DataFrame({"id": ["chb01", "chb02"], "sampling_rate": [256, 256]}).write_parquet(local / "patients.parquet")
    return local


def test_write_card(interface: hf.Interface, local: Path):
    card = interface.write_card(local).read_text()
    assert "- Patients: 2" in card
    assert "- Sample rate: 256 Hz" in card
    assert "- Preprocessing version: 1 (1.0 s windows)" in card
    assert "| patient_0.npy | (3, 2, 4) | float16 |" in card


def test_publish_uploads_dataset_folders_only(interface: hf.Interface, commits: list[dict], local: Path):
    interface.publish()
    assert len(commits) == 1
    assert commits[0]["token"] == "hf_write"
    assert commits[0]["folder_path"] == local
    assert commits[0]["allow_patterns"] == [
        "raw_signals/*.parquet", "Processed_signals/*.npy", "Metadata/*.parquet", "patients.parquet", "README.md",
    ]
    assert (local / "README.md").exists()   # card written before the upload


def test_write_card_on_an_empty_dataset(interface: hf.Interface, tmp_path: Path):
    card = interface.write_card(tmp_path).read_text()
    assert "- Patients: 0" in card
    assert "- Sample rate: unknown" in card
    assert card.rstrip().endswith("|---|---|---|")   # no processed files listed
