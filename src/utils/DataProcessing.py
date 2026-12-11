from typing_extensions import Tuple, List
from Process import Preprocess, DefaultPreprocess
from pathlib import Path
import polars as pl

from config_manager import ConfigManager


class DataProcessor:
    def __init__(self, config_name: str = "DataProcessor.yaml") -> None:
        conf = ConfigManager(config_name)

        self.rootPath = conf.find_root()
        self.compression_type = conf["compression_type"]
        self.compression_level = conf["compression_level"]
        self.window_size = conf["windows_sizes"]
        self.patients_path = self.rootPath / conf["patients_path"]


    def _import_patients(self, root: Path) -> tuple[List[str], pl.DataFrame]:
        from parse import search, findall
        import io

        # Patient info
        with open(root / "SUBJECT-INFO") as f:
            lines = [line for line in f if line.strip()]
        patients = pl.read_csv(io.StringIO("".join(lines)), separator="\t")
        patients = patients.rename({"Case": "id", "Gender": "gender", "Age (years)": "age"})
        patients = patients.with_columns(
            pl.col("gender").str.strip_chars().replace_strict({"F": "female", "M": "male"})
        )

        # Summary per patient
        summaries = []
        for pid in patients["id"]:
            text = (root / pid / f"{pid}-summary.txt").read_text()
            text = text.split("Channels changed")[0]   # keep only the first montage

            row = {
                "id": pid,
                "sampling_rate": search("Data Sampling Rate: {rate:d} Hz", text)["rate"],
            }
            for r in findall("Channel {num:d}: {name}\n", text):
                row[f"channel_{r['num']}"] = r["name"].strip()

            summaries.append(row)

        return patients["id"], patients.join(pl.from_dicts(summaries), on="id", how="left")


    def _load_edf_file(self, path: Path, id:str, dataframe:pl.DataFrame | pl.LazyFrame = None, isLazy:bool = False) -> pl.DataFrame | pl.LazyFrame:
        """
            Load edf into a polars DataFrame.
        """

        import pyedflib

        signals, signal_headers, header = pyedflib.highlevel.read_edf(str(path))
        labels = [h["label"] for h in signal_headers]

        rows = {"record_id": id, "file": path.name}
        for label, sig in zip(labels, signals):
            name, n = label, 1
            while name in rows:   # CHB-MIT repeats labels (e.g. T8-P8); keep every channel
                name, n = f"{label}-{n}", n + 1
            rows.update({name: sig})

        readDataframe = pl.DataFrame(rows).lazy() if isLazy else pl.DataFrame(rows)

        if dataframe is None:
            return readDataframe

        return pl.concat([dataframe,readDataframe], how="vertical")


    def _import_signals(self, patientIDs: List[str], root: Path) -> List[pl.DataFrame]:
        frames = []

        for id in patientIDs:
            for file in sorted(Path(root / id).iterdir()):
                if file.suffix != ".edf":
                    continue
                frames.append(self._load_edf_file(file, file.stem))   # stem (e.g. chb01_01) is stable, unlike a counter

        return frames


    def _add_recording(self, signalPath: Path, patientPath:Path, recordID:str) -> None:
        """
        This function add a new signal to a givent patient.

        Patient is must be in the following form: chmb01, chmb02, ...

        signal path: a .edf file conteining
        """

        newSignal = self._load_edf_file(signalPath, recordID)

        df = pl.concat([pl.read_parquet(patientPath), newSignal])
        df.write_parquet(patientPath, compression=self.compression_type, compression_level=self.compression_level)


    def import_edf(self, path: str) -> tuple[pl.DataFrame, pl.DataFrame]:
        root = Path(path)
        ids, patient = self._import_patients(root)

        return patient, self._import_signals(ids, root)


    def import_seizures(self, path: str | Path) -> pl.DataFrame:
        """
        Seizure labels from every <id>/<id>-summary.txt under path: one row per seizure (record_id, start_s, end_s).
        """
        import re

        rows = []
        for summary in sorted(Path(path).glob("*/*-summary.txt")):
            for block in summary.read_text().split("File Name:")[1:]:
                record = block.split()[0].removesuffix(".edf")
                starts = re.findall(r"Seizure(?: \d+)? Start Time:\s*(\d+)", block)   # later CHB-MIT files say "Seizure 1 Start Time"
                ends = re.findall(r"Seizure(?: \d+)? End Time:\s*(\d+)", block)
                rows += [{"record_id": record, "start_s": int(s), "end_s": int(e)} for s, e in zip(starts, ends, strict=True)]

        return pl.DataFrame(rows, schema={"record_id": pl.String, "start_s": pl.Int32, "end_s": pl.Int32})


    def export_all(self, patient:pl.DataFrame, signals:List[pl.DataFrame], path:str = "", seizures:pl.DataFrame | None = None) -> None:
        root = Path(path)
        patientsPath = root / "raw_signals/"
        patientsPath.mkdir(parents=True, exist_ok=True)

        patient.write_parquet(root / "patients.parquet", compression=self.compression_type, compression_level=self.compression_level)

        if seizures is not None:
            (root / "Metadata").mkdir(exist_ok=True)
            seizures.write_parquet(root / "Metadata" / "seizures.parquet", compression=self.compression_type, compression_level=self.compression_level)

        for index, df in enumerate(signals):
            df.write_parquet(patientsPath / f"patient_{index}.parquet", compression=self.compression_type, compression_level=self.compression_level)

    def preprocess(self, patientPath:str|Path, processingScript:Preprocess=DefaultPreprocess(), outputPath:str|Path="") -> Path:
        """
        Window one signal parquet and save it as .npy of shape (n_windows, n_channels, samples_per_window).
        outputPath defaults to patientPath with a .npy suffix.
        """
        from numpy import stack as npStack
        from numpy import save as npsave

        df = pl.read_parquet(patientPath)
        pid = df["record_id"][0].rsplit("_", 1)[0]
        fs = pl.read_parquet(self.patients_path).filter(pl.col("id") == pid)["sampling_rate"][0]

        windows = processingScript.process(df, fs, self.window_size)
        size = int(fs * self.window_size)
        channels = [c for c in windows.columns if c not in ("record_id", "file", "window")]
        array = npStack([windows[c].list.to_array(size).to_numpy() for c in channels], axis=1)

        outputPath = Path(outputPath) if outputPath else Path(patientPath).with_suffix(".npy")
        npsave(outputPath, array)
        return outputPath
