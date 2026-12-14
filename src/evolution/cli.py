"""Explicit, preview-first commands for the evaluation CLI."""

from __future__ import annotations

from pathlib import Path

from . import analyzer, engine, journal, policy, suite


def register(ops) -> None:
    def sub(name, help_text):
        parser = ops.add_parser(name, help=help_text, description=help_text)
        parser.set_defaults(evolution=True)
        parser.add_argument("--json", action="store_true")
        return parser

    sub("policies", "List reviewed evaluation rules. Use + to combine rules.")
    sub("lab", "Verify the bundled broken and reference versions offline.")
    sub("analyze", "Summarize existing agent attempts offline.").add_argument("case")
    sub("report", "Show an experiment, latest by default.").add_argument("id", nargs="?")
    for op, help_text in (
        ("propose", "Collect development failures and propose one change."),
        ("experiment", "Compare base and a specified checklist on validation and regression tasks."),
        ("evolve", "Select policies across rounds and check the frozen winner on holdout."),
        ("resume", "Continue a paused batch without repeating completed work."),
    ):
        cmd = sub(op, help_text + " Preview only unless --live.")
        cmd.add_argument("--live", action="store_true", help="use API credits and run trusted task code")
        cmd.add_argument("--batch-size", type=int, default=3, help="1-100 jobs per invocation, including proposals")
        cmd.add_argument("--budget-usd", type=float, help="cumulative estimated spend threshold between jobs")
        if op == "resume":
            cmd.add_argument("id")
            continue
        cmd.add_argument("--suite", type=Path, help="four groups of existing eval snapshots in JSON")
        cmd.add_argument("--provider", help="default: configured provider")
        cmd.add_argument("--model", help="default: provider default")
        if op == "experiment":
            cmd.add_argument("--policy", required=True)
        if op == "evolve":
            cmd.add_argument("--rounds", type=int, default=2, help="maximum rounds (1-5)")
        if op != "propose":
            cmd.add_argument("--repeats", type=int, default=3, help="attempts per arm per task (1-5)")


def _cost(rows: list[dict]) -> str:
    values = [r["cost_usd"] for r in rows]
    return "unknown" if None in values else f"${sum(values):.6f}"


def report(state: dict) -> str:
    config = state["plan"]
    runs, proposals = state["runs"], state["proposals"]
    lines = [
        f"{config['op']} {state['id']} · {config['provider']}/{config['model']} · {state['status']}",
        f"{state['reason']} · {len(runs)} attempts ({_cost(runs)}) · {len(proposals)} proposals ({_cost(proposals)})",
    ]
    for row in runs:
        info = row["signals"]
        score = f"{info['passed']}/{info['tests']}" if info["tests"] else "unscored"
        lines.append(f"  R{row['round']} {row['split']} {row['case']} #{row['repeat']+1} {row['policy']['id']} "
                     f"{row['status']} {score} · {row['run_id']} · {info['category']}")
    for p in proposals:
        lines.extend([f"R{p['round']} {p['parent']} -> {p['policy_id']} · evidence {', '.join(p['evidence_ids']) or '-'}",
                      f"  Prediction: {p['prediction']}", f"  Risk: {p['risk']}"])
    for d in state["decisions"]:
        lines.append(f"R{d['round']} {d['stage']} {d['parent']} -> {d['candidate']} · {d['decision']} ({d['reason']})")
        for key, totals in d["arms"].items():
            lines.append(f"  {key}: {totals['passed']}/{totals['attempts']} whole tasks · {_cost([totals])} "
                         f"· {totals['approvals']} approvals · {totals['duration_ms']}ms")
        for case in d["cases"]:
            a, b = case["passes"]
            n = case["repeats"]
            lines.append(f"  {case['case']} · whole tasks {a}/{n} -> {b}/{n}")
            if case["new_failures"]:
                lines.append("  New failures: " + ", ".join(case["new_failures"]))
    outcome = state["recommended"] if any(d["stage"] == "holdout" for d in state["decisions"]) else "not evaluated"
    lines.append(f"Selection: {state['selected']} · holdout recommendation: {outcome} · no deployment")
    if state["status"] == "paused":
        lines.append(f"Continue: python -m src.cli eval resume {state['id']} --live --batch-size 1")
    return "\n".join(lines)


def dispatch(args) -> tuple[dict, str, int]:
    if args.op == "policies":
        data = {"base": "No additional rules.", **policy.RULES}
        return data, "\n".join(f"{key}  {rule}" for key, rule in data.items()), 0
    if args.op == "lab":
        data = suite.check_lab()
        lines = ["Offline fixture check · original -> reference · no model"]
        for case in data["cases"]:
            a, b = case["original"], case["reference"]
            lines.append(f"{'OK' if case['ok'] else 'ERROR'}  {case['split']}/{case['case']}  "
                         f"{a['passed']}/{a['tests']} -> {b['passed']}/{b['tests']}")
        return data, "\n".join(lines), 0 if data["ok"] else 1
    if args.op == "analyze":
        data = analyzer.analyze(args.case)
        lines = [f"{args.case} · {', '.join(data['topics'])}"]
        for row in data["attempts"]:
            score = f"{row['passed']}/{row['tests']}" if row["tests"] else "unscored"
            lines.append(f"{row['run_id']} · {row['category']} · {score} "
                         f"· after write: {row['after_write_check']} · unclassified shell: {row['unclassified_shell']}")
        if not data["attempts"]:
            lines.append("No agent attempts. Offline checks are excluded.")
        return data, "\n".join(lines), 0
    if args.op == "report" or (args.op == "resume" and not args.live):
        data = journal.read(args.id)
        return data, report(data), 0
    if args.op == "resume":
        data = engine.execute(resume=args.id, batch_size=args.batch_size, budget=args.budget_usd)
    else:
        from src.config import get_default_provider, get_provider_config

        provider = args.provider or get_default_provider()
        model = args.model or get_provider_config(provider).get("default_model")
        config = engine.plan(
            args.op, provider=provider, model=model, manifest=args.suite, candidate=getattr(args, "policy", None),
            rounds=getattr(args, "rounds", 1), repeats=getattr(args, "repeats", 1),
        )
        if not args.live:
            lines = [f"Preview only · {args.op} · {provider}/{model} · no model calls",
                     f"At most {config['max_attempts']} agent attempts + {config['max_proposals']} proposals.",
                     f"With --live up to {args.batch_size} jobs this batch. Approvals may be required."]
            for split in suite.SPLITS:
                lines.append(f"  {split}  {', '.join(config['groups'][split])}")
            return config, "\n".join(lines), 0
        data = engine.execute(config, batch_size=args.batch_size, budget=args.budget_usd)
    return data, report(data), 2 if data["status"] == "inconclusive" else 0
