"""Frozen, distinct task groups and local reference checks for the bundled lab."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from src.evaluation.cases import case_path, inputs, read_file, snapshot
from src.evaluation.snapshot import copy_workspace, inspect_workspace
from src.evaluation.verifier import verify

LAB = Path(__file__).resolve().parents[2] / "eval" / "policy_lab"
SPLITS = ("dev", "validation", "regression", "holdout")


def groups(path: Path | None = None) -> dict[str, list[str]]:
    data = json.loads(read_file(path or LAB / "suite.json", 65536).decode("utf-8-sig"))
    if not isinstance(data, dict) or set(data) != set(SPLITS):
        raise ValueError("Supply dev, validation, regression and holdout groups.")
    seen = set()
    for split in SPLITS:
        if not isinstance(data[split], list) or not data[split]:
            raise ValueError(f"Missing tasks for {split}.")
        for name in data[split]:
            case_path(name)
            if name in seen:
                raise ValueError("Each task must appear exactly once.")
            seen.add(name)
    return data


def _check(folder: Path, reference: bool) -> dict:
    with TemporaryDirectory(prefix="clawcodex-lab-") as scratch:
        work = Path(scratch) / "work"
        files = copy_workspace(folder / "work", work)
        if reference:
            for key in inspect_workspace(folder / "reference"):
                if key not in files:
                    raise ValueError(f"Unexpected reference file: {key}")
                (work / key).write_bytes(read_file(folder / "reference" / key, 2 << 20))
        script = work.parent / "acceptance.py"
        script.write_bytes(read_file(folder / "acceptance.py", 2 << 20))
        return verify(work, script)


def check_lab() -> dict:
    cases = []
    for split, names in groups().items():
        for name in names:
            before, after = (_check(LAB / name, ref) for ref in (False, True))
            ok = (before["verdict"] == "fail" and not before["skipped"] and after["verdict"] == "pass"
                  and before["suite_sha256"] == after["suite_sha256"])
            cases.append({"case": name, "split": split, "original": before, "reference": after, "ok": ok})
    return {"ok": all(c["ok"] for c in cases), "cases": cases}


def prepare(splits: dict, *, bundled: bool, provider: str, model: str) -> dict:
    """Freeze lab cases once or reuse exactly matching local snapshots. Never load reference/."""
    hashes = {}
    settings = None
    seen = set()
    for names in splits.values():
        for name in names:
            path = case_path(name)
            folder = LAB / name
            if bundled and not path.exists():
                snapshot(name, folder / "work", folder / "acceptance.py", provider=provider, model=model)
            data, prompt, verifier = inputs(name)
            if inspect_workspace(path / "work") != data["files"]:
                raise ValueError(f"Snapshot changed for {name}.")
            if bundled and (inspect_workspace(folder / "work") != data["files"]
                            or read_file(folder / "acceptance.py", 2 << 20) != verifier
                            or read_file(folder / "work" / "ticket.txt", 256 << 10).decode("utf-8-sig") != prompt):
                raise ValueError(f"Lab snapshot mismatch for {name}. Use a new CLAWCODEX_EVAL_DIR.")
            settings = settings or data["settings"]
            if (settings != data["settings"] or settings["permission_mode"] != "default"
                    or settings["provider"] != provider or settings["model"] != model):
                raise ValueError("Different model, permissions or budgets. Check snapshots or use a new CLAWCODEX_EVAL_DIR.")
            identity = (data["prompt_sha256"], tuple(sorted(data["files"].items())))
            if identity in seen:
                raise ValueError("Duplicate task contents in experiment.")
            seen.add(identity)
            hashes[name] = data["fingerprint"]
    return {"snapshots": hashes, "settings": settings}
