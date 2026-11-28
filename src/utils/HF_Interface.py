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
        from huggingface_hub import CommitOperationAdd, HfApi
        import tempfile

        patientPath = Path(patientPath)
        op = [CommitOperationAdd(path_in_repo=f"{self.config["HF_RAW_PATH"]}{patientPath.name}", path_or_fileobj=patientPath)]

        with tempfile.TemporaryDirectory() as tmp:
            if preprocess:
                npy = DataProcessor().preprocess(patientPath, outputPath=Path(tmp) / f"{patientPath.stem}.npy")
                op.append(CommitOperationAdd(path_in_repo=f"{self.config["HF_PROCESSED_PATH"]}{npy.name}", path_or_fileobj=npy))

            HfApi(token=self.write_token).create_commit(
                repo_id=self.config["HF_REPO_ADDRESS"],
                repo_type="dataset",
                operations=op,
                commit_message=f"Add {patientPath.name}",
            )
