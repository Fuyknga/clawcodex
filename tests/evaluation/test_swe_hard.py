"""Synthetic receipts only. No live benchmark, model, container or private inputs."""

import json
from unittest.mock import Mock

import pytest

from eval import run_swe_hard as hard
from src.evolution import proposer
from src.services import pricing


DEV = hard.DEVELOPMENT[0]
PRIVATE = "private-canary"


@pytest.fixture
def proposal(monkeypatch):
    mock = Mock(return_value={"policy_id": "focus", "usage": {"input_tokens": 20}})
    monkeypatch.setattr(proposer, "propose", mock)
    monkeypatch.setattr(pricing, "compute_cost", lambda model, usage: 0.001)
    monkeypatch.setattr(hard, "inputs", Mock(side_effect=AssertionError("Unexpected issue lookup")))
    return mock


@pytest.fixture
def exhausted(tmp_path):
    folder = tmp_path / f"{DEV}-base-0"
    folder.mkdir()
    hard.write_json(folder / "start.json", {"number": DEV, "arm": "base", "repeat": 0})
    hard.write_json(folder / "cost.json", {"usd": 0.001, "status": "error_max_turns"})
    (folder / "prediction.diff").write_bytes(b"")
    agent = dict(
        session_id=PRIVATE + "-session", status="error_max_turns", turns=hard.SETTINGS["max_turns"],
        provider=hard.SETTINGS["provider"], model=hard.SETTINGS["model"], permission_mode="default",
        injected_sha256=hard.policy.fingerprint("base"), approvals=0, denials=0,
        task={"counts": {"success": 3}}, prompt=PRIVATE + "-issue",
        traces=[dict(tool_name=name, status="success", file_written=False, target=PRIVATE + "-path")
                for name in ("Read", "Grep", "Glob")],
    )
    return folder, agent


@pytest.mark.parametrize("number", hard.VALIDATION + ["unknown"])
def test_process_rejects_non_dev_before_reading(tmp_path, number):
    with pytest.raises(ValueError, match="Development only"):
        hard.dev_process_evidence(tmp_path, number)


@pytest.mark.parametrize("change", [
    {"status": "timeout"}, {"status": "error"}, {"status": "success"}, {"turns": 1},
    {"provider": "other"}, {"model": "other"}, {"permission_mode": "bypassPermissions"},
    {"injected_sha256": hard.policy.fingerprint("focus")}, {"denials": 1},
    {"task": {"counts": {"success": 4}}}, {"task": {"counts": {"success": 0}}, "traces": []},
    {"trace": {"status": "error"}}, {"trace": {"status": "denied"}},
    {"trace": {"tool_name": "Bash"}}, {"trace": {"tool_name": "Edit"}},
    {"trace": {"file_written": True}}, {"patch": True},
])
def test_invalid_process_cannot_trigger_proposal(tmp_path, exhausted, proposal, change):
    folder, agent = exhausted
    if "trace" in change:
        agent["traces"][0].update(change["trace"])
    elif "patch" in change:
        (folder / "prediction.diff").write_bytes(b"already edited")
    else:
        agent.update(change)
    hard.write_json(folder / "reply.json", agent)
    with pytest.raises(ValueError, match="read-only turn exhaustion"):
        hard.suggest(None, tmp_path)
    proposal.assert_not_called()
    assert not (tmp_path / "propose").exists()


def test_process_proposal_is_anonymous_and_reused(tmp_path, exhausted, proposal):
    folder, agent = exhausted
    hard.write_json(folder / "reply.json", agent)
    hard.suggest(None, tmp_path)
    assert hard.suggest(None, tmp_path)["policy_id"] == "focus"
    proposal.assert_called_once()
    args = proposal.call_args.kwargs
    item, = args["evidence"]
    assert set(item) == {"run_id", "case_alias", "category", "turns", "successful_read_only_calls", "goal"}
    assert item["case_alias"] == "dev-search"
    assert item["run_id"] == hard.digest(agent["session_id"].encode())[:12]
    assert item["turns"] == hard.SETTINGS["max_turns"] and item["successful_read_only_calls"] == 3
    assert args["history"] == [] and set(args["choices"]) == set(hard.ACTIONS)
    assert PRIVATE not in json.dumps(args)
    assert PRIVATE not in (tmp_path / "propose/start.json").read_text(encoding="utf-8")
    assert hard._read(tmp_path / "propose/cost.json")["usd"] == 0.001


@pytest.mark.parametrize("cost", [None, "0.01", -0.001, float("nan"), float("inf")])
def test_unknown_cost_blocks_calls(tmp_path, cost):
    folder = tmp_path / "trial"
    folder.mkdir()
    hard.write_json(folder / "start.json", {})
    with pytest.raises(ValueError, match="Unfinished"):
        hard.remaining(tmp_path)
    hard.write_json(folder / "cost.json", {"usd": cost})
    with pytest.raises(ValueError, match="Unknown cost"):
        hard.remaining(tmp_path)


def test_cumulative_budget_blocks_proposal_at_limit(tmp_path, exhausted, proposal, monkeypatch):
    folder, agent = exhausted
    hard.write_json(folder / "reply.json", agent)
    monkeypatch.setattr(hard, "BUDGET", 0.002)
    hard.remaining(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    hard.write_json(other / "start.json", {})
    hard.write_json(other / "cost.json", {"usd": 0.001})
    with pytest.raises(ValueError, match="Cumulative estimate"):
        hard.suggest(None, tmp_path)
    proposal.assert_not_called()


def test_graded_failure_only_sends_topic_and_counts(tmp_path, exhausted, proposal):
    folder, agent = exhausted
    agent.update(status="success", traces=[{"tool_name": "Edit", "file_written": True, "target": PRIVATE}],
                 task={"counts": {"success": 1}})
    patch = (PRIVATE + "-diff").encode()
    (folder / "prediction.diff").write_bytes(patch)
    private_case = "pytest-dev__pytest-" + DEV
    pin = dict(hard.CASES[private_case], suite=PRIVATE + "-suite")
    hard.write_json(tmp_path / "plan.json", {"cases": {DEV: pin}})
    goals, regressions = pin["counts"]
    result = dict(verdict="fail", tests=goals + regressions, passed=goals + regressions - 2,
                  fail_to_pass={"total": goals, "passed": goals - 1},
                  pass_to_pass={"total": regressions, "passed": regressions - 1},
                  failed=[PRIVATE + "-hidden-check", PRIVATE + "-regression"], output=PRIVATE + "-grader",
                  suite_sha256=pin["suite"], patch_sha256=hard.digest(patch))
    (folder / "grade").mkdir()
    hard.write_json(folder / "grade/result.json", result)
    run = dict(case_id=private_case, run_id="001122334455", kind="agent", status="fail", agent=agent,
               policy={"id": "base", "sha256": hard.policy.fingerprint("base")}, verification=result,
               experiment={"split": "dev", "repeat": 0}, fingerprint=pin["archive_sha"], changed=[PRIVATE])
    hard.write_json(folder / "run.json", run)
    hard.inputs.side_effect = None
    hard.inputs.return_value = (None, None, "Public issue:\nmissing default " + PRIVATE, None)
    hard.suggest(None, tmp_path)
    hard.inputs.assert_called_once_with(None, DEV)
    proposal.assert_called_once()
    args = proposal.call_args.kwargs
    item, = args["evidence"]
    assert item["case_alias"] == "dev-1" and item["topics"] == ["defaults"]
    assert item["goal_checks_missed"] == item["regression_checks_lost"] == 1
    assert item["changed_files"] == 1 and item["category"] == "acceptance_failed"
    for secret in (PRIVATE, private_case, pin["archive_sha"], hard.digest(patch)):
        assert secret not in json.dumps(args)
