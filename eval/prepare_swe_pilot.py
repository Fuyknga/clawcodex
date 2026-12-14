"""Prepare one pinned pytest issue and archive outside this checkout.

Run from the repository root with the separate SWE-bench environment:
python -m eval.prepare_swe_pilot --runtime <directory> [--case pytest-dev__pytest-6197] [--offline]
No model requests, Docker operations or execution of downloaded code.
"""
import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
from urllib.request import urlopen

from src.evaluation.swe_grade import ARCHIVE_SHA, CASE, INSTANCE_SHA, wheel_bundle
from src.evaluation.swe_hard_cases import CASES

DATA = ("https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/resolve/"
        "78f471bf655a3137b2e8a75af1501690ec009ec3/data/test-00000-of-00001.parquet")
DATA_SHA = "030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25"
SOURCE = "https://codeload.github.com/pytest-dev/pytest/tar.gz/"
PINS = {
    **CASES,
    CASE: dict(commit="58e6a09db49f34886ff13f3b7520dd0bcd7063cd",
               instance_sha=INSTANCE_SHA, archive_sha=ARCHIVE_SHA),
}


def checked(path: Path, expected: str, *, url=None, data=None) -> bytes:
    if path.exists():
        data = path.read_bytes()
    elif url:
        with urlopen(url, timeout=60) as f:
            data = f.read(16 << 20)
    elif data is None:
        raise FileNotFoundError(f"Missing offline input: {path.name}")
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"Unexpected content in {path.name}. Check the dataset and revision.")
    if not path.exists():
        with path.open("xb") as out:
            out.write(data)
    return data


def prepare(runtime: Path, case: str = CASE, *, offline: bool = False):
    import pyarrow.parquet as pq

    if case not in PINS:
        raise ValueError("Choose a pinned pytest instance.")
    pin = PINS[case]
    runtime = runtime.resolve()
    if runtime.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Keep the verifier and answers outside your checkout.")
    wheel_bundle(runtime / "wheels")
    for part in ("private", "archives", "reports"):
        (runtime / part).mkdir(parents=True, exist_ok=True)
    data = checked(runtime / "private/verified.parquet", DATA_SHA, url=None if offline else DATA)
    table = pq.ParquetFile(io.BytesIO(data)).read()
    index, = [i for i, key in enumerate(table["instance_id"].to_pylist()) if key == case]
    instance, = table.slice(index, 1).to_pylist()
    if instance["repo"] != "pytest-dev/pytest" or instance["base_commit"] != pin["commit"]:
        raise ValueError(f"Unexpected repository or revision for {case}.")
    payload = (json.dumps(instance, ensure_ascii=False, indent=2) + "\n").encode()
    checked(runtime / "private" / f"{case}.json", pin["instance_sha"], data=payload)
    checked(runtime / "archives" / f"{case}.tar.gz", pin["archive_sha"],
            url=None if offline else SOURCE + pin["commit"])
    print(f"Verified {case} | input, archive and offline wheels matched.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--case", choices=sorted(PINS), default=CASE, help=f"Default: {CASE}")
    parser.add_argument("--offline", action="store_true", help="Use only local archives and dataset")
    args = parser.parse_args()
    prepare(args.runtime, args.case, offline=args.offline)
