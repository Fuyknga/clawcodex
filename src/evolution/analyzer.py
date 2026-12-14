"""Compact, allowlisted signals. Never send a transcript or a test ID to the proposer."""

from __future__ import annotations

import re

from src.evaluation.cases import inputs
from src.evaluation.history import history

# Classify the public ticket locally. Unmatched tasks are intentionally generic.
_TOPICS = {
    "defaults": r"配置|默认|设置|零值|缺失|空值|关闭|开关|default|falsy|missing|config",
    "retry": r"断线|重试|重启|重复|幂等|重放|重发|retry|replay|duplicate|idempoten",
    "boundary": r"边界|跨页|分页|分组|重叠|区间|范围|时间|翻页|上限|page|boundar|range|limit",
    "siblings": r"字段|列名|多处|入口|导入|模板|导出|多个|字段名|field|column|import|export",
}


def topics(text: str) -> list[str]:
    return [k for k, regex in _TOPICS.items() if re.search(regex, text, re.I)] or ["other"]


def signals(run: dict) -> dict:
    agent = run.get("agent") or {}
    calls = agent.get("traces", [])
    counts = agent.get("task", {}).get("counts", {})
    checks = []
    unknown = 0
    # A finished write invalidates earlier checks. Overlapping checks are
    # inconclusive: they may have started against the previous contents.
    last_write = max((t.get("offset_ms", 0) + t.get("elapsed_ms", 0) for t in calls
                      if t.get("file_written")), default=None)
    for event in calls:
        if event.get("tool_name") != "Bash":
            continue
        kind = event.get("check_kind")
        if kind not in {"pytest", "unittest", "script"}:
            unknown += 1
            continue
        code = event.get("check_exit_code")
        checks.append({
            "kind": kind,
            "exit_code": code if type(code) is int else None,
            "after_write": last_write is not None and event.get("offset_ms", -1) >= last_write,
        })
    observed = [c for c in checks if c["after_write"]]
    last_check = observed[-1] if observed else None
    check_state = "unknown"
    if last_check and last_check["exit_code"] is not None:
        check_state = "ok" if last_check["exit_code"] == 0 else "nonzero"
    denied = max(agent.get("denials", 0), counts.get("denied", 0))
    verifier = run.get("verification") or {}
    verdict = verifier.get("verdict")
    if denied or counts.get("cancelled"):
        category = "permission_or_interruption"
    elif (agent.get("status") != "success" or verdict not in ("pass", "fail")
          or verifier.get("skipped") or not verifier.get("tests")):
        category = "inconclusive"
    elif verdict == "pass":
        category = "verified"
    elif not run["changed"]:
        category = "no_artifact_change"
    elif check_state == "ok":
        category = "public_check_ok_acceptance_failed"
    else:
        category = "acceptance_failed"
    return {
        "category": category, "passed": verifier.get("passed"), "tests": verifier.get("tests"),
        "changed_files": len(run["changed"]), "denials": denied,
        "tool_errors": counts.get("error", 0), "after_write_check": check_state,
        "known_checks": checks[-6:], "unclassified_shell": unknown,
        "partial_trace": sum(counts.values()) > len(calls),
    }


def evidence(run: dict, alias: str, tags: list[str]) -> dict:
    if run["kind"] != "agent" or run["experiment"]["split"] != "dev":
        raise ValueError("Only development agent runs are proposal evidence.")
    return {"run_id": run["run_id"], "case_alias": alias, "topics": tags, **signals(run)}


def analyze(name: str) -> dict:
    _, prompt, _ = inputs(name)
    runs = history("show", name)["runs"]
    return {"case_id": name, "topics": topics(prompt), "attempts": [
        {"run_id": r["run_id"], **signals(r)} for r in runs if r["kind"] == "agent"
    ]}
