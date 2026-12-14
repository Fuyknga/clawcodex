"""Bounded policy search over frozen tasks. No implicit deployment or model calls on preview."""

from __future__ import annotations

import math
from pathlib import Path
import sys
from uuid import uuid4

from src.evaluation import runner
from src.evaluation.cases import inputs, now, runner_version
from src.server.lockfile import LockfileBusyError, ServerLockfile
from src.services.pricing import compute_cost, is_known_pricing

from . import analyzer, journal, policy, proposer, selector, suite


def plan(op: str, *, provider: str, model: str, manifest: Path | None = None,
         candidate: str | None = None, rounds: int = 2, repeats: int = 3) -> dict:
    if not provider or not model:
        raise ValueError("Choose --provider and --model.")
    if op not in {"evolve", "experiment", "propose"} or not (1 <= repeats <= 5 and 1 <= rounds <= 5):
        raise ValueError("Expected 1-5 rounds and 1-5 repeats.")
    if op == "experiment":
        if not candidate or not policy.rules(candidate):
            raise ValueError("Choose a non-base checklist with --policy.")
    elif candidate is not None:
        raise ValueError("Only a manual experiment takes a candidate.")
    if op != "evolve":
        rounds = 1
    groups = suite.groups(manifest)
    paired = sum(len(groups[s]) for s in ("validation", "regression")) * 2 * repeats
    dev = len(groups["dev"]) if op != "experiment" else 0
    holdout = len(groups["holdout"]) * 2 * repeats if op == "evolve" else 0
    return {
        "op": op, "provider": provider, "model": model, "groups": groups,
        "bundled": manifest is None, "candidate": candidate, "rounds": rounds, "repeats": repeats,
        "max_attempts": rounds * (dev + (0 if op == "propose" else paired)) + holdout,
        "max_proposals": 0 if op == "experiment" else rounds,
    }


def _version() -> dict:
    version = runner_version()
    if version.get("revision_incomplete"):
        raise ValueError("Cannot fingerprint the local runner. Check Git and retry.")
    return version


def _frozen(config: dict) -> dict:
    return suite.prepare(config["groups"], bundled=config["bundled"],
                         provider=config["provider"], model=config["model"])


class _Pause(Exception):
    pass


class _Inconclusive(Exception):
    pass


class _Experiment:
    """Replay the deterministic schedule using saved rows, never rerun a finished attempt."""

    def __init__(self, state: dict, batch_size: int, budget: float | None):
        self.state = state
        self.config = state["plan"]
        self.groups = self.config["groups"]
        self.remaining = batch_size
        self.budget = budget

    def _begin(self, description: str) -> None:
        if not self.remaining:
            raise _Pause("batch complete")
        if self.budget is not None:
            costs = [r["cost_usd"] for r in self.state["runs"] + self.state["proposals"]]
            if None in costs or not is_known_pricing(self.config["model"]):
                raise _Pause("cost unavailable")
            if sum(costs) >= self.budget:
                raise _Pause("estimated budget reached")
        self.remaining -= 1
        # Leave a durable marker *before* any billable call. A killed process must
        # not silently spend a second time on an attempt of uncertain outcome.
        self.state.update(status="running", reason=description)
        journal.save(self.state)
        print(f"[{self.state['id']}] {description}", file=sys.stderr, flush=True)

    def _attempt(self, number: int, split: str, name: str, repeat: int, key: str, parent: str) -> dict:
        for row in self.state["runs"]:
            if (row["round"], row["split"], row["case"], row["repeat"], row["policy"]["id"]) == (
                    number, split, name, repeat, key):
                return row
        self._begin(f"round {number} · {split}/{name} · {key} · attempt {repeat + 1}")
        context = {"experiment_id": self.state["id"], "round": number, "split": split,
                   "repeat": repeat, "parent": parent}
        run = runner.evaluate(name, agent=True, policy=key, label=f"{self.state['id']}-{number}-{split}",
                              experiment=context)
        row = selector.summarize(run)
        if not is_known_pricing(self.config["model"]):
            row["cost_usd"] = None
        self.state["runs"].append(row)
        if (run["runner"] != self.state["runner"] or row["case_hash"] != self.state["snapshots"][name]
                or run["settings"] != self.state["settings"] or row["provider"] != self.config["provider"]
                or row["model"] != self.config["model"] or not selector.eligible(row)):
            raise _Inconclusive(f"{name} {row['run_id']}: {row['status']} / {row['signals']['category']} "
                                "(check model, permissions, injection and snapshot)")
        if split == "dev":
            alias = f"dev-{self.groups['dev'].index(name) + 1}"
            row["evidence"] = analyzer.evidence(run, alias, analyzer.topics(inputs(name)[1]))
        return row

    def _suggest(self, number: int, parent: str) -> str | None:
        previous = self.state["proposals"]
        for choice in previous:
            if choice["round"] == number:
                return choice["policy_id"]
        options = policy.alternatives(parent, {p["policy_id"] for p in previous})
        if not options:
            self.state["stop"] = "no untried extensions"
            return None
        rows = [self._attempt(number, "dev", name, 0, parent, parent) for name in self.groups["dev"]]
        evidence = [r["evidence"] for r in rows if r["status"] == "fail"]
        if not evidence:
            self.state["stop"] = "all development tasks passed"
            return None
        # Project prior decisions down to IDs. No hidden test names, scores,
        # acceptance output, prompts or proposal free text enter the next request.
        history = [{k: d[k] for k in ("parent", "candidate", "decision")}
                   for d in self.state["decisions"] if d["stage"] == "selection"]
        self._begin(f"round {number} · proposing a change to {parent}")
        model = self.config["model"]
        try:
            proposal = proposer.propose(provider=self.config["provider"], model=model, evidence=evidence,
                                        choices=options, history=history)
        except ValueError as exc:
            raise _Inconclusive(str(exc)) from exc
        usage = proposal["usage"]
        cost = compute_cost(model, usage) if usage and is_known_pricing(model) else None
        previous.append(dict(proposal, round=number, parent=parent, cost_usd=cost))
        return proposal["policy_id"]

    def _compare(self, number: int, parent: str, candidate: str, *, final: bool = False) -> dict:
        stage = "holdout" if final else "selection"
        for decision in self.state["decisions"]:
            if decision["round"] == number and decision["stage"] == stage:
                return decision
        splits = ("holdout",) if final else ("validation", "regression")
        groups = {split: self.groups[split] for split in splits}
        tasks = [(s, name) for s in splits for name in groups[s]]
        rows = []
        for i in range(self.config["repeats"]):
            for j, (split, name) in enumerate(tasks):
                order = (parent, candidate) if (i + j) % 2 == 0 else (candidate, parent)
                for key in order:
                    rows.append(self._attempt(number, split, name, i, key, parent))
        decision = selector.decide(rows, groups, parent, candidate, self.config["repeats"])
        decision.update(round=number, stage=stage)
        self.state["decisions"].append(decision)
        if decision["decision"] == "inconclusive":
            raise _Inconclusive(decision["reason"])
        return decision

    def run(self) -> None:
        parent, misses = "base", 0
        for number in range(1, self.config["rounds"] + 1):
            candidate = self.config["candidate"] or self._suggest(number, parent)
            if candidate is None:
                break
            if candidate == "abstain" or self.config["op"] == "propose":
                self.state["stop"] = "abstained" if candidate == "abstain" else "proposal only"
                break
            decision = self._compare(number, parent, candidate)
            if decision["decision"] == "accept":
                parent, misses = candidate, 0
            else:
                misses += 1
            self.state["selected"] = parent
            if misses == 2:
                self.state["stop"] = "two rounds without improvement"
                break
        if self.config["op"] == "evolve" and parent != "base":
            # Freeze the winner before either arm sees the final tasks.
            result = self._compare(number, "base", parent, final=True)
            if result["decision"] == "accept":
                self.state["recommended"] = parent
        self.state.update(status="completed", reason=self.state.get("stop", "schedule complete"))


def execute(config: dict | None = None, *, resume: str | None = None,
            batch_size: int = 3, budget: float | None = None) -> dict:
    """Explicit live entry point. Budget is cumulative and checked between jobs."""
    if not 1 <= batch_size <= 100 or (budget is not None and (not math.isfinite(budget) or budget <= 0)):
        raise ValueError("Expected batch size 1-100 and a positive finite budget.")
    if (config is None) == (resume is None):
        raise ValueError("Supply either a plan or a paused experiment ID.")
    experiment_id = resume or uuid4().hex[:12]
    path = journal.directory(experiment_id)
    if not resume:
        path.mkdir(mode=0o700, parents=True)
    elif not path.is_dir():
        raise ValueError("Unknown experiment.")
    try:
        with ServerLockfile(path / "experiment.lock"):
            if resume:
                state = journal.read(resume)
                if state["status"] != "paused":
                    raise ValueError("Only a paused experiment can resume. Do not repeat an unfinished live call.")
                if state["runner"] != _version() or state["snapshots"] != _frozen(state["plan"])["snapshots"]:
                    raise ValueError("Runner or snapshots changed. Start a new experiment.")
            else:
                state = dict(schema=1, id=experiment_id, plan=config, created=now(), runner=_version(),
                             runs=[], proposals=[], decisions=[], selected="base", recommended="base",
                             **_frozen(config))
            if budget is not None:
                state["budget_usd"] = budget
            try:
                _Experiment(state, batch_size, state.get("budget_usd")).run()
            except _Pause as exc:
                state.update(status="paused", reason=str(exc))
            except (_Inconclusive, OSError, ValueError) as exc:
                state.update(status="inconclusive", reason=str(exc))
            except KeyboardInterrupt:
                state.update(status="inconclusive", reason="interrupted")
            journal.save(state)
            return state
    except LockfileBusyError as exc:
        raise ValueError("Experiment is already running.") from exc
