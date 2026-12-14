"""A read-only view over published runs, shared by the TUI and terminal CLI."""

from __future__ import annotations

import json
import re

from .cases import CASE_ID, case_path, metadata, read_file, store


def _runs(name: str, fingerprint: str) -> list[dict]:
    path = case_path(name) / "runs"
    if not path.is_dir():
        return []
    if path.resolve() != path:
        raise ValueError("Invalid run storage path.")
    runs = []
    for item in path.iterdir():
        if not re.fullmatch("[0-9a-f]{12}", item.name) or item.resolve() != item:
            continue
        run = json.loads(read_file(item / "result.json", 16 << 20))
        if (run.get("case_id") != name or run.get("run_id") != item.name
                or run.get("fingerprint") != fingerprint):
            raise ValueError("Cannot compare runs from different snapshots.")
        runs.append(run)
    return sorted(runs, key=lambda r: r["created"])


def history(view: str, name: str | None = None, ids: tuple[str, ...] = ()) -> dict:
    if view == "list":
        root = store()
        cases = []
        if root.is_dir():
            for item in sorted(root.iterdir()):
                if (CASE_ID.fullmatch(item.name) and item.resolve() == item
                        and (item / "snapshot.json").is_file()):
                    data = metadata(item.name)
                    cases.append({"case_id": item.name, "file_count": len(data["files"]),
                                  "created": data["created"], "fingerprint": data["fingerprint"]})
        return {"cases": cases}
    if view not in ("show", "compare") or not name:
        raise ValueError("Expected list, show <case> or compare <case>.")
    if not (case_path(name) / "snapshot.json").is_file():
        raise ValueError(f"Unknown case: {name}")
    data = metadata(name)
    runs = _runs(name, data["fingerprint"])
    result = {"case_id": name, "fingerprint": data["fingerprint"], "settings": data["settings"]}
    if view == "show":
        return dict(result, runs=runs)
    if ids:
        by_id = {r["run_id"]: r for r in runs}
        if len(set(ids)) != 2 or len(ids) != 2 or not all(key in by_id for key in ids):
            raise ValueError("Select two distinct run IDs from this case.")
        runs = [by_id[key] for key in ids]
    if len(runs) < 2:
        raise ValueError("Need two saved runs for this case.")
    a, b = runs[-2:]
    result.update(runs=[a, b], resolved=[], regressions=[])
    first, last = a["verification"], b["verification"]
    if (first and last and first["verdict"] in ("pass", "fail") and last["verdict"] in ("pass", "fail")
            and first.get("suite_sha256") and first["suite_sha256"] == last.get("suite_sha256")
            and first["tests"] == last["tests"] and not (first["skipped"] or last["skipped"])):
        old, new = set(first["failed"]), set(last["failed"])
        result.update(comparable=True, resolved=sorted(old - new), regressions=sorted(new - old),
                      passed_delta=last["passed"] - first["passed"])
    else:
        result["comparable"] = False
    return result


def describe_run(row: dict) -> str:
    check = row["verification"]
    agent = row["agent"]
    label = row["label"]
    if label != row["kind"]:
        label += f" ({row['kind']})"
    head = f"{row['run_id']}  {label}  {row['status'].upper()}"
    lines = [head]
    if agent:
        version = row["runner"]
        code = version.get("commit", version["clawcodex"])[:10]
        if version.get("patch"):
            code += "+" + version["patch"][:8]
        if version.get("revision_incomplete"):
            code += " (incomplete)"
        settings = row["settings"]
        provider = agent.get("provider") or settings["provider"]
        model = agent.get("model") or settings["model"]
        lines.append(f"  ClawCodex {code} · {provider}/{model}")
        if row.get("policy"):
            lines.append(f"  Policy {row['policy']['id']} · {row['policy']['sha256'][:12]}")
        task = agent.get("task", {})
        counts = task.get("counts", {})
        usage = agent.get("usage", {})
        lines.append(f"  Agent {agent['status']} · {agent.get('duration_ms', '?')}ms · "
                     f"{sum(counts.values()) if task else '?'} calls · "
                     f"{usage.get('input_tokens', '?')} in / {usage.get('output_tokens', '?')} out · "
                     f"USD {agent.get('cost_usd') if agent.get('cost_usd') is not None else '?'}")
        if counts:
            lines.append("  Tools: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
        if "tool_wall_ms" in task:
            approval = task["phase_ms"].get("approval", 0)
            lines.append(f"  Tool wall time {task['tool_wall_ms']}ms · approval sum {approval}ms")
        if task.get("stop_reason"):
            lines.append(f"  Stopped: {task['stop_reason']}")
        if agent.get("reason"):
            lines.append(f"  {agent['reason']}")
    if check:
        lines[0] += f"  {check['passed']}/{check['tests']} tests passed · {check['duration_ms']}ms verifier"
        if row.get("artifact_sha256"):
            lines.append(f"  Files SHA-256: {row['artifact_sha256'][:12]}")
        if check["skipped"]:
            lines.append(f"  Skipped: {check['skipped']}")
        if check.get("reason"):
            lines.append(f"  {check['reason']}")
        for key in ("failed", "errors"):
            lines.extend(f"  {key}: {case}" for case in check[key][:20])
        if row["changed"]:
            lines.append(f"  Changed ({len(row['changed'])}): " + ", ".join(row["changed"][:10]))
    else:
        if row.get("reason"):
            lines.append(f"  {row['reason']}")
        lines.append("  No acceptance verdict.")
    return "\n".join(lines)


def render(data: dict) -> str:
    if "cases" in data:
        lines = [f"{r['case_id']}  {r['file_count']} files  {r['fingerprint'][:12]}" for r in data["cases"]]
        return "\n".join(lines) or "No cases yet. In a terminal run: clawcodex eval snapshot --help"
    runs = data["runs"]
    lines = [f"{data['case_id']} · snapshot {data['fingerprint'][:12]}"]
    lines.extend(describe_run(row) for row in runs[-50:])
    if not runs:
        lines.append("No runs yet.")
    if data.get("comparable"):
        first, last = (run["verification"] for run in runs)
        lines.append(f"Tests passed: {first['passed']}/{first['tests']} -> "
                     f"{last['passed']}/{last['tests']} ({data['passed_delta']:+d})")
        lines.append("Resolved: " + (", ".join(data["resolved"]) or "none"))
        lines.append("Regressions: " + (", ".join(data["regressions"]) or "none"))
    elif "comparable" in data:
        lines.append("No case-level comparison: incomplete or different test coverage.")
    return "\n".join(lines)


def history_text(view: str, case_id: str | None = None) -> str:
    """Only formatted local results may go to the TUI. No script or model runs here."""
    try:
        if view == "report":
            from src.evolution.cli import report
            from src.evolution.journal import read

            output = report(read(case_id))
        else:
            output = render(history(view, case_id))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid evaluation history.") from exc
    return "".join(c if c.isprintable() or c == "\n" else "?" for c in output)[:64000]
