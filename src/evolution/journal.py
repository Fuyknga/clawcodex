"""Local experiment checkpoints, separate from normal sessions and immutable eval runs."""

from __future__ import annotations

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from src.evaluation.cases import now, read_file, store, write_json


def directory(experiment_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", experiment_id):
        raise ValueError("Expected a 12-character experiment ID.")
    path = store() / ".evolution" / experiment_id
    if path.resolve() != path:
        raise ValueError("Experiment directory cannot be a link.")
    return path


def read(experiment_id: str | None = None) -> dict:
    if not experiment_id:
        candidates = [p for p in (store() / ".evolution").glob("*/state.json")
                      if re.fullmatch("[0-9a-f]{12}", p.parent.name) and p.resolve() == p]
        if not candidates:
            raise ValueError("No experiments yet.")
        experiment_id = max(candidates, key=lambda p: p.stat().st_mtime_ns).parent.name
    state = json.loads(read_file(directory(experiment_id) / "state.json", 32 << 20))
    if state["schema"] != 1 or state["id"] != experiment_id:
        raise ValueError("Invalid experiment checkpoint.")
    return state


def save(state: dict) -> None:
    path = directory(state["id"])
    state["updated"] = now()
    with TemporaryDirectory(dir=path, prefix=".save-") as tmp:
        new = Path(tmp) / "state.json"
        write_json(new, state)
        new.replace(path / "state.json")
