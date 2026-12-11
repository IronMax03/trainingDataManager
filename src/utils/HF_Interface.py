from config_manager import ConfigManager
from dotenv import dotenv_values
from pathlib import Path
from DataProcessing import DataProcessor
import shutil

class Interface:
    def __init__(self) -> None:
        self.config = ConfigManager("connections.yaml")
        env = dotenv_values(".env")
        self.read_token = env["HUGGINGFACE_READ_TOKEN"]
        self.write_token = env["HUGGINGFACE_READ_WRITE_TOKEN"]


    def download_raws(self) -> None:
        from huggingface_hub import snapshot_download

        localD = self.config.find_root() / self.config["LOCAL_DATA_PATH"]
        shutil.rmtree(localD / self.config["HF_RAW_PATH"], ignore_errors=True)

        snapshot_download(
            repo_id=self.config["HF_REPO_ADDRESS"],
            repo_type="dataset",
            allow_patterns=[f"{self.config["HF_RAW_PATH"]}*"],
            local_dir=localD,
            token=self.read_token
        )

    def download_processed(self) -> None:
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id=self.config["HF_REPO_ADDRESS"],
            repo_type="dataset",
            allow_patterns=[f"{self.config["HF_PROCESSED_PATH"]}*"],
            local_dir=self.config.find_root() / self.config["LOCAL_DATA_PATH"],
            token=self.read_token
        )

    def download_file(self, path:str|Path) -> None:
        from huggingface_hub import hf_hub_download

        hf_hub_download(
            repo_id=self.config["HF_REPO_ADDRESS"],
            filename=path,
            repo_type="dataset",
            token=self.read_token
        )

    def download_all(self):
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id=self.config["HF_REPO_ADDRESS"],
            repo_type="dataset",
            local_dir=self.config.find_root() / self.config["LOCAL_DATA_PATH"],
            token=self.read_token
        )

    def addPatient(self, patientPath:str|Path, preprocess:bool=False) -> None:
        """
        Upload a signal parquet to HF_RAW_PATH in one commit.
        With preprocess=True, also upload its windowed .npy to HF_PROCESSED_PATH.
        """
        from huggingface_hub import CommitOperationAdd
        import tempfile

        patientPath = Path(patientPath)
        op = [CommitOperationAdd(path_in_repo=f"{self.config["HF_RAW_PATH"]}{patientPath.name}", path_or_fileobj=patientPath)]

        with tempfile.TemporaryDirectory() as tmp:
            if preprocess:
                npy = DataProcessor().preprocess(patientPath, outputPath=Path(tmp) / f"{patientPath.stem}.npy")
                op.append(CommitOperationAdd(path_in_repo=f"{self.config["HF_PROCESSED_PATH"]}{npy.name}", path_or_fileobj=npy))

            self._writer().create_commit(
                repo_id=self.config["HF_REPO_ADDRESS"],
                repo_type="dataset",
                operations=op,
                commit_message=f"Add {patientPath.name}",
            )

    def delete_npy(self, patient_id: int | str) -> None:
        """Delete Processed_signals/patient_<id>.npy from the Hub (the DB is not touched)."""
        from huggingface_hub import CommitOperationDelete

        name = f"patient_{patient_id}.npy"
        self._writer().create_commit(
            repo_id=self.config["HF_REPO_ADDRESS"],
            repo_type="dataset",
            operations=[CommitOperationDelete(path_in_repo=f"{self.config['HF_PROCESSED_PATH']}{name}")],
            commit_message=f"Delete {name}",
        )

    def publish(self) -> None:
        """
        Rewrite the dataset card, then upload the local dataset in one commit.
        huggingface_hub skips files identical to the Hub copy, so only changed files are sent.
        Only the listed folders go up: anything else in the local folder (e.g. decrypted downloads) stays local.
        """
        api = self._writer()
        local = self.config.find_root() / self.config["LOCAL_DATA_PATH"]
        self.write_card(local)
        api.upload_folder(
            repo_id=self.config["HF_REPO_ADDRESS"],
            repo_type="dataset",
            folder_path=local,
            allow_patterns=[
                f"{self.config['HF_RAW_PATH']}*.parquet",
                f"{self.config['HF_PROCESSED_PATH']}*.npy",
                "Metadata/*.parquet",
                "patients.parquet",
                "README.md",
            ],
            commit_message="Publish dataset",
        )

    def write_card(self, local: Path) -> Path:
        """Write local/README.md: number of patients, sample rate, .npy shapes, preprocessing version."""
        import numpy as np
        import polars as pl

        processing = ConfigManager("DataProcessor.yaml")
        raws = sorted((local / self.config["HF_RAW_PATH"]).glob("*.parquet"))
        npys = sorted((local / self.config["HF_PROCESSED_PATH"]).glob("*.npy"))
        info = local / "patients.parquet"
        rates = sorted(pl.read_parquet(info)["sampling_rate"].unique()) if info.exists() else []

        lines = [
            "# EEG seizure-detection dataset",
            "",
            "Private. Pseudonymous IDs only, no personal metadata.",
            "",
            f"- Patients: {len(raws)}",
            f"- Sample rate: {', '.join(f'{r} Hz' for r in rates) or 'unknown'}",
            f"- Preprocessing version: {processing['preprocessing_version']} ({processing['windows_sizes']} s windows)",
            "",
            "| Processed file | Shape (windows, channels, samples) | dtype |",
            "|---|---|---|",
        ]
        for npy in npys:
            array = np.load(npy, mmap_mode="r")   # reads the header only
            lines.append(f"| {npy.name} | {array.shape} | {array.dtype} |")

        card = local / "README.md"
        card.write_text("\n".join(lines) + "\n")
        return card

    def _writer(self):
        """HfApi with the write token, after checking the repo is private (medical data never goes public)."""
        from huggingface_hub import HfApi

        api = HfApi(token=self.write_token)
        if not api.repo_info(self.config["HF_REPO_ADDRESS"], repo_type="dataset").private:
            raise PermissionError(f"{self.config['HF_REPO_ADDRESS']} is public. Make it private before uploading.")
        return api
