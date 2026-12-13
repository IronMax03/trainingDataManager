"""Hugging Face: where the signal files are kept, one raw parquet and one processed .npy per patient.
The repo and its folders come from configs/connections.yaml, the tokens from .env."""

import os
from pathlib import Path

import huggingface_hub as hf
from config_manager import ConfigManager  # src/utils, reads configs/connections.yaml
from huggingface_hub.errors import RemoteEntryNotFoundError

READ_TOKEN = "HUGGINGFACE_READ_TOKEN"
WRITE_TOKEN = "HUGGINGFACE_READ_WRITE_TOKEN"


class HubError(Exception):
    """Hugging Face can't be used. The message is written for the user."""


class Hub:
    def __init__(self, write: bool = False) -> None:
        """write=True for uploading or deleting files, which needs the write token."""
        config = ConfigManager("connections.yaml")
        self.repo = config["HF_REPO_ADDRESS"]
        self.raw_dir = config["HF_RAW_PATH"]         # raw_signals/
        self.npy_dir = config["HF_PROCESSED_PATH"]   # Processed_signals/
        for name in [READ_TOKEN, WRITE_TOKEN] if write else [READ_TOKEN]:
            if not os.environ.get(name):
                raise HubError(f"Put the Hugging Face token {name} in .env (see README).")

    def raw_path(self, patient_id: int) -> str:
        return f"{self.raw_dir}patient_{patient_id}.parquet"

    def npy_path(self, patient_id: int) -> str:
        return f"{self.npy_dir}patient_{patient_id}.npy"

    def download(self, path_in_repo: str, folder: Path) -> Path | None:
        """Download one file into folder. Gives its path, or None if Hugging Face says there is no such
        file. (A network problem is an error, not "no file": else adding a recording would replace the
        patient's file with one that holds only the new recording.)"""
        try:
            return Path(hf.hf_hub_download(
                self.repo, path_in_repo, repo_type="dataset", local_dir=folder, token=os.environ[READ_TOKEN]
            ))
        except RemoteEntryNotFoundError:
            return None

    def upload(self, file: Path, path_in_repo: str) -> None:
        """Upload a file (it replaces the old one). Only to a private repo: this is medical data."""
        token = os.environ[WRITE_TOKEN]
        if not hf.repo_info(self.repo, repo_type="dataset", token=token).private:
            raise HubError(f"{self.repo} is public: make it private before uploading.")
        hf.upload_file(
            path_or_fileobj=file, path_in_repo=path_in_repo, repo_id=self.repo, repo_type="dataset",
            token=token, commit_message=f"tdm: upload {path_in_repo}",
        )

    def delete(self, path_in_repo: str) -> None:
        try:
            hf.delete_file(
                path_in_repo, self.repo, repo_type="dataset", token=os.environ[WRITE_TOKEN],
                commit_message=f"tdm: delete {path_in_repo}",
            )
        except RemoteEntryNotFoundError:
            raise HubError(f"There is no {path_in_repo} on Hugging Face.") from None

    def restore(self, path_in_repo: str, backup: Path | None) -> None:
        """Put a file back as it was: upload the backup, or delete the file if there was none before."""
        if backup:
            self.upload(backup, path_in_repo)
            return
        try:
            self.delete(path_in_repo)
        except HubError:   # it isn't there: the upload never arrived
            pass

    def download_signals(self, folder: Path) -> None:
        """Download every raw parquet and processed .npy file into folder."""
        token = os.environ[READ_TOKEN]
        # Asking for the repo first fails loudly if Hugging Face can't be reached or the token is wrong
        # (snapshot_download alone then quietly keeps what is already in the folder).
        latest = hf.repo_info(self.repo, repo_type="dataset", token=token).sha
        hf.snapshot_download(
            self.repo, repo_type="dataset", revision=latest, allow_patterns=[f"{self.raw_dir}*", f"{self.npy_dir}*"],
            local_dir=folder, token=token,
        )
