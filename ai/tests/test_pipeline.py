"""ai.pipeline 단위 테스트 — tmp_path 의 합성 실행 폴더만 쓴다(Jenkins·Docker·DB·브라우저·외부 네트워크 없음)."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from ai import collect as C
from ai import pipeline as PL
from ai import providers as P
from ai import triage as T
from ai.tests.test_collect import failure, suites, tc_xml
from ai.tests.test_triage import FakeClaude

FAIL_MSG = "AssertionError: assert 500 == 200"
CLAUDE_KEY = "sk-ant-test-SyntheticPipeline000777"


# ---------- 합성 입력 ----------

def junit_failed() -> str:
    return suites(tc_xml("tests.test_a", "test_ok"),
                  tc_xml("tests.test_a", "test_bad", failure(FAIL_MSG, "tests/test_a.py:9: AssertionError")))


def junit_passed() -> str:
    return suites(tc_xml("tests.test_a", "test_ok"), tc_xml("tests.test_a", "test_ok2"))


def make_run(tmp_path: Path, xml: str | bytes | None) -> Path:
    run = tmp_path / "base" / "run"
    (run / "junit").mkdir(parents=True)
    if xml is not None:
        data = xml if isinstance(xml, bytes) else xml.encode("utf-8")
        (run / "junit" / "results.xml").write_bytes(data)
    return run


def analyze(tmp_path, run, rc, *extra, out_name="ai"):
    out = tmp_path / "base" / out_name
    code = PL.main(["analyze", "--run-dir", str(run), "--out-dir", str(out), "--base", str(tmp_path / "base"),
                    "--test-exit-code", str(rc), *extra])
    return code, out


def summary(out: Path) -> dict:
    return json.loads((out / PL.SUMMARY).read_text(encoding="utf-8"))


def verdict(out: Path, *extra) -> tuple[int, dict]:
    code = PL.main(["verdict", "--out-dir", str(out), *extra])
    return code, summary(out)


def tree_hashes(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def no_triage(monkeypatch):
    called = []
    monkeypatch.setattr(PL.T, "main", lambda argv: called.append(argv) or pytest.fail("triage called"))
    return called


# ---------- 테스트 결과 판정 ----------

def test_passed_tests_skip_ai_and_succeed(tmp_path, no_triage):
    run = make_run(tmp_path, junit_passed())
    code, out = analyze(tmp_path, run, 0)
    s = summary(out)
    assert code == PL.EXIT_OK and s["test"]["status"] == "passed" and s["test"]["junit"]["testcases"] == 2
    assert s["ai"]["status"] == "skipped" and s["ai"]["skip_reason"] == "tests_passed"
    assert not (out / PL.CONTEXT).exists() and not (out / PL.RESULT).exists()
    code, s = verdict(out)
    assert code == PL.EXIT_OK and s["final"]["build_result"] == "SUCCESS" and s["final"]["ai_result"] == "skipped"


def test_failed_tests_mock_analysis_keeps_build_failure(tmp_path):
    run = make_run(tmp_path, junit_failed())
    code, out = analyze(tmp_path, run, 1, "--build-id", "agentic-7")
    s = summary(out)
    assert code == PL.EXIT_OK and s["test"]["status"] == "failed" and s["test"]["junit"]["failed_testcases"] == 1
    ai = s["ai"]
    assert ai["collect_exit_code"] == 0 and ai["triage_exit_code"] == 0 and ai["status"] == "completed"
    assert ai["is_mock"] is True and ai["real_analysis"] is False and ai["external_send"] is False
    assert ai["analysis_status"] == "completed_with_warnings"       # mock_result_not_real_analysis 경고
    result = json.loads((out / PL.RESULT).read_text(encoding="utf-8"))
    assert result["is_mock"] is True and any(w["code"] == "mock_result_not_real_analysis" for w in result["warnings"])
    code, s = verdict(out)
    f = s["final"]
    assert code == PL.EXIT_FAILURE and f["build_result"] == "FAILURE" and "tests_failed" in f["reasons"]
    assert f["ai_result"] == "ok" and f["is_mock"] is True and f["real_analysis"] is False


@pytest.mark.parametrize("xml,reason", [(None, "junit_missing"), ("<testsuites><testsuite>", "junit_parse_error"),
                                        (b"\xff\xfe<bad", "junit_encoding_not_allowed"), ("<html/>", "junit_unexpected_root")])
@pytest.mark.parametrize("rc", [0, 1])
def test_missing_or_broken_junit_is_execution_error(tmp_path, no_triage, xml, reason, rc):
    run = make_run(tmp_path, xml)
    code, out = analyze(tmp_path, run, rc)
    s = summary(out)
    assert code == PL.EXIT_OK and s["test"]["status"] == "execution_error" and s["test"]["analyzable"] is False
    assert any(reason in r for r in s["test"]["reasons"]), s["test"]["reasons"]
    assert s["ai"]["skip_reason"] == "test_result_not_analyzable" and not (out / PL.CONTEXT).exists()
    code, s = verdict(out)
    assert code == PL.EXIT_FAILURE and s["final"]["build_result"] == "FAILURE"


def test_exit0_with_failed_or_no_testcases_is_not_success(tmp_path, no_triage):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 0)
    assert summary(out)["test"]["reasons"] == ["exit0_but_failed_testcases"]
    assert verdict(out)[1]["final"]["build_result"] == "FAILURE"
    run2 = make_run(tmp_path / "b", suites())
    code, out2 = analyze(tmp_path / "b", run2, 0)
    assert summary(out2)["test"]["reasons"] == ["exit0_but_no_testcases"]
    assert verdict(out2)[0] == PL.EXIT_FAILURE


def test_exit1_without_failed_testcases_is_not_analyzed(tmp_path, no_triage):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_passed()), 1)
    s = summary(out)
    assert s["test"]["status"] == "execution_error" and s["test"]["reasons"] == ["exit1_without_failed_testcases"]
    assert s["ai"]["collect_exit_code"] is None and verdict(out)[0] == PL.EXIT_FAILURE


@pytest.mark.parametrize("rc", [2, 3, 4, 5, -1, 137])
def test_abnormal_pytest_exit_is_not_analyzed(tmp_path, no_triage, monkeypatch, rc):
    monkeypatch.setattr(PL.C, "main", lambda argv: pytest.fail("collect called"))
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), rc)
    s = summary(out)
    assert s["test"]["status"] == "execution_error" and s["test"]["reasons"] == [f"pytest_exit_{rc}"]
    assert s["ai"]["status"] == "skipped" and not (out / PL.CONTEXT).exists()
    assert verdict(out)[1]["final"]["build_result"] == "FAILURE"


def test_ai_mode_off_skips_analysis(tmp_path, no_triage):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1, "--ai-mode", "off")
    assert summary(out)["ai"]["skip_reason"] == "ai_mode_off" and verdict(out)[0] == PL.EXIT_FAILURE


# ---------- AI 단계 오류 ----------

def test_collect_failure_blocks_triage(tmp_path, no_triage, monkeypatch):
    monkeypatch.setattr(PL.C, "main", lambda argv: C.EXIT_SIZE)
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1)
    s = summary(out)
    assert code == PL.EXIT_AI_ERROR and s["ai"]["status"] == "collect_failed" and s["ai"]["collect_exit_code"] == 4
    assert no_triage == [] and s["ai"]["triage_exit_code"] is None
    code, s = verdict(out)
    assert s["final"]["build_result"] == "FAILURE" and s["final"]["ai_result"] == "error"


@pytest.mark.parametrize("scenario", ["refusal", "truncated", "invalid_json", "unknown_id"])
def test_rejected_ai_response_is_ai_error_not_saved(tmp_path, scenario):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1, "--mock-scenario", scenario)
    s = summary(out)
    assert code == PL.EXIT_AI_ERROR and s["ai"]["status"] == "rejected" and s["ai"]["triage_exit_code"] == 15
    assert s["ai"]["analysis_status"] == "rejected" and s["ai"]["analyses"] == 0
    code, s = verdict(out)
    assert s["final"]["build_result"] == "FAILURE" and s["final"]["ai_result"] == "error"


def test_mock_provider_error_is_ai_error(tmp_path):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1, "--mock-scenario", "server_error")
    assert code == PL.EXIT_AI_ERROR and summary(out)["ai"]["status"] == "provider_error"


def test_needs_review_is_recorded(tmp_path):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1, "--mock-scenario", "bad_evidence")
    s = summary(out)
    assert code == PL.EXIT_OK and s["ai"]["needs_review"] is True
    assert "evidence_unverified:F001" in s["ai"]["review_reasons"]
    code, s = verdict(out)
    assert s["final"]["needs_review"] is True and s["final"]["build_result"] == "FAILURE"


def test_step_error_prevents_success(tmp_path):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_passed()), 0)
    code, s = verdict(out, "--step-error", "report", "--step-error", "BAD NAME!")
    assert code == PL.EXIT_FAILURE and s["final"]["reasons"] == ["step_error:report"]


# ---------- Anthropic 승인 경로 (가짜 transport) ----------

@pytest.fixture
def claude(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    fake = FakeClaude(analyses=[{"failure_id": "F001", "category": "application_bug", "confidence": "medium",
                                 "observed_failure": "500 응답.", "suspected_root_cause": "서버 오류로 보인다.",
                                 "evidence": [{"ref": "F001.event1.message", "quote": "assert 500 == 200"}],
                                 "recommended_actions": ["서버 로그를 확인한다."], "limitations": []}])
    monkeypatch.setattr(P, "_urllib_transport", fake)
    return fake


def dry(tmp_path):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1, "--ai-mode", "anthropic", "--model", "c-1")
    return code, out, summary(out)


def send(out, decision, sha=None, approver="reviewer"):
    argv = ["send", "--out-dir", str(out), "--decision", decision, "--approver", approver]
    if sha:
        argv += ["--approve-sha256", sha]
    return PL.main(argv), summary(out)


def test_anthropic_analyze_is_dry_run_only(tmp_path, claude, net_guard):
    code, out, s = dry(tmp_path)
    ai = s["ai"]
    assert code == PL.EXIT_OK and ai["status"] == "awaiting_approval" and len(ai["request_sha256"]) == 64
    assert ai["safety_passed"] is True and ai["external_send"] is False and ai["send_attempted"] is False
    assert (out / "review" / "request_body.json").is_file() and not (out / PL.RESULT).exists()
    assert claude.calls == [] and net_guard == []
    assert verdict(out)[1]["final"]["ai_result"] == "awaiting_or_not_sent"


def test_anthropic_requires_model(tmp_path):
    code = PL.main(["analyze", "--run-dir", str(make_run(tmp_path, junit_failed())), "--out-dir",
                    str(tmp_path / "base" / "ai"), "--base", str(tmp_path / "base"), "--test-exit-code", "1",
                    "--ai-mode", "anthropic"])
    assert code == PL.EXIT_INPUT and not (tmp_path / "base" / "ai").exists()


def test_sha_mismatch_does_not_send(tmp_path, claude):
    code, out, s = dry(tmp_path)
    wrong = "0" * 64 if s["ai"]["request_sha256"] != "0" * 64 else "1" * 64
    for bad in (wrong, s["ai"]["request_sha256"][:16], "not-a-sha"):
        code, s2 = send(out, "approved", bad)
        assert code == PL.EXIT_NOT_SENT and s2["ai"]["approval"]["decision"] == "sha256_mismatch"
        assert s2["ai"]["status"] == "not_approved"
        s2["ai"]["status"] = "awaiting_approval"                   # 다음 사례를 위해 대기 상태로 되돌린다
        (out / PL.SUMMARY).write_text(json.dumps(s2), encoding="utf-8")
    assert claude.calls == [] and not (out / PL.ATTEMPTED).exists()


@pytest.mark.parametrize("decision", ["rejected", "timeout", "aborted"])
def test_rejected_or_timeout_does_not_send(tmp_path, claude, decision):
    code, out, s = dry(tmp_path)
    code, s2 = send(out, decision, s["ai"]["request_sha256"])
    assert code == PL.EXIT_NOT_SENT and s2["ai"]["status"] == "not_approved"
    assert s2["ai"]["approval"]["decision"] == decision and claude.calls == []
    assert not (out / PL.ATTEMPTED).exists()
    code, s3 = verdict(out)
    assert code == PL.EXIT_FAILURE and s3["final"]["build_result"] == "FAILURE"


def test_approved_send_once_and_duplicate_blocked(tmp_path, claude):
    code, out, s = dry(tmp_path)
    sha = s["ai"]["request_sha256"]
    code, s2 = send(out, "approved", sha)
    assert code == PL.EXIT_OK and len(claude.calls) == 1
    assert claude.calls[0] == (out / "review" / "request_body.json").read_bytes()   # 검토한 바이트 그대로
    ai = s2["ai"]
    assert ai["send_attempted"] is True and ai["external_send"] is True and ai["is_mock"] is False
    assert ai["status"] == "completed" and ai["real_analysis"] is True and (out / PL.ATTEMPTED).is_file()
    assert "approver" not in json.dumps(ai["approval"]).replace("approver_recorded", "")  # 이름은 저장하지 않는다
    code, s3 = send(out, "approved", sha)
    assert code == PL.EXIT_NOT_SENT and len(claude.calls) == 1 and s3["ai"]["duplicate_send_blocked"] is True
    code, s4 = verdict(out)
    assert code == PL.EXIT_FAILURE and s4["final"]["ai_result"] == "ok" and s4["final"]["real_analysis"] is True


def test_existing_attempt_marker_blocks_send(tmp_path, claude):
    code, out, s = dry(tmp_path)
    (out / PL.ATTEMPTED).write_text("x", encoding="utf-8")
    code, s2 = send(out, "approved", s["ai"]["request_sha256"])
    assert code == PL.EXIT_NOT_SENT and claude.calls == [] and s2["ai"]["duplicate_send_blocked"] is True


def test_provider_error_after_attempt_is_not_retried(tmp_path, claude):
    claude.status = 500
    code, out, s = dry(tmp_path)
    code, s2 = send(out, "approved", s["ai"]["request_sha256"])
    assert code == PL.EXIT_AI_ERROR and s2["ai"]["status"] == "provider_error" and len(claude.calls) == 1
    code, _ = send(out, "approved", s["ai"]["request_sha256"])
    assert code == PL.EXIT_NOT_SENT and len(claude.calls) == 1


def test_send_requires_anthropic_mode(tmp_path):
    code, out = analyze(tmp_path, make_run(tmp_path, junit_failed()), 1)
    assert PL.main(["send", "--out-dir", str(out), "--decision", "approved", "--approve-sha256", "a" * 64]) \
        == PL.EXIT_INPUT
    assert not (out / PL.ATTEMPTED).exists()


def test_missing_api_key_counts_as_attempt_without_network(tmp_path, claude, monkeypatch):
    code, out, s = dry(tmp_path)
    monkeypatch.delenv(P.ANTHROPIC_API_KEY_ENV)
    code, s2 = send(out, "approved", s["ai"]["request_sha256"])
    assert code == PL.EXIT_AI_ERROR and s2["ai"]["status"] == "not_approved" and claude.calls == []
    assert (out / PL.ATTEMPTED).is_file()                          # 빌드당 1회: 다시 보내지 않는다


# ---------- 출력 경로 ----------

def test_existing_out_dir_is_not_reused(tmp_path, no_triage):
    run = make_run(tmp_path, junit_passed())
    (tmp_path / "base" / "ai").mkdir()
    (tmp_path / "base" / "ai" / "keep.txt").write_text("x", encoding="utf-8")
    code, out = analyze(tmp_path, run, 0)
    assert code == PL.EXIT_OUTPUT and (out / "keep.txt").read_text(encoding="utf-8") == "x"
    assert not (out / PL.SUMMARY).exists()
    code, out2 = analyze(tmp_path, run, 0, out_name="ai2")
    assert code == PL.EXIT_OK
    code, _ = analyze(tmp_path, run, 0, out_name="ai2")              # 두 번째 실행은 같은 폴더를 쓰지 않는다
    assert code == PL.EXIT_OUTPUT


@pytest.mark.parametrize("where", ["outside", "base_itself", "inside_run", "dotdot"])
def test_out_dir_must_be_inside_base_and_outside_run(tmp_path, where):
    run = make_run(tmp_path, junit_passed())
    base = tmp_path / "base"
    out = {"outside": tmp_path / "elsewhere", "base_itself": base, "inside_run": run / "ai",
           "dotdot": base / ".." / "escape"}[where]
    code = PL.main(["analyze", "--run-dir", str(run), "--out-dir", str(out), "--base", str(base),
                    "--test-exit-code", "0"])
    assert code == PL.EXIT_OUTPUT
    assert not (tmp_path / "elsewhere").exists() and not (tmp_path / "escape").exists() and not (run / "ai").exists()


def test_symlinked_out_dir_parent_is_rejected(tmp_path):
    run = make_run(tmp_path, junit_passed())
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "base" / "link"
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink 을 만들 수 없는 환경")
    code = PL.main(["analyze", "--run-dir", str(run), "--out-dir", str(link / "ai"), "--base", str(tmp_path / "base"),
                    "--test-exit-code", "0"])
    assert code == PL.EXIT_OUTPUT and list(target.iterdir()) == []


def test_inputs_unchanged_and_no_absolute_paths_in_outputs(tmp_path):
    run = make_run(tmp_path, junit_failed())
    before = tree_hashes(run)
    code, out = analyze(tmp_path, run, 1)
    verdict(out)
    assert tree_hashes(run) == before
    text = (out / PL.SUMMARY).read_text(encoding="utf-8")
    assert str(tmp_path) not in text and str(tmp_path).replace("\\", "/") not in text
    assert CLAUDE_KEY not in text


def test_unknown_subcommand_and_internal_error(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        PL.main(["nope"])
    monkeypatch.setattr(PL, "inspect_junit", lambda run: 1 / 0)
    code, _ = analyze(tmp_path, make_run(tmp_path, junit_passed()), 0)
    err = capsys.readouterr().err
    assert code == PL.EXIT_INTERNAL and "ZeroDivisionError" in err
