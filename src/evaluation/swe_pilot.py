"""Fixed, single-case validation pilot. Generation and scoring are separate operations."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from src.evolution import policy, selector
from .cases import digest, now, read_file, runner_version, write_json
from .swe_artifact import build_prompt, export_patch, extract_workspace
from .swe_grade import ARCHIVE_SHA, CASE, HARNESS, IMAGE, load_instance, wheel_bundle

POLICIES = ("base", "siblings")
SETTINGS = dict(provider="deepseek", model="deepseek-flash", max_turns=12, timeout=240)


def register(ops):
    p = ops.add_parser("swe", help="Preview, generate or score a pinned pytest-5262 validation pair.")
    p.add_argument("--runtime", type=Path, required=True, help="Trusted prepared pilot directory")
    op = p.add_mutually_exclusive_group()
    op.add_argument("--live", action="store_true", help="Spend API credits on two fresh static repairs")
    op.add_argument("--score", type=Path, help="Grade an existing pair in offline Docker containers")
    p.add_argument("--budget-usd", type=float, default=0.10, help="Estimated spend stop between attempts")
    p.add_argument("--json", action="store_true")


def _read(path):
    return json.loads(read_file(path, 4 << 20))


def _calibration(runtime, gold_hash):
    controls = [_read(runtime / "reports" / ("cal-" + name) / "result.json")
                for name in ("baseline", "gold")]
    for item, status, passed, expected in zip(controls, ("fail", "pass"), (108, 109), (digest(b""), gold_hash)):
        if (item["instance_id"] != CASE or item["verdict"] != status or item["image_id"] != IMAGE
                or item["patch_sha256"] != expected or item["test_exit"] != int(status == "fail")
                or item["harness"] != HARNESS or item["tests"] != 109 or item["passed"] != passed
                or item["pass_to_pass"] != {"total": 108, "passed": 108}
                or item["fail_to_pass"] != {"total": 1, "passed": passed - 108}
                or item["skipped"] or item["baseline"] != (status == "fail")):
            raise ValueError("Check the original and gold controls before using the model.")
    if not controls[0]["suite_sha256"] or controls[0]["suite_sha256"] != controls[1]["suite_sha256"]:
        raise ValueError("Controls must share the same verifier.")
    return controls[0]["suite_sha256"]


def _prepare(runtime):
    instance = runtime / "private" / f"{CASE}.json"
    row = load_instance(instance)
    prompt = build_prompt(row)
    archive = runtime / "archives" / f"{CASE}.tar.gz"
    if digest(read_file(archive, 16 << 20)) != ARCHIVE_SHA:
        raise ValueError("Source archive changed.")
    wheel_bundle(runtime / "wheels")
    suite = _calibration(runtime, digest(row["patch"].encode()))
    runner = runner_version()
    if runner.get("revision_incomplete"):
        raise ValueError("Cannot fingerprint the runner")
    plan = dict(case=CASE, split="validation", policies={p: policy.fingerprint(p) for p in POLICIES},
                settings=SETTINGS, runner=runner, archive=ARCHIVE_SHA, prompt=digest(prompt.encode()),
                suite=suite, tool_profile="static-source-only", max_attempts=2)
    return plan, archive, prompt


def _generate(runtime, plan, archive, prompt, budget):
    from src.services.pricing import is_known_pricing
    from .swe_worker import run_swe_agent

    if not is_known_pricing(SETTINGS["model"]) or not 0 < budget <= 0.10:
        raise ValueError("Expected known pricing and a positive pilot budget up to 0.10 USD.")
    folder = runtime / "pairs" / uuid4().hex[:10]
    folder.mkdir(parents=True, exist_ok=False)
    write_json(folder / "plan.json", dict(plan=plan, budget_usd=budget, started=now()))
    print(f"Pair directory: {folder}", file=sys.stderr, flush=True)
    manifest = extract_workspace(archive, folder / "original")
    write_json(folder / "files.json", manifest)
    spent = 0.0
    receipts = []
    for arm in POLICIES:
        if spent >= budget or runner_version() != plan["runner"]:
            raise ValueError(f"Stopped before {arm}: budget reached or runner changed. See {folder}")
        run_dir = folder / arm
        work = run_dir / "work"
        if extract_workspace(archive, work) != manifest:
            raise ValueError("Mismatched source copy")
        started = now()
        report = run_swe_agent(work, prompt, dict(SETTINGS, policy=arm))
        patch = run_dir / "prediction.diff"
        changed = export_patch(folder / "original", work, patch)
        receipt = dict(arm=arm, started=started, ended=now(), agent=report, changed=changed,
                       patch_sha256=digest(patch.read_bytes()), run_id=uuid4().hex[:12])
        write_json(run_dir / "attempt.json", receipt)
        cost = report.get("cost_usd")
        print(f"{arm}: {report.get('status')} | files {len(changed)} | estimated USD {cost}",
              file=sys.stderr, flush=True)
        receipts.append(dict(policy=arm, cost_usd=cost, changed=changed, status=report.get("status")))
        if (report.get("status") != "success" or report.get("injected_sha256") != plan["policies"][arm]
                or report.get("provider") != SETTINGS["provider"] or report.get("model") != SETTINGS["model"]
                or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0):
            raise ValueError(f"Attempt, policy, model or cost unavailable. Check {run_dir / 'attempt.json'}")
        spent += cost
    return dict(folder=str(folder), attempts=receipts, estimated_usd=spent)


def _verify(runtime, patch, output):
    python = runtime / "venv" / "Scripts" / "python.exe"
    cmd = [str(python), "-B", "-X", "utf8", "-m", "src.evaluation.swe_grade",
           "--instance", str(runtime / "private" / f"{CASE}.json"), "--patch", str(patch),
           "--out", str(output)]
    proc = subprocess.run(cmd, cwd=Path(__file__).resolve().parents[2], stdout=subprocess.DEVNULL)
    result = _read(output / "result.json")
    if proc.returncode not in (0, 1) or result["verdict"] != ("pass" if proc.returncode == 0 else "fail"):
        raise ValueError(f"Verifier error, see {output}")
    return result


def _score(runtime, plan, folder):
    if folder.parent != (runtime / "pairs").resolve():
        raise ValueError("Choose a pair from this runtime.")
    saved = _read(folder / "plan.json")["plan"]
    # A frozen diff can be rescored after the worker code has changed. Keep
    # the generation revision separate from the current scoring revision.
    if saved != dict(plan, runner=saved["runner"]):
        raise ValueError("Incompatible policy, inputs or verifier.")
    attempts = {}
    for arm in POLICIES:
        attempt = _read(folder / arm / "attempt.json")
        patch = folder / arm / "prediction.diff"
        if attempt["arm"] != arm or digest(read_file(patch, 1 << 20)) != attempt["patch_sha256"]:
            raise ValueError("Candidate changed since generation.")
        if any(attempt["agent"].get(k) != plan["settings"][k] for k in ("model", "provider")):
            raise ValueError("Agent differs from the generation plan.")
        attempts[arm] = attempt, patch
    score = folder / ("score-" + uuid4().hex[:8])
    score.mkdir()
    print(f"Scoring directory: {score}", file=sys.stderr, flush=True)
    rows = []
    for arm, (attempt, patch) in attempts.items():
        result = _verify(runtime, patch, score / arm)
        if (result["suite_sha256"] != plan["suite"] or result["patch_sha256"] != attempt["patch_sha256"]
                or result["tests"] != 109):
            raise ValueError("Candidate or test conditions do not match the calibrated suite")
        run = dict(case_id=CASE, run_id=attempt["run_id"], status=result["verdict"], kind="agent",
                   policy=dict(id=arm, sha256=plan["policies"][arm]), fingerprint=ARCHIVE_SHA,
                   agent=attempt["agent"], verification=result, changed=attempt["changed"],
                   experiment=dict(experiment_id=folder.name, round=1, repeat=0, split="validation", parent="base"))
        rows.append(selector.summarize(run))
        print(f"{arm}: {result['verdict']} | {result['passed']}/{result['tests']}", file=sys.stderr, flush=True)
    decision = selector.decide(rows, {"validation": [CASE]}, *POLICIES, 1)
    data = dict(folder=str(score), runs=rows, comparison=decision, deployed=False, finished=now(),
                generation_runner=saved["runner"], scoring_runner=plan["runner"])
    write_json(score / "comparison.json", data)
    return data


def dispatch(args):
    runtime = args.runtime.resolve(strict=True)
    plan, archive, prompt = _prepare(runtime)
    if args.live:
        data = _generate(runtime, plan, archive, prompt, args.budget_usd)
        return data, f"Generated only. Grade with --score {data['folder']}", 0
    if args.score:
        data = _score(runtime, plan, args.score.resolve(strict=True))
        result = data["comparison"]
        return data, f"{result['decision']}: {result['reason']} (single validation pair, no deployment)", (
            2 if result["decision"] == "inconclusive" else 0)
    return plan, (f"Preview only · {CASE} · base vs siblings · two independent static repairs\n"
                  f"Calibration OK · {plan['suite'][:12]} · no model calls or containers started"), 0
