"""Independent verification for originals, candidate directories and live runs."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .agent import run_agent
from .cases import case_path, digest, inputs, now, runner_version, store, write_json
from .snapshot import copy_workspace
from .verifier import verify


def evaluate(name: str, *, candidate: Path | None = None, agent: bool = False, label: str = "",
             policy: str = "base", experiment: dict | None = None) -> dict:
    if agent and candidate is not None:
        raise ValueError("An agent run always starts from the snapshot.")
    if not agent and (policy != "base" or experiment is not None):
        raise ValueError("Policies only apply to agent runs.")
    if len(label) > 80 or not label.isprintable():
        raise ValueError("Label must have at most 80 printable characters.")
    data, prompt, verifier = inputs(name)
    settings = data["settings"]
    kind = "agent" if agent else "candidate" if candidate is not None else "baseline"
    run_id = uuid4().hex[:12]
    report = {
        "schema": 1, "case_id": name, "fingerprint": data["fingerprint"], "run_id": run_id,
        "created": now(), "kind": kind, "label": label or kind, "runner": runner_version(),
        "settings": settings, "agent": None, "verification": None, "changed": [],
    }
    runs = case_path(name) / "runs"
    if runs.resolve() != runs:
        raise ValueError("Invalid run storage path.")
    if candidate is not None and store().is_relative_to(candidate.resolve()):
        raise ValueError("The candidate cannot contain the evaluation store.")
    runs.mkdir(mode=0o700, exist_ok=True)
    with (TemporaryDirectory(prefix="clawcodex-case-") as tmp,
          TemporaryDirectory(dir=runs, prefix=".pending-") as pending):
        temp = Path(tmp)
        output = Path(pending) / run_id
        output.mkdir(mode=0o700)
        work = temp / "work"
        if copy_workspace(case_path(name) / "work", work) != data["files"]:
            raise ValueError("Workspace changed after capture.")
        if agent:
            # Only this explicit mode can spend tokens. The verifier is not
            # present in this directory or sent to the provider.
            from src.evolution.policy import fingerprint

            # Policy is the independent variable, never part of the frozen task.
            report["policy"] = {"id": policy, "sha256": fingerprint(policy)}
            if experiment:
                report["experiment"] = experiment
            result = run_agent(work, prompt, {**settings, "policy": policy})
            report["agent"] = result
            if result["status"] != "success":
                report["status"] = result["status"]
            else:
                # Preserve the attempt even if its output contains a link or
                # exceeds the capture budget. Never publish a partial tree.
                staged = Path(pending) / "artifact"
                try:
                    copy_workspace(work, staged)
                    staged.rename(output / "work")
                except (OSError, ValueError):
                    report.update(status="error", reason="artifact_capture_failed")
        if "status" not in report:
            # Check precisely the archived bytes. Tests can modify their own
            # copy without touching the original or saved agent output.
            folder = temp / "check"
            folder.mkdir()
            source = output / "work" if agent else candidate or work
            actual = copy_workspace(source, folder / "work")
            report["artifact_sha256"] = digest(json.dumps(actual, sort_keys=True).encode())
            original = data["files"]
            report["changed"] = sorted(
                key for key in actual.keys() | original.keys() if actual.get(key) != original.get(key)
            )
            script = folder / "acceptance.py"
            script.write_bytes(verifier)
            outcome = verify(folder / "work", script, timeout=settings["verify_timeout"])
            report["verification"] = outcome
            report["status"] = outcome["verdict"]
        write_json(output / "result.json", report)
        output.rename(runs / run_id)
    return report
