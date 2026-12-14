"""Opt-in evaluation. Only 'run' and explicitly live experiments can spend credits."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .cases import case_path, restore, snapshot
from .history import describe_run, history, render
from .runner import evaluate
from . import swe_pilot
from src.evolution import cli as evolution


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clawcodex eval",
        description="Capture, restore and independently verify trusted local tasks.",
        epilog="Only run trusted code. Disposable work directories are not an OS sandbox.",
    )
    ops = p.add_subparsers(dest="op", required=True)

    def command(name: str, description: str):
        sub = ops.add_parser(name, help=description, description=description)
        if name != "list":
            sub.add_argument("case", help="local case name")
        sub.add_argument("--json", action="store_true", help="print structured results")
        return sub

    take = command("snapshot", "Freeze the current workspace, prompt and external Python unittest script.")
    take.add_argument("--workspace", type=Path, required=True)
    take.add_argument("--verifier", type=Path, required=True, help="trusted .py file outside the workspace")
    prompts = take.add_mutually_exclusive_group()
    prompts.add_argument("--ticket", default="ticket.txt", help="prompt file relative to workspace (default: ticket.txt)")
    prompts.add_argument("--prompt", help="literal task instead of a ticket file")
    take.add_argument("--provider", help="pin the provider for future runs (default: configured provider)")
    take.add_argument("--model", help="pin the model (default: provider default)")
    take.add_argument("--max-turns", type=int, default=20)
    take.add_argument("--timeout", type=int, default=300, help="agent seconds including approvals")
    take.add_argument("--verify-timeout", type=int, default=60, help="verifier seconds")
    command("restore", "Export a clean copy without the verifier.").add_argument("--to", type=Path, required=True)
    check = command("verify", "Verify the original snapshot or a candidate copy, offline.")
    check.add_argument("--workspace", type=Path, help="candidate directory (default: original snapshot)")
    check.add_argument("--label", default="")
    live = command("run", "Send the captured task to the model in a new session, then verify. Uses API credits.")
    live.add_argument("--label", default="")
    live.add_argument("--policy", default="base", help="reviewed checklist ID, see eval policies")
    command("list", "List saved cases.")
    command("show", "Inspect a case's recorded runs.")
    command("compare", "Compare two runs, oldest first. Defaults to the latest pair.").add_argument(
        "ids", nargs="*", metavar="run_id",
    )
    evolution.register(ops)
    swe_pilot.register(ops)
    return p


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    code = 0
    try:
        if args.op == "swe":
            data, message, code = swe_pilot.dispatch(args)
        elif getattr(args, "evolution", False):
            data, message, code = evolution.dispatch(args)
        elif args.op == "snapshot":
            from src.config import get_default_provider, get_provider_config

            provider = args.provider or get_default_provider()
            model = args.model or get_provider_config(provider).get("default_model")
            data = snapshot(
                args.case, args.workspace, args.verifier, prompt=args.prompt, ticket=args.ticket,
                provider=provider, model=model, max_turns=args.max_turns, timeout=args.timeout,
                verify_timeout=args.verify_timeout,
            )
            message = (f"Captured {args.case} · {len(data['files'])} files · {data['fingerprint'][:12]}"
                       f" · {provider}/{model}\n{case_path(args.case)}")
        elif args.op == "restore":
            data = restore(args.case, args.to)
            message = f"Restored {len(data['files'])} files to {args.to.resolve()}"
        elif args.op in ("verify", "run"):
            data = evaluate(args.case, candidate=getattr(args, "workspace", None),
                            agent=args.op == "run", label=args.label, policy=getattr(args, "policy", "base"))
            code = {"pass": 0, "fail": 1}.get(data["status"], 2)
            message = describe_run(data) + "\n" + str(case_path(args.case) / "runs" / data["run_id"])
        else:
            data = history(args.op, getattr(args, "case", None), tuple(getattr(args, "ids", ())))
            message = render(data)
    except (KeyError, AttributeError, TypeError):
        print("eval: invalid local snapshot or run data", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(data, ensure_ascii=False) if args.json else message)
    return code
