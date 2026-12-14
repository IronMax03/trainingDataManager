"""tdm/hub.py, with Hugging Face's functions faked: the tests never go online."""

from types import SimpleNamespace

import httpx2
import huggingface_hub as hf
import pytest
from huggingface_hub.errors import LocalEntryNotFoundError, RemoteEntryNotFoundError

from tdm.hub import Hub, HubError


@pytest.fixture
def tokens(monkeypatch):
    monkeypatch.setenv("HUGGINGFACE_READ_TOKEN", "hf_read")
    monkeypatch.setenv("HUGGINGFACE_READ_WRITE_TOKEN", "hf_write")


def test_tokens_are_needed(monkeypatch):
    monkeypatch.delenv("HUGGINGFACE_READ_TOKEN", raising=False)
    monkeypatch.delenv("HUGGINGFACE_READ_WRITE_TOKEN", raising=False)
    with pytest.raises(HubError, match="Put the Hugging Face token HUGGINGFACE_READ_TOKEN in .env"):
        Hub()

    monkeypatch.setenv("HUGGINGFACE_READ_TOKEN", "hf_read")
    Hub()   # reading needs only the read token
    with pytest.raises(HubError, match="HUGGINGFACE_READ_WRITE_TOKEN"):
        Hub(write=True)


def test_file_names(tokens):
    hub = Hub()
    assert hub.raw_path(3) == "raw_signals/patient_3.parquet"
    assert hub.npy_path(3) == "Processed_signals/patient_3.npy"


def test_a_missing_file_gives_none(tokens, monkeypatch, tmp_path):
    def not_there(*args, **kwargs):
        raise RemoteEntryNotFoundError("404", response=httpx2.Response(404, request=httpx2.Request("GET", "https://hf.co")))

    monkeypatch.setattr(hf, "hf_hub_download", not_there)
    assert Hub().download("raw_signals/patient_3.parquet", tmp_path) is None


def test_a_network_problem_is_an_error_not_a_missing_file(tokens, monkeypatch, tmp_path):
    def offline(*args, **kwargs):
        raise LocalEntryNotFoundError("Can't reach the Hub and the file isn't cached")

    monkeypatch.setattr(hf, "hf_hub_download", offline)
    with pytest.raises(LocalEntryNotFoundError):
        Hub().download("raw_signals/patient_3.parquet", tmp_path)


def test_never_uploads_to_a_public_repo(tokens, monkeypatch, tmp_path):
    uploads = []
    monkeypatch.setattr(hf, "repo_info", lambda *args, **kwargs: SimpleNamespace(private=False))
    monkeypatch.setattr(hf, "upload_file", lambda **kwargs: uploads.append(kwargs))

    with pytest.raises(HubError, match="is public: make it private before uploading"):
        Hub(write=True).upload(tmp_path / "patient_3.parquet", "raw_signals/patient_3.parquet")
    assert uploads == []


def test_uploads_with_the_write_token(tokens, monkeypatch, tmp_path):
    uploads = []
    monkeypatch.setattr(hf, "repo_info", lambda *args, **kwargs: SimpleNamespace(private=True))
    monkeypatch.setattr(hf, "upload_file", lambda **kwargs: uploads.append(kwargs))

    Hub(write=True).upload(tmp_path / "patient_3.parquet", "raw_signals/patient_3.parquet")
    assert uploads[0]["token"] == "hf_write"
    assert uploads[0]["path_in_repo"] == "raw_signals/patient_3.parquet"
    assert uploads[0]["repo_type"] == "dataset"


def test_download_signals_fails_loudly_when_hugging_face_cannot_be_reached(tokens, monkeypatch, tmp_path):
    def offline(*args, **kwargs):
        raise ConnectionError("Hugging Face can't be reached")

    monkeypatch.setattr(hf, "repo_info", offline)
    monkeypatch.setattr(hf, "snapshot_download", lambda *args, **kwargs: pytest.fail("must not quietly go on"))
    with pytest.raises(ConnectionError):
        Hub().download_signals(tmp_path)


def test_restore(tokens, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(Hub, "upload", lambda self, file, path: calls.append(("upload", file, path)))
    monkeypatch.setattr(Hub, "delete", lambda self, path: calls.append(("delete", path)))
    hub = Hub(write=True)

    hub.restore("raw_signals/patient_3.parquet", tmp_path / "old.parquet")   # there was a file: upload it again
    hub.restore("raw_signals/patient_3.parquet", None)                      # there was none: delete the new one
    assert calls == [
        ("upload", tmp_path / "old.parquet", "raw_signals/patient_3.parquet"),
        ("delete", "raw_signals/patient_3.parquet"),
    ]
