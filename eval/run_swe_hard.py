"""Small, explicit SWE-bench trials. One disposable workspace per attempt."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from src.evaluation.cases import digest, now, runner_version, write_json
from src.evaluation.swe_artifact import build_prompt, extract_workspace, export_patch
from src.evaluation.swe_grade import load_instance, wheel_bundle
from src.evaluation.swe_hard_cases import CASES
from src.evaluation.swe_pilot import _read
from src.evaluation.swe_worker import run_swe_agent
from src.evolution import policy, selector, analyzer
from src.services.pricing import is_known_pricing

SETTINGS = dict(provider="deepseek", model="deepseek-flash", max_turns=24, timeout=300)
BUDGET = 0.10  # estimated, checked between calls
ACTIONS = ("siblings", "flow", "scope", "boundary", "defaults", "focus")
DEVELOPMENT = ["6197"]
VALIDATION = ["5787", "5631"]


def inputs(runtime, number):
    name = "pytest-dev__pytest-" + number
    pin = CASES[name]
    row = load_instance(runtime / "private" / (name+".json"), expected=name)
    archive = runtime / "archives" / (name+".tar.gz")
    if digest(archive.read_bytes()) != pin["archive_sha"]:
        raise ValueError("Archive mismatch")
    controls = [_read(runtime / "reports" / f"hard-{number}-{arm}" / "result.json")
                for arm in ("baseline", "gold")]
    n, stable = pin["counts"]
    for good, item in enumerate(controls):
        if (item["instance_id"] != name or item["image_id"] != pin["image_id"]
                or item["verdict"] != ("pass" if good else "fail") or item["test_exit"] != 1-good
                or item["patch_sha256"] != digest(row["patch"].encode() if good else b"")
                or item["skipped"] or item["pass_to_pass"] != dict(passed=stable, total=stable)
                or item["fail_to_pass"] != dict(passed=good*n, total=n)
                or item["suite_sha256"] != controls[0]["suite_sha256"]):
            raise ValueError("Uncalibrated fixture " + name)
    return name, archive, build_prompt(row), controls[0]["suite_sha256"]


def freeze(runtime, folder):
    wheel_bundle(runtime / "wheels")
    runner = runner_version()
    if runner.get("revision_incomplete") or not is_known_pricing(SETTINGS["model"]):
        raise ValueError("Runner or pricing unavailable")
    plan = dict(settings=SETTINGS, budget_usd=BUDGET, runner=runner, cases={},
                rules={a: policy.fingerprint(a) for a in ("base", *ACTIONS)})
    for number in DEVELOPMENT + VALIDATION:
        name, _, prompt, suite = inputs(runtime, number)
        pin = CASES[name]
        if pin["split"] != ("dev" if number in DEVELOPMENT else "validation"):
            raise ValueError("Unexpected split")
        plan["cases"][number] = dict(pin, suite=suite, prompt=digest(prompt.encode()))
    # An optional reviewed amendment preserves the original baseline plan.
    path = folder / "plan.json"
    if (folder / "amendment.json").exists():
        amended = _read(folder / "amendment.json")
        prior = _read(path)
        if (prior != amended["original"] or amended["revision"] != plan
                or prior["cases"] != plan["cases"] or prior["settings"] != plan["settings"]
                or prior["rules"]["base"] != plan["rules"]["base"]):
            raise ValueError("Experiment amendment mismatch")
        return plan
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=False)
        write_json(path, plan)
    elif _read(path) != plan:
        raise ValueError("Experiment inputs or agent changed")
    return plan


def remaining(folder):
    total = 0.0
    for start in folder.glob("*/start.json"):
        receipt = start.parent / "cost.json"
        if not receipt.exists():
            raise ValueError(f"Unfinished or unknown spend at {start.parent}")
        cost = _read(receipt)["usd"]
        if type(cost) not in (float, int) or not math.isfinite(cost) or cost < 0:
            raise ValueError("Unknown cost")
        total += cost
    print(f"Spent so far: USD {total:.8f}", flush=True)
    if total >= BUDGET:
        raise ValueError("Cumulative estimate reached. No more calls.")


def attempt(runtime, folder, number, arm, repeat=0):
    name, archive, prompt, suite = inputs(runtime, number)
    pin = CASES[name]
    dest = folder / f"{number}-{arm}-{repeat}"
    if (dest / "run.json").exists():
        return _read(dest / "run.json")
    remaining(folder)
    print(f"Trial {dest.name}", flush=True)
    dest.mkdir()
    original, work = dest / "orig", dest / "work"
    if extract_workspace(archive, original) != extract_workspace(archive, work):
        raise ValueError("Worktree mismatch")
    write_json(dest / "start.json", dict(started=now(), arm=arm, number=number, repeat=repeat))
    agent = run_swe_agent(work, prompt, dict(SETTINGS, policy=arm))
    write_json(dest / "cost.json", dict(usd=agent.get("cost_usd"), status=agent.get("status")))
    patch = dest / "prediction.diff"
    changed = export_patch(original, work, patch)
    if (agent.get("status") not in ("success", "error_max_turns")
            or agent.get("injected_sha256") != policy.fingerprint(arm)):
        raise ValueError(f"Invalid run, no policy evidence: {agent.get('status')} in {dest}")
    cmd = [str(runtime / "venv/Scripts/python.exe"), "-B", "-X", "utf8", "-m", "src.evaluation.swe_grade",
           "--instance", str(runtime / "private" / (name+".json")), "--patch", str(patch),
           "--out", str(dest / "grade")]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL)
    verify = _read(dest / "grade/result.json")
    if (proc.returncode not in (0, 1) or verify["suite_sha256"] != suite
            or verify["patch_sha256"] != digest(patch.read_bytes()) or verify["instance_id"] != name
            or verify["verdict"] != ("fail" if proc.returncode else "pass")):
        raise ValueError("Verification error in " + str(dest))
    run = dict(case_id=name, run_id=uuid4().hex[:12], status=verify["verdict"], kind="agent",
               policy=dict(id=arm, sha256=policy.fingerprint(arm)), fingerprint=pin["archive_sha"],
               agent=agent, verification=verify, changed=changed, finished=now(),
               experiment=dict(experiment_id=folder.name, split=pin["split"], round=1, repeat=repeat, parent="base"))
    write_json(dest / "run.json", run)
    print(f"{dest.name} | {verify['verdict']} {verify['passed']}/{verify['tests']} | "
          f"USD {agent.get('cost_usd')} | eligible={selector.eligible(selector.summarize(run))}", flush=True)
    return run


def checked(folder, number, arm, repeat=0, *, strict=True):
    dest = folder / f"{number}-{arm}-{repeat}"
    run = _read(dest / "run.json")
    plan = _read(folder / "plan.json")
    pin = plan["cases"][number]
    row = selector.summarize(run)
    result = run["verification"]
    if ((strict and not selector.eligible(row)) or row["provider"] != SETTINGS["provider"]
            or row["model"] != SETTINGS["model"] or row["policy"]["id"] != arm
            or row["injected_sha256"] != policy.fingerprint(arm) or row["permissions"] != "default"
            or row["status"] != result["verdict"]
            or row["repeat"] != repeat or row["case"] != "pytest-dev__pytest-" + number
            or row["case_hash"] != pin["archive_sha"] or row["split"] != pin["split"]
            or row["suite"] != pin["suite"] or result["tests"] != sum(pin["counts"])
            or result != _read(dest / "grade/result.json")
            or digest((dest / "prediction.diff").read_bytes()) != result["patch_sha256"]):
        raise ValueError("Invalid or incomparable evidence: " + str(dest))
    return run


def dev_process_evidence(folder, number):
    # Explicitly separate non-delivery from a submitted, incorrect patch.
    # No timeout, denied operation, API error or test outcome can trigger this.
    if number not in DEVELOPMENT:
        raise ValueError("Development only")
    source = folder / f"{number}-base-0"
    agent = _read(source / "reply.json")
    tools = agent["traces"]
    if (CASES["pytest-dev__pytest-" + number]["split"] != "dev"
            or agent["status"] != "error_max_turns" or agent["turns"] != SETTINGS["max_turns"]
            or agent["model"] != SETTINGS["model"] or agent["provider"] != SETTINGS["provider"]
            or agent["injected_sha256"] != policy.fingerprint("base")
            or agent["denials"] or agent["permission_mode"] != "default"
            or (source / "prediction.diff").read_bytes()
            or agent["task"]["counts"] != {"success": len(tools)} or not tools
            or any(t["status"] != "success" or t.get("file_written")
                   or t["tool_name"] not in {"Read", "Glob", "Grep"} for t in tools)):
        raise ValueError("Not a confirmed read-only turn exhaustion")
    return dict(run_id=digest(agent["session_id"].encode())[:12], case_alias="dev-search",
                category="all turns used for investigation, zero edits submitted",
                turns=agent["turns"], successful_read_only_calls=len(tools),
                goal="Produce a verified patch within the same number of turns. No timeouts or denials.")


def suggest(runtime, folder):
    from src.evolution import proposer
    from src.services.pricing import compute_cost

    dest = folder / "propose"
    if (dest / "proposal.json").exists():
        return _read(dest / "proposal.json")
    evidence = []
    for i, number in enumerate(DEVELOPMENT):
        source = folder / f"{number}-base-0/run.json"
        if not source.exists() or _read(source)["agent"]["status"] == "error_max_turns":
            evidence.append(dev_process_evidence(folder, number))
            continue
        run = checked(folder, number, "base")
        if run["status"] != "fail":
            continue
        # Only de-identified development signals. Never expose a failure name,
        # grader text, candidate diff or an evaluation issue to the proposer.
        text = inputs(runtime, number)[2].split("Public issue:\n", 1)[1]
        item = analyzer.evidence(run, f"dev-{i+1}", analyzer.topics(text))
        v = run["verification"]
        item.update(goal_checks_missed=v["fail_to_pass"]["total"] - v["fail_to_pass"]["passed"],
                    regression_checks_lost=v["pass_to_pass"]["total"] - v["pass_to_pass"]["passed"],
                    mode="static reading and editing only; no execution tools. Verification runs externally.")
        evidence.append(item)
    if not evidence:
        raise ValueError("No failed development repair. No policy proposed.")
    choices = {k: policy.RULES[k] for k in ACTIONS}
    remaining(folder)
    dest.mkdir()
    write_json(dest / "start.json", dict(started=now(), evidence=evidence, choices=choices))
    answer = proposer.propose(provider=SETTINGS["provider"], model=SETTINGS["model"],
                              evidence=evidence, choices=choices, history=[])
    cost = compute_cost(SETTINGS["model"], answer["usage"]) if answer["usage"] else None
    write_json(dest / "cost.json", dict(usd=cost))
    write_json(dest / "proposal.json", dict(answer, cost_usd=cost, ended=now()))
    return answer


def candidate(folder):
    answer = _read(folder / "propose/proposal.json")
    key = answer["policy_id"]
    if key not in ACTIONS:
        raise ValueError("No approved candidate selected.")
    return key


def compare(folder, numbers, repeats):
    arm = candidate(folder)
    rows, groups = [], {}
    for number in numbers:
        case = "pytest-dev__pytest-" + number
        split = CASES[case]["split"]
        groups.setdefault(split, []).append(case)
        for repeat in range(repeats):
            for key in ("base", arm):
                # Preserve anomalous attempts. The selector must return
                # inconclusive for these rather than silently dropping them.
                rows.append(selector.summarize(checked(folder, number, key, repeat, strict=False)))
    if len(groups) != 1:
        raise ValueError("Development replays must be separate from validation.")
    result = selector.decide(rows, groups, "base", arm, repeats)
    excluded = [dict(case=r["case"], policy=r["policy"]["id"], repeat=r["repeat"],
                     agent_status=r["agent_status"], category=r["signals"]["category"])
                for r in rows if not selector.eligible(r)]
    record = dict(runs=rows, comparison=result, split=next(iter(groups)), excluded=excluded, deployed=False)
    output = folder / ("compare-" + "-".join(numbers) + f"-x{repeats}.json")
    if not output.exists():
        write_json(output, record)
    elif _read(output) != record:
        raise ValueError("A previous comparison changed.")
    print(json.dumps(result, ensure_ascii=False))
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--case", choices=DEVELOPMENT+VALIDATION)
    parser.add_argument("--action", choices=("base", "propose", "candidate", "compare"), default="base")
    parser.add_argument("--repeat", type=int, choices=(0, 1, 2), default=0)
    args = parser.parse_args()
    runtime = args.runtime.resolve()
    folder = runtime / "hard" / "exp01"
    plan = freeze(runtime, folder)
    if args.action == "compare":
        compare(folder, [args.case] if args.case else VALIDATION, args.repeat + 1)
    elif not args.live:
        print(json.dumps(plan, indent=2))
    elif args.action == "propose":
        print(json.dumps(suggest(runtime, folder), ensure_ascii=False))
    else:
        if not args.case:
            parser.error("--case required for a live attempt")
        arm = "base" if args.action == "base" else candidate(folder)
        attempt(runtime, folder, args.case, arm, args.repeat)


if __name__ == "__main__":
    main()
