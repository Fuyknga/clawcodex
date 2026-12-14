"""Exercise the full pilot schedule without Docker, API calls or a private dataset."""
import json
from pathlib import Path

import pytest

from src.evaluation import cli, swe_pilot as pilot, swe_worker
from src.evaluation.cases import digest, write_json
from src.evolution import policy


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    files = tmp_path / "archives"
    files.mkdir()
    (files / f"{pilot.CASE}.tar.gz").write_bytes(b"archive")
    monkeypatch.setattr(pilot, "ARCHIVE_SHA", digest(b"archive"))
    monkeypatch.setattr(pilot, "load_instance", lambda _: {
        "problem_statement": "public", "patch": "secret-answer", "test_patch": "secret-tests"})
    monkeypatch.setattr(pilot, "runner_version", lambda: {"commit": "mock"})
    monkeypatch.setattr(pilot, "wheel_bundle", lambda _: b"wheels")
    for name, ok in [("baseline", False), ("gold", True)]:
        d = tmp_path / "reports" / f"cal-{name}"
        d.mkdir(parents=True)
        write_json(d / "result.json", dict(
            instance_id=pilot.CASE, image_id=pilot.IMAGE, verdict="pass" if ok else "fail",
            harness=pilot.HARNESS, skipped=[], baseline=not ok, test_exit=int(not ok),
            tests=109, passed=108+int(ok), pass_to_pass={"total": 108, "passed": 108},
            fail_to_pass={"total": 1, "passed": int(ok)}, suite_sha256="suite",
            patch_sha256=digest(b"secret-answer" if ok else b"")))
    return tmp_path


@pytest.mark.parametrize("bad", ["image_id", "test_exit", "suite_sha256", "patch_sha256", "pass_to_pass"])
def test_invalid_calibration_stops_before_model(prepared, bad):
    target = prepared / "reports/cal-gold/result.json"
    item = pilot._read(target)
    item[bad] = "invalid"
    target.write_text(json.dumps(item))
    with pytest.raises(ValueError):
        pilot._prepare(prepared)


def test_default_is_dry_and_json_is_clean(prepared, capsys):
    assert cli.main(["swe", "--runtime", str(prepared), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["max_attempts"] == 2 and "secret" not in str(data)
    assert not (prepared / "pairs").exists()


@pytest.fixture
def simulated(prepared, monkeypatch):
    calls = []

    def extract(archive, dest):
        (dest / "src").mkdir(parents=True)
        (dest / "src/task.py").write_bytes(b"flag = 0\n")
        return {"src/task.py": "same"}

    def worker(workspace, prompt, settings):
        assert "public" in prompt and "secret" not in prompt
        assert (workspace / "src/task.py").read_bytes() == b"flag = 0\n"
        (workspace / "src/task.py").write_bytes(b"flag = 1\n")
        calls.append(settings["policy"])
        return dict(status="success", cost_usd=0.01, permission_mode="default",
                    provider=settings["provider"], model=settings["model"],
                    injected_sha256=policy.fingerprint(settings["policy"]))

    def verify(runtime, patch, output):
        calls.append("score")
        return dict(verdict="pass", tests=109, passed=109, failed=[], skipped=[],
                    suite_sha256="suite", patch_sha256=digest(patch.read_bytes()))

    monkeypatch.setattr(pilot, "extract_workspace", extract)
    monkeypatch.setattr(swe_worker, "run_swe_agent", worker)
    monkeypatch.setattr(pilot, "_verify", verify)
    return prepared, calls


def test_budget_stops_before_second_attempt(simulated):
    root, calls = simulated
    with pytest.raises(ValueError, match="budget reached"):
        pilot._generate(root, *pilot._prepare(root), 0.01)
    assert calls == ["base"]


def test_score_replay_and_patch_integrity(simulated):
    root, calls = simulated
    plan, archive, prompt = pilot._prepare(root)
    folder = Path(pilot._generate(root, plan, archive, prompt, 0.10)["folder"])
    assert calls == ["base", "siblings"]
    first = pilot._score(root, plan, folder)
    again = pilot._score(root, dict(plan, runner={"commit": "next"}), folder)
    assert first["folder"] != again["folder"]
    assert first["comparison"] == again["comparison"]
    assert first["comparison"]["decision"] == "keep" and not first["deployed"]
    assert again["scoring_runner"] != again["generation_runner"]
    (folder / "siblings/prediction.diff").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="changed since generation"):
        pilot._score(root, plan, folder)
    assert calls == ["base", "siblings"] + ["score"] * 4
