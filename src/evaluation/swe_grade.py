"""Offline SWE-bench 5.0.2 scoring for pinned pytest and Django fixtures.

Run with the separate verifier Python. Only an immutable image, the task's
eval script and a diff enter the disposable container. No host mounts.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
from importlib.metadata import version
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import time
from uuid import uuid4

from .swe_hard_cases import CASES

CASE = "pytest-dev__pytest-5262"
INSTANCE_SHA = "d973df84da5cde659004d1cd581fd40b49a7bea90cfe444d3530cbf2d2022ddd"
ARCHIVE_SHA = "379da9a0ab35a61997ae368d221b28b00d3c3e359d877dcf2c886331c8f01a6d"
IMAGE = "sha256:0d6480e4b7519e81cdc8359fedfeb5389e1949f31a8bc9da7869b0d66a7ce2a4"
_PINS = {
    **CASES,
    CASE: dict(instance_sha=INSTANCE_SHA, image_id=IMAGE, commit="58e6a09db49f34886ff13f3b7520dd0bcd7063cd"),
}
HARNESS = "5.0.2"
GROUPS = ("FAIL_TO_PASS", "PASS_TO_PASS")
WHEELS = {
    "packaging-23.1": "994793af429502c4ea2ebf6bf664629d07c1a9fe974af92966e4b8d2df7edc61",
    "setuptools_scm-7.1.0": "73988b6d848709e2af142aa48c986ea29592bbcfca5375678064708205253d8e",
    "setuptools-68.0.0": "11e52c67415a381d10d6b462ced9cfb97066179f0e871399e006c4ab101fc85f",
    "tomli-2.0.1": "939de3e7a6161af0c887ef91b7d41a53e7c5a1ca976325f429cb46ea9bc30ecc",
    "typing_extensions-4.7.1": "440d5dd3af93b060174bf433bccd69b0babc3b15b1a8dca43789fd7f61514b36",
    "wheel-0.44.0": "2376a90c98cc337d18623527a97c31797bd02bad0033d41547043a1cbfbe448f",
}

# Argv is fixed. Content is delivered through stdin as bytes, not shell syntax.
_RUN = """
set -eu
git diff --quiet "$2" -- || exit 91
export PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/wheels PIP_DISABLE_PIP_VERSION_CHECK=1
mkdir -p /tmp/wheels
head -c "$3" | tar -xf - -C /tmp/wheels
head -c "$1" > /tmp/prediction.diff
cat > /eval.sh
if [ "$1" != 0 ]; then git apply --verbose /tmp/prediction.diff || exit 92; fi
exec /bin/bash /eval.sh 2>&1
"""


def load_instance(path: Path, *, expected: str | None = CASE) -> dict:
    """Select by bytes before parsing. The original pilot accepts only its own row."""
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    matches = [key for key, pin in _PINS.items() if digest == pin["instance_sha"]]
    if len(matches) != 1 or (expected is not None and matches[0] != expected):
        raise ValueError("Unexpected instance file. Use a pinned SWE-bench fixture.")
    case = matches[0]
    row = json.loads(data)
    if row["instance_id"] != case or row["base_commit"] != _PINS[case]["commit"]:
        raise ValueError("Pinned instance ID or base commit mismatch")
    return row


def wheel_bundle(folder: Path) -> bytes:
    # pip install -e . in the upstream script builds in an isolated environment.
    # Carry only checked wheels, never other files from the host directory.
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as bundle:
        for stem, expected in WHEELS.items():
            name = stem + "-py3-none-any.whl"
            data = (folder / name).read_bytes()
            if sha256(data).hexdigest() != expected:
                raise ValueError(f"Unexpected wheel: {name}")
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            bundle.addfile(entry, io.BytesIO(data))
    return stream.getvalue()


def _run(script: str, commit: str, patch: bytes, log: Path, timeout: int, bundle: bytes, *, image=IMAGE):
    name = "claw-swe-" + uuid4().hex
    cmd = ["docker", "run", "--rm", "-i", "--name", name, "--pull=never", "--network", "none",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--cpus", "2",
           "--memory", "2g", "--pids-limit", "256", "--workdir", "/testbed",
           "--entrypoint", "/bin/bash", image, "-c", _RUN, "swe", str(len(patch)), commit, str(len(bundle))]
    with log.open("xb") as out:
        try:
            proc = subprocess.run(cmd, input=bundle + patch + script.encode(), stdout=out,
                                  stderr=subprocess.STDOUT, timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            # Only stop this invocation's randomly named, auto-removed container.
            subprocess.run(["docker", "stop", "-t", "1", name], timeout=20, capture_output=True)
            raise
    if proc.returncode:
        raise ValueError(f"Container exit {proc.returncode}. Check {log.name}.")


def _counts(report: dict, targets: dict, statuses: dict) -> dict:
    if not report.get("patch_successfully_applied") or not report.get("tests_status"):
        raise ValueError("Official grader found no valid test run.")
    passed = 0
    failed, skipped = [], []
    result = {}
    for group in GROUPS:
        items = report["tests_status"][group]
        good, bad = items["success"], items["failure"]
        if not targets[group] or Counter(good + bad) != Counter(targets[group]):
            raise ValueError("Incomplete report")
        if any(name not in statuses for name in targets[group]):
            raise ValueError("Expected test missing in parsed output")
        result[group.lower()] = dict(passed=len(good), total=len(targets[group]))
        passed += len(good)
        failed.extend(bad)
        skipped.extend(t for t in targets[group] if statuses[t] == "SKIPPED")
    if report["resolved"] != (not failed):
        raise ValueError("Invalid resolution status")
    return dict(result, passed=passed, tests=passed + len(failed), failed=failed, skipped=skipped,
                resolved=report["resolved"], verdict="fail" if failed else "pass")


def _check_django_run(output: str) -> None:
    # The upstream script does not use 'set -e'. A broken install can otherwise
    # fall through to the preinstalled package, and the final git reset can exit 0.
    setup, start, tail = output.partition(">>>>> Start Test Output")
    tests, end, _ = tail.partition(">>>>> End Test Output")
    if not re.search(r"^Successfully installed (?:\S+ )*django-\S+", setup, re.I | re.M):
        raise ValueError("Offline editable install failed for Django. Check test_output.txt.")
    if not start or not end or not re.search(r"^Ran [1-9]\d* tests? in ", tests, re.M):
        raise ValueError("No completed Django test run in test output")


def grade(instance: Path, patch: str, out: Path, timeout: int = 240) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    result = dict(verdict="error", harness=HARNESS)
    try:
        row = load_instance(instance, expected=None)
        case = row["instance_id"]
        pin = _PINS[case]
        image = pin["image_id"]
        result.update(instance_id=case, image_id=image)
        if version("swebench") != HARNESS:
            raise ValueError("Use the pinned verifier environment")
        from swebench.harness.grading import get_eval_report, get_logs_eval, parse_test_exit_code
        from swebench.harness.utils import make_test_spec

        spec = make_test_spec(row)
        data = b"" if patch == "baseline" else (
            row["patch"].encode() if patch == "gold" else Path(patch).read_bytes())
        if len(data) > 1024 * 1024:
            raise ValueError("Patch exceeds 1 MiB")
        pred = {"instance_id": case, "model_patch": data.decode("utf-8")}
        bundle = wheel_bundle(instance.parent.parent / "wheels")
        suite = HARNESS + image + pin["instance_sha"] + spec.eval_script + _RUN + json.dumps(WHEELS, sort_keys=True)
        result.update(patch_sha256=sha256(data).hexdigest(), baseline=not data,
                      suite_sha256=sha256(suite.encode()).hexdigest())
        log = out / "test_output.txt"
        _run(spec.eval_script, row["base_commit"], data, log, timeout, bundle, image=image)
        output = log.read_text(encoding="utf-8")
        django = row.get("repo") == "django/django"
        if django:
            _check_django_run(output)
        elif "Successfully installed pytest-" not in output:
            raise ValueError("Offline editable install failed. Check test_output.txt.")
        report = get_eval_report(spec, pred, str(log), True)
        (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        statuses, valid = get_logs_eval(spec, str(log))
        code = parse_test_exit_code(output)
        result.update(test_exit=code)
        if not valid or code not in (0, 1):
            raise ValueError("No valid test exit code or output")
        counts = _counts(report[case], row, statuses)
        if django and (counts["skipped"] or counts["resolved"] != (code == 0)):
            raise ValueError("Skipped Django targets or inconsistent test exit code")
        result.update(counts)
    except (OSError, ImportError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)[:300]
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    (out / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--instance", type=Path, required=True)
    p.add_argument("--patch", required=True, help="baseline, gold or a UTF-8 diff file")
    p.add_argument("--out", type=Path, required=True, help="new directory")
    args = p.parse_args()
    if args.out.exists():
        p.error("Choose a fresh result directory")
    result = grade(args.instance, args.patch, args.out)
    print(json.dumps(result))
    return {"pass": 0, "fail": 1, "error": 2}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
