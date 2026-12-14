"""Paired, whole-ticket comparison. Neither model votes nor test counts choose the winner."""

from __future__ import annotations

from collections import Counter

from .analyzer import signals
from .policy import fingerprint


def summarize(run: dict) -> dict:
    """Keep an audit pointer plus metrics; no candidate files or output in the journal."""
    agent = run["agent"] or {}
    verify = run["verification"] or {}
    task = agent.get("task", {})
    usage = agent.get("usage") or {}
    return {
        "case": run["case_id"], "run_id": run["run_id"], "status": run["status"],
        "policy": run["policy"], "case_hash": run["fingerprint"], "kind": run["kind"],
        "provider": agent.get("provider"), "model": agent.get("model"),
        "injected_sha256": agent.get("injected_sha256"),
        "permissions": agent.get("permission_mode"), "agent_status": agent.get("status"),
        "suite": verify.get("suite_sha256"), "failed": verify.get("failed", []),
        "cost_usd": agent.get("cost_usd"), "duration_ms": agent.get("duration_ms"),
        "approvals": agent.get("approvals"), "approval_ms": task.get("phase_ms", {}).get("approval", 0),
        "calls": sum(task.get("counts", {}).values()), "input_tokens": usage.get("input_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0),
        "output_tokens": usage.get("output_tokens"), "signals": signals(run),
        **run["experiment"],
    }


def eligible(row: dict) -> bool:
    info = row["signals"]
    return (row["kind"] == "agent" and row["agent_status"] == "success"
            and row["status"] in ("pass", "fail") and bool(row["suite"])
            and info["category"] in {"verified", "no_artifact_change", "public_check_ok_acceptance_failed",
                                     "acceptance_failed"}
            and (row["status"] == "pass") == (info["category"] == "verified")
            and bool(info["tests"]) and (info["passed"] == info["tests"]) == (row["status"] == "pass")
            and bool(row["failed"]) == (row["status"] == "fail") and row["permissions"] == "default"
            and bool(row["model"]) and bool(row["provider"])
            and row["injected_sha256"] == row["policy"]["sha256"] == fingerprint(row["policy"]["id"]))


def totals(rows: list[dict]) -> dict:
    metrics = {}
    for key in ("duration_ms", "approval_ms", "approvals", "calls", "cost_usd", "input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"):
        values = [r[key] for r in rows]
        metrics[key] = sum(values) if values and None not in values else None
    return dict(metrics, attempts=len(rows), statuses=dict(Counter(r["status"] for r in rows)),
                passed=sum(r["status"] == "pass" for r in rows))


def decide(rows: list[dict], groups: dict[str, list[str]], a: str, b: str, repeats: int) -> dict:
    """Reject incomplete, mixed, or mismatched pairs before comparing any score."""
    index = {(r["split"], r["case"], r["repeat"], r["policy"]["id"]): r for r in rows}
    plan = {(s, name, i, p) for s, names in groups.items() for name in names
            for i in range(repeats) for p in (a, b)}
    report = {
        "parent": a, "candidate": b, "planned_per_arm": len(plan) // 2, "cases": [],
        "arms": {p: totals([r for r in rows if r["policy"]["id"] == p]) for p in (a, b)},
        "decision": "inconclusive", "reason": "missing, duplicate or invalid run",
    }
    if (not plan or a == b or set(index) != plan or len(rows) != len(plan)
            or len(set(r["run_id"] for r in rows)) != len(rows) or not all(map(eligible, rows))):
        return report
    if any(len({r[key] for r in rows}) != 1 for key in ("model", "provider", "round", "experiment_id")):
        return dict(report, reason="runtime changed")
    gain = 0
    regressed = False
    for split, names in groups.items():
        for name in names:
            left, right = ([index[split, name, i, p] for i in range(repeats)] for p in (a, b))
            if len({(r["case_hash"], r["suite"], r["signals"]["tests"]) for r in left + right}) != 1:
                return dict(report, reason="snapshot or test coverage changed")
            passes = [sum(r["status"] == "pass" for r in arm) for arm in (left, right)]
            # Even a higher total cannot compensate for breaking a previously stable check.
            before, after = ({case for r in arm for case in r["failed"]} for arm in (left, right))
            delta = passes[1] - passes[0]
            if split != "regression":
                gain += delta
            regressed |= delta < 0 or bool(after - before)
            report["cases"].append({
                "case": name, "split": split, "passes": passes, "repeats": repeats,
                "new_failures": sorted(after - before), "resolved": sorted(before - after),
            })
    if regressed:
        return dict(report, decision="reject", reason="regression")
    if gain <= 0:
        return dict(report, decision="keep", reason="no improvement")
    return dict(report, decision="accept", reason="more verified tasks with no observed regression")
