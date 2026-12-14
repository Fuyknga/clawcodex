"""Policy experiments run offline in temporary stores. Never call a real provider."""

from copy import deepcopy
import json
import os
import subprocess
import sys

import pytest

from src.evaluation import cases, runner
from src.evaluation.cli import main
from src.evaluation.history import history_text
from src.evaluation.snapshot import copy_workspace
from src.evolution import analyzer, engine, journal, policy, proposer, selector, suite


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWCODEX_EVAL_DIR", str(tmp_path / "eval"))
    monkeypatch.setenv("CLAWCODEX_CONFIG_DIR", str(tmp_path / "profile"))
    for obj in (engine, runner, cases):
        monkeypatch.setattr(obj, "runner_version", lambda: {"commit": "offline", "clawcodex": "test"})
    monkeypatch.setattr(runner, "run_agent", lambda *a: pytest.fail("unexpected live call"))


def test_offline_fixtures():
    data = suite.check_lab()
    assert data["ok"] and len(data["cases"]) == 8
    assert all(c["original"]["passed"] < c["reference"]["passed"] for c in data["cases"])
    orders = next(c for c in data["cases"] if c["case"] == "lab-orders")
    assert [orders[k]["passed"] for k in ("original", "reference")] == [2, 6]
    assert not cases.store().exists()


def test_public_smoke_does_not_reveal_the_answer(tmp_path):
    for names in suite.groups().values():
        for name in names:
            work = tmp_path / name
            copy_workspace(suite.LAB / name / "work", work)
            subprocess.run([sys.executable, "-B", "-E", "-s", "smoke.py"], cwd=work,
                           env={k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR") if k in os.environ},
                           check=True, timeout=10)


def test_split_integrity(tmp_path):
    groups = suite.groups()
    groups["dev"].append(groups["holdout"][0])
    path = tmp_path / "groups.json"
    path.write_text(json.dumps(groups))
    with pytest.raises(ValueError, match="exactly once"):
        suite.groups(path)
    groups["dev"][-1] = "../private"
    path.write_text(json.dumps(groups))
    with pytest.raises(ValueError, match="case name"):
        suite.groups(path)


@pytest.mark.parametrize("args", [["experiment", "--policy", "defaults"], ["propose"], ["evolve"]])
def test_preview_is_free_and_read_only(args, capsys):
    assert main([*args, "--provider", "offline", "--model", "test", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    expected = {"experiment": (18, 0), "propose": (3, 1), "evolve": (54, 2)}
    assert (data["max_attempts"], data["max_proposals"]) == expected[args[0]]
    assert not cases.store().exists()


@pytest.mark.parametrize("invalid", ["", "verify+verify", "base+retry", "free text", "retry\n", "unknown"])
def test_only_reviewed_policies(invalid):
    with pytest.raises(ValueError):
        policy.block(invalid)


def test_signals_distinguish_success_and_unknown():
    run = {
        "kind": "agent", "run_id": "1", "experiment": {"split": "dev"}, "changed": ["private.py"],
        "verification": {"verdict": "fail", "tests": 4, "passed": 1, "failed": ["hidden"]},
        "agent": {"status": "success", "traces": [
            {"tool_name": "Edit", "file_written": True, "offset_ms": 20, "elapsed_ms": 7},
            {"tool_name": "Bash", "check_kind": "script", "check_exit_code": 0, "offset_ms": 25},
            {"tool_name": "Bash", "target": "secret"},
        ]},
    }
    row = analyzer.evidence(run, "dev-1", analyzer.topics("默认设置"))
    assert row["after_write_check"] == "unknown" and row["unclassified_shell"] == 1
    assert not any(key in json.dumps(row) for key in ("private.py", "hidden", "secret"))
    run["agent"]["traces"][1]["offset_ms"] = 28
    assert analyzer.signals(run)["category"] == "public_check_ok_acceptance_failed"
    run["experiment"]["split"] = "validation"
    with pytest.raises(ValueError):
        analyzer.evidence(run, "x", [])
    run["agent"]["denials"] = 1
    assert analyzer.signals(run)["category"] == "permission_or_interruption"


def _proposal(key="defaults", evidence="one"):
    return {"policy_id": key, "evidence_ids": [evidence], "prediction": "fewer omissions", "risk": "too broad"}


@pytest.mark.parametrize("change", [
    {"evidence_ids": ["other"]}, {"evidence_ids": ["one", "one"]}, {"evidence_ids": []},
    {"policy_id": "abstain"}, {"policy_id": "bash"}, {"prediction": "do\nthings"},
    {"risk": " "}, {"risk": "x" * 241}, {"extra": "payload"},
])
def test_proposal_contract(change):
    with pytest.raises(ValueError):
        proposer.parse_proposal(json.dumps(_proposal() | change), evidence=[{"run_id": "one"}],
                                choices=policy.alternatives("base", set()))


def test_real_proposer_worker_offline(monkeypatch):
    provider = """
from src import config, providers
from src.providers.base import ChatResponse
import json
class Offline:
    def __init__(self, **kwargs):
        pass

    def chat(self, messages, tools, system, **kwargs):
        assert tools is None and len(messages) == 1 and system
        data = json.loads(messages[0]['content'])
        assert data['evidence'][0]['run_id'] == 'one'
        payload = dict(policy_id='defaults', evidence_ids=['one'], prediction='fewer omissions', risk='too broad')
        return ChatResponse(content=json.dumps(payload), model='offline', finish_reason='stop',
                            usage={'input_tokens': 2, 'api_key': 'never'})
config.get_provider_config = lambda n: {}
providers.resolve_api_key = lambda n, c: 'offline'
providers.get_provider_class = lambda n: Offline
"""
    monkeypatch.setattr(proposer, "_WORKER_ENTRY", provider + proposer._WORKER_ENTRY)
    result = proposer.propose(provider="deepseek", model="offline", evidence=[{"run_id": "one"}],
                              choices=policy.alternatives("base", set()), history=[])
    assert result == dict(_proposal(), usage={"input_tokens": 2})


@pytest.fixture
def simulated(monkeypatch):
    """Deterministic test doubles for model output only. Real snapshots, scoring and journals."""
    logs = {"agents": [], "calls": [], "denied": False, "pass_all": False, "holdout_tie": False}
    # Identify tasks via public prompts. Only the test harness has access to known fixes.
    by_prompt = {(suite.LAB / name / "work/ticket.txt").read_bytes().decode("utf-8-sig"): name
                 for names in suite.groups().values() for name in names}

    def attempt(work, prompt, settings):
        name = by_prompt[prompt]
        key = settings["policy"]
        logs["agents"].append((name, key))
        assert not (work / "acceptance.py").exists() and not (work.parent / "acceptance.py").exists()
        assert not (work / "reference").exists()
        passes = name == "lab-orders" or (key == "defaults" and name not in suite.groups()["dev"])
        if logs["holdout_tie"] and name in suite.groups()["holdout"]:
            passes = True
        if passes or logs["pass_all"]:
            for src in (suite.LAB / name / "reference").glob("*.py"):
                (work / src.name).write_bytes(src.read_bytes())
        return {
            "provider": settings["provider"], "model": settings["model"], "permission_mode": "default",
            "status": "success", "cost_usd": .01, "usage": {"input_tokens": 12, "output_tokens": 8},
            "denials": int(logs["denied"]), "injected_sha256": policy.fingerprint(key),
        }

    def suggest(**kw):
        logs["calls"].append(kw)
        assert all(row["case_alias"].startswith("dev-") for row in kw["evidence"])
        assert not any(s in json.dumps(kw) for s in ("acceptance.", "ticket.txt", "lab-", "new_failures"))
        key = "defaults+retry" if kw["history"] else "defaults"
        assert key in kw["choices"]
        proposal = _proposal(key, kw["evidence"][0]["run_id"])
        return dict(proposal, usage={"input_tokens": 12, "output_tokens": 5})

    monkeypatch.setattr(runner, "run_agent", attempt)
    monkeypatch.setattr(proposer, "propose", suggest)
    return logs


def _plan(op="evolve", **kwargs):
    return engine.plan(op, provider="deepseek", model="deepseek-flash", repeats=1, **kwargs)


def test_resume_selection_regression_and_holdout(simulated, capsys):
    first = engine.execute(_plan(), batch_size=1)
    assert first["status"] == "paused" and len(first["runs"]) == 1
    assert main(["resume", first["id"]]) == 0  # no --live
    assert "paused" in capsys.readouterr().out
    assert len(simulated["agents"]) == 1
    second = engine.execute(resume=first["id"], batch_size=10)
    assert second["selected"] == "defaults" and second["status"] == "paused"
    state = engine.execute(resume=first["id"], batch_size=100)
    assert state["status"] == "completed" and journal.read() == state
    assert state["recommended"] == "defaults"
    assert [d["decision"] for d in state["decisions"]] == ["accept", "reject", "accept"]
    assert state["decisions"][1]["reason"] == "regression"
    assert simulated["calls"][1]["history"] == [{"candidate": "defaults", "decision": "accept", "parent": "base"}]
    assert len(simulated["agents"]) == len(state["runs"]) == 22
    assert len(simulated["calls"]) == 2
    assert {r["split"] for r in state["runs"][-4:]} == {"holdout"}
    assert all(r["split"] != "holdout" for r in state["runs"][:-4])
    assert main(["report"]) == 0
    assert "holdout recommendation: defaults" in capsys.readouterr().out
    assert history_text("report") == history_text("report", first["id"])
    with pytest.raises(ValueError):
        history_text("report", "../invalid")
    with pytest.raises(ValueError, match="paused"):
        engine.execute(resume=state["id"])


def test_frozen_holdout_can_revert_to_base(simulated):
    simulated["holdout_tie"] = True
    state = engine.execute(_plan(rounds=1), batch_size=100)
    assert state["selected"] == "defaults" and state["recommended"] == "base"
    assert state["decisions"][-1]["decision"] == "keep"


@pytest.mark.parametrize("condition", ["denied", "pass_all"])
def test_no_evidence_no_proposal(simulated, condition):
    simulated[condition] = True
    state = engine.execute(_plan())
    assert state["status"] == ("inconclusive" if condition == "denied" else "completed")
    assert not simulated["calls"] and state["recommended"] == "base"


def test_manual_experiment_and_mismatched_pairs(simulated):
    state = engine.execute(_plan("experiment", candidate="defaults"), batch_size=8)
    assert not simulated["calls"] and state["recommended"] == "base"
    rows = state["runs"]
    groups = {k: state["plan"]["groups"][k] for k in ("validation", "regression")}
    assert len(rows) == 6 and state["selected"] == "defaults"
    assert [r["policy"]["id"] for r in rows] == ["base", "defaults", "defaults", "base", "base", "defaults"]

    def decision(data):
        return selector.decide(data, groups, "base", "defaults", 1)["decision"]

    assert decision(rows[1:]) == decision(rows + [rows[0]]) == "inconclusive"
    for key in ("model", "suite", "case_hash", "injected_sha256", "experiment_id", "round"):
        altered = deepcopy(rows)
        altered[-1][key] = "different"
        assert decision(altered) == "inconclusive"
    broken = deepcopy(rows)
    broken[-1].update(status="fail", failed=["new"])
    broken[-1]["signals"].update(category="acceptance_failed", passed=5)
    assert decision(broken) == "reject"  # validation gained two, regression lost one


def test_cost_threshold_and_version_drift(simulated, monkeypatch):
    state = engine.execute(_plan(), budget=.005)
    assert state["status"] == "paused" and len(state["runs"]) == 1
    assert engine.execute(resume=state["id"])["reason"] == "estimated budget reached"
    monkeypatch.setattr(engine, "runner_version", lambda: {"commit": "changed"})
    with pytest.raises(ValueError, match="changed"):
        engine.execute(resume=state["id"], budget=1)
    assert len(simulated["agents"]) == 1


def test_abstention_does_not_run_validation(simulated, monkeypatch):
    def abstain(**kw):
        text = json.dumps(dict(_proposal(), policy_id="abstain", evidence_ids=[]))
        return dict(proposer.parse_proposal(text, evidence=kw["evidence"], choices=kw["choices"]), usage={})

    monkeypatch.setattr(proposer, "propose", abstain)
    state = engine.execute(_plan(), batch_size=10)
    assert len(state["runs"]) == 3 and state["reason"] == "abstained"
    assert state["selected"] == "base" and not state["decisions"]


def test_repeats_switch_order_and_keep_stable_checks(simulated):
    config = engine.plan("experiment", provider="deepseek", model="deepseek-flash",
                         repeats=2, candidate="defaults")
    state = engine.execute(config, batch_size=20)
    rows = state["runs"]
    for name in config["groups"]["validation"] + config["groups"]["regression"]:
        keys = [r["policy"]["id"] for r in rows if r["case"] == name]
        assert len(keys) == 4 and keys[:2] == keys[2:][::-1]
    groups = {k: config["groups"][k] for k in ("validation", "regression")}
    # Candidate improves overall and never loses a whole task, yet breaks a stable assertion.
    rows[1].update(status="fail", failed=["new"])
    rows[1]["signals"].update(category="acceptance_failed", passed=4)
    assert selector.decide(rows, groups, "base", "defaults", 2)["decision"] == "reject"


def test_rejected_candidate_is_excluded_from_next_round(simulated, monkeypatch):
    choices = []

    def suggest(**kw):
        keys = set(kw["choices"])
        choices.append(keys)
        key = "retry" if len(choices) == 1 else "verify"
        assert key in keys
        return dict(_proposal(key, kw["evidence"][0]["run_id"]), usage={})

    monkeypatch.setattr(proposer, "propose", suggest)
    state = engine.execute(_plan(rounds=5), batch_size=50)
    assert state["reason"] == "two rounds without improvement"
    assert [d["decision"] for d in state["decisions"]] == ["keep", "keep"]
    assert len(choices) == 2 and choices[0] - choices[1] == {"retry"}
    assert not any(row["split"] == "holdout" for row in state["runs"])


def test_untrusted_or_inflight_checkpoint_is_never_repeated(simulated):
    state = engine.execute(_plan(), batch_size=1)
    state["status"] = "running"
    journal.save(state)
    with pytest.raises(ValueError, match="paused"):
        engine.execute(resume=state["id"])
    assert len(simulated["agents"]) == 1


def test_selection_budget_limits():
    with pytest.raises(ValueError):
        engine.execute(_plan(), budget=float("nan"))
    with pytest.raises(ValueError):
        engine.execute(_plan(), batch_size=0)
    with pytest.raises(ValueError):
        _plan(rounds=6)
    with pytest.raises(ValueError):
        _plan("experiment", candidate="base")
    assert not cases.store().exists()
