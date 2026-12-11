"""ai.repair (Phase 7 M2) — 합성 앱·합성 결함·합성 M4 응답·임시 계획 파일만 쓴다. 실제 D1~D3·앱·DB·네트워크·API 를 쓰지 않는다.
실제 pytest 하위 프로세스는 작은 합성 앱으로 2건(성공·실패 복원)만 돌리고, 나머지는 가짜 테스트 실행기를 쓴다."""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest

from ai import inject as I
from ai import repair as R

MAIN = '''\
def dedup(tags):
    seen = set()
    out = []
    for tag in tags:
        if tag.casefold() not in seen:  # 대소문자 무시
            seen.add(tag.casefold())
            out.append(tag)
    return out


def double(x):
    return x * 2
'''
TESTS = '''\
import main


def test_alpha():
    assert main.dedup(["Work", "work"]) == ["Work"]


def test_beta():
    assert main.dedup(["a", "b"]) == ["a", "b"]


def test_gamma():
    assert main.double(2) == 4
'''
ORIG = ["        if tag.casefold() not in seen:  # 대소문자 무시", "            seen.add(tag.casefold())"]
BAD = ["        if tag not in seen:  # 대소문자 무시", "            seen.add(tag)"]
A, B, G = "tests/test_api.py::test_alpha", "tests/test_api.py::test_beta", "tests/test_api.py::test_gamma"
HTML = "<!DOCTYPE html><p>합성 화면</p>\n"                                     # (M2.1) 읽기 전용 의존 파일
REVIEW = ["code_evidence_quote_mismatch:F002", "evidence_partially_verified:F002"]


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def fake_app(root: Path) -> Path:
    files = {"main.py": MAIN, "tests/test_api.py": TESTS, "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
             "tests/conftest.py": "# 합성\n", "tests/server_logs.py": "x = 1\n", "db.py": "x = 1\n", "auth.py": "x = 1\n",
             "templates/index.html": HTML}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
    (root / ".env").write_text("SECRET=1")                                       # 복사 대상이 아니다
    return root


def defect_doc() -> dict:
    return {"id": "D1", "summary": "합성 결함 요약",
            "mutation": {"file": "main.py", "original": "\n".join(ORIG) + "\n", "replacement": "\n".join(BAD) + "\n"},
            "targets": {"expected_fail": [A], "expected_pass": [B]},
            "expected_failures": {A: {"status": "failed", "phase": "call", "exception_type": "AssertionError",
                                      "message_contains": ["Work"]}},
            "ground_truth": {"location": {"file": "main.py", "function": "dedup"}, "category": "application_bug",
                             "acceptable_categories": ["application_bug"], "fix_side": "application",
                             "change_kind": "modify_condition", "fix_direction": "합성 수정 방향"}}


def proposal(file_sha, path="main.py", start=5, end=7, side="application", **over):
    p = {"target": {"ref": "F001.code1", "line_start": start, "line_end": end, "path": path, "file_sha256": file_sha,
                    "file_side": side},
         "side": side, "change_kind": "modify_condition", "description": "대소문자 무시 키로 비교",
         "target_verified": True, "side_matches_file": True, "checks": []}
    p.update(over)
    return p


def result_doc(file_sha, needs_review=False, analyses=None) -> dict:
    return {"label": "D1-D", "condition": "D", "analysis_status": "completed",
            "validator": {"needs_review": needs_review, "review_reasons": REVIEW if needs_review else []},
            "analyses": analyses or [{"failure_id": "F001", "fix_proposals": [proposal(file_sha)],
                                      "retest": {"scope": "related_file", "nodeids": [
                                          {"nodeid": A, "status": "verified"}, {"nodeid": G, "status": "verified"},
                                          {"nodeid": "tests/test_api.py::test_nope", "status": "not_in_test_index"}]}}]}


def spec_doc(**edit) -> dict:
    e = {"file": "main.py", "line_start": 5, "line_end": 6, "old": BAD, "new": ORIG}
    e.update(edit)
    return {"case": "D1", "author": "claude-code", "basis": "AI 제안 인용(합성)",
            "proposals": [{"failure_id": "F001", "index": 0}], "edit": e}


class Env:
    def __init__(self, tmp_path: Path, spec=None, result=None, full=True):
        self.app = fake_app(tmp_path / "app")
        self.base = tmp_path / "base"
        self.defect_sha = sha(MAIN.replace("\n".join(ORIG), "\n".join(BAD)).encode("utf-8"))
        self.write("defects/D1.json", defect_doc())
        self.write("results/D1-D.json", result if result is not None else result_doc(self.defect_sha))
        self.write("patches/D1.json", spec if spec is not None else spec_doc())
        self.full = full
        self.write_plan()

    def write(self, rel, doc):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def write_plan(self, **case_over):
        rsha = sha((self.base / "results/D1-D.json").read_bytes())
        case = {"defect": "defects/D1.json", "result": "results/D1-D.json", "result_sha256": rsha,
                "patch": "patches/D1.json", "full_regression": self.full, **case_over}
        self.write("plan.json", {"experiment": "t", "description": "합성", "out_dir": "test-results/phase7/t",
                                 "cases": {"D1": case}})

    @property
    def plan(self):
        return R.load_plan(self.base / "plan.json", self.base)

    @property
    def out(self) -> Path:
        return self.base / "test-results/phase7/t/D1"

    def prepare(self):
        return R.cmd_prepare(self.plan, "D1", app_dir=self.app, out=lambda *_: None)

    def report(self, step="prepare"):
        return json.loads((self.out / step / "report.json").read_text(encoding="utf-8"))

    def approve(self):
        return self.report()["approval_sha256"]

    def apply(self, approve="auto", ack=None, base_ack=None):
        return R.cmd_apply(self.plan, "D1", self.approve() if approve == "auto" else approve, ack, app_dir=self.app,
                           out=lambda *_: None, baseline_ack=base_ack)


def make_runner(monkeypatch, status=None, exc=None, write_extra=False, sleep=0.0, full_extra=None, touch=None):
    """복사본 main.py 내용으로 결과를 정하는 가짜 실행기. status 로 대상별 결과를 덮어쓸 수 있다."""
    calls = []

    def run(src, run_dir, args):
        calls.append((run_dir.name, list(args)))
        if sleep:
            time.sleep(sleep)
        if exc and run_dir.name.startswith("apply"):
            raise exc
        if write_extra and run_dir.name.startswith("apply"):
            (src / "stray.txt").write_text("x")
        if touch and run_dir.name == touch[0]:                                    # (M2.1) 테스트 중 의존 파일 변경·삭제
            touch[1](src / "templates/index.html")
        fixed = "tag.casefold() not in seen" in (src / "main.py").read_text(encoding="utf-8")
        st = {A: "passed" if fixed else "failed", B: "passed", G: "passed"}
        if full_extra and args == [R.FULL_FILE]:
            st.update(full_extra(fixed))
        if status and run_dir.name.startswith("apply"):
            st.update(status)
        names = list(st) if args == [R.FULL_FILE] else args
        outcomes = {n: {"status": st.get(n, "missing")} for n in names if st.get(n, "missing") != "missing"}
        ok = all(v["status"] == "passed" for v in outcomes.values())
        return {"exit_code": 0 if ok else 1, "outcomes": outcomes, "load_ok": True}
    monkeypatch.setattr(R, "run_tests", run)
    return calls


# ---------- 실제 pytest 하위 프로세스 (합성 앱) ----------

def test_real_success_cycle_with_subprocess(tmp_path):
    env = Env(tmp_path)
    app_before = R.app_hashes(env.app)
    assert env.prepare() == R.EXIT_OK
    p = env.report()
    assert p["status"] == "prepared" and p["defect_tests"]["ok"] and p["full_regression_baseline"]["usable"]
    assert p["defect_tests"]["targets"][A]["status"] == "failed" and p["full_regression_baseline"]["total"] == 3
    assert sha((env.out / "src/main.py").read_bytes()) == env.defect_sha                 # prepare 는 적용하지 않는다
    assert env.apply() == R.EXIT_OK
    a = env.report("apply")
    assert a["status"] == "passed" and a["success"] and a["tests_after"]["ok"] and a["full_regression_after"]["ok"]
    assert a["restored_to_defect_state"] and a["src_cleaned"] and not (env.out / "src").exists()
    assert a["original_app_unchanged"] and R.app_hashes(env.app) == app_before and a["api_calls"] == 0
    with pytest.raises(R.RepairError, match="already_attempted"):
        env.apply()
    assert R.cmd_summary(env.plan, out=lambda *_: None) == R.EXIT_OK
    s = json.loads((env.base / "test-results/phase7/t/summary.json").read_text(encoding="utf-8"))["cases"]["D1"]
    assert s["success"] and s["post_hoc"] == {"gt_file_match": True, "fix_side_matches_gt": True,
                                              "edit_overlaps_defect_lines": True, "patched_bytes_equal_original": True}


def test_real_failed_fix_is_restored_with_subprocess(tmp_path):
    wrong = ["        if tag.lower() not in seen:  # 대소문자 무시", "            seen.add(tag)"]    # 여전히 틀린 수정
    env = Env(tmp_path, spec=spec_doc(new=wrong), full=False)
    assert env.prepare() == R.EXIT_OK
    assert env.apply() == R.EXIT_VERIFY
    a = env.report("apply")
    assert a["status"] == "failed" and not a["success"] and a["failure_reason"] == "tests_not_passing"
    assert a["tests_after"]["targets"][A]["status"] == "failed" and "full_regression_after" not in a
    assert a["restored_to_defect_state"] and a["src_cleaned"] and a["original_app_unchanged"]


# ---------- prepare ----------

def test_prepare_records_scope_and_does_not_apply(tmp_path, monkeypatch):
    calls = make_runner(monkeypatch)
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_OK
    p = env.report()
    assert p["test_scope"]["targets"] == {A: "passed", B: "passed", G: "passed"}             # 대상·대조·AI 재테스트
    assert p["test_scope"]["ai_retest_nodeids"] == [A, G] and p["test_scope"]["full_regression"] is True
    assert p["required_review_ack"] == [] and p["patch"]["side"] == "application" and p["api_calls"] == 0
    assert [c[0] for c in calls] == ["prepare-targets", "prepare-full"]
    diff = (env.out / "prepare/patch.diff").read_text(encoding="utf-8")
    assert "-        if tag not in seen" in diff and "+        if tag.casefold() not in seen" in diff
    mat = json.loads((env.out / "prepare/approval.json").read_text(encoding="utf-8"))
    assert R._sha(R.canonical(mat["material"])) == p["approval_sha256"]
    assert set(mat["material"]) >= {"plan", "patch_spec_sha256", "result_sha256", "proposals", "edit",
                                    "target_sha256_before", "test_scope", "required_review_ack"}
    assert sha((env.out / "src/main.py").read_bytes()) == env.defect_sha and not (env.out / "attempt.json").exists()


def test_prepare_stops_when_defect_not_reproduced(tmp_path, monkeypatch):
    def run(src, run_dir, args):
        return {"exit_code": 0, "outcomes": {n: {"status": "passed"} for n in args}, "load_ok": True}
    monkeypatch.setattr(R, "run_tests", run)
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_DEFECT
    assert env.report()["stop_reason"] == "defect_not_reproduced" and not (env.out / "prepare/approval.json").exists()


@pytest.mark.parametrize("extra, detail", [
    ({B: "failed"}, "control_not_passing"),                                       # 정상 대조 실패
    ({A: "passed"}, "expected_fail_not_failing"),                                 # 예상 실패가 통과
    ({A: "missing"}, "target_missing"),                                           # 예상 실패 누락
    ({G: "error"}, "error_status"),                                               # 오류(수집·setup) 는 추가 실패로 받지 않는다
])
def test_prepare_stops_when_full_regression_unusable(tmp_path, monkeypatch, extra, detail):
    make_runner(monkeypatch, full_extra=lambda fixed: extra)
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_DEFECT
    r = env.report()
    assert r["stop_reason"] == "full_regression_unavailable" and detail in r["stop_detail"].split(",")
    assert not (env.out / "prepare/approval.json").exists()


@pytest.mark.parametrize("spec, code", [
    (spec_doc(line_start=8, line_end=8, old=["    return out"], new=["    return list(out)"]), "edit_outside_proposal_range"),
    (spec_doc(file="tests/conftest.py", line_start=1, line_end=1, old=["# 합성"], new=["# x"]), "edit_file_not_allowed"),
    (spec_doc(old=["        if tag in seen:  # 대소문자 무시", "            seen.add(tag)"]), "edit_old_mismatch"),
    (spec_doc(new=BAD), "edit_noop"),
    (spec_doc(new=["x"] * 11), "edit_too_large"),
    (spec_doc(new=["        if tag.casefold() not in seen  # 문법 오류", "            seen.add(tag)"]),
     "patched_file_syntax_error"),
    ({**spec_doc(), "proposals": [{"failure_id": "F009", "index": 0}]}, "proposal_not_found"),
])
def test_prepare_rejects_out_of_scope_patches(tmp_path, monkeypatch, spec, code):
    make_runner(monkeypatch)
    env = Env(tmp_path, spec=spec)
    assert env.prepare() == R.EXIT_PATCH
    assert env.report()["stop_reason"] == code and not (env.out / "prepare/approval.json").exists()


@pytest.mark.parametrize("over, code", [
    ({"target_verified": False}, "proposal_not_verified"),
    ({"side_matches_file": False}, "proposal_not_verified"),
])
def test_prepare_rejects_unverified_proposals(tmp_path, monkeypatch, over, code):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.write("results/D1-D.json", result_doc(env.defect_sha, analyses=[
        {"failure_id": "F001", "fix_proposals": [proposal(env.defect_sha, **over)], "retest": {"nodeids": []}}]))
    env.write_plan()
    assert env.prepare() == R.EXIT_PATCH and env.report()["stop_reason"] == code


def test_prepare_rejects_proposal_for_other_file_state_and_side_mismatch(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.write("results/D1-D.json", result_doc(env.defect_sha, analyses=[
        {"failure_id": "F001", "fix_proposals": [proposal("0" * 64)], "retest": {"nodeids": []}}]))
    env.write_plan()
    assert env.prepare() == R.EXIT_PATCH and env.report()["stop_reason"] == "proposal_file_sha_differs_from_copy"
    env2 = Env(tmp_path / "2", spec=spec_doc(file="tests/test_api.py", line_start=5, line_end=5,
                                            old=['    assert main.dedup(["Work", "work"]) == ["Work"]'],
                                            new=['    assert main.dedup(["Work", "work"]) == ["Work"]  # x']))
    tsha = sha(TESTS.encode())
    env2.write("results/D1-D.json", result_doc(env2.defect_sha, analyses=[         # application 제안으로 테스트 파일 수정
        {"failure_id": "F001", "fix_proposals": [proposal(tsha, path="tests/test_api.py", start=4, end=6)],
         "retest": {"nodeids": []}}]))
    env2.write_plan()
    assert env2.prepare() == R.EXIT_PATCH and env2.report()["stop_reason"] == "side_file_mismatch"


def test_d2_style_two_proposals_merge_into_one_patch(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path, spec={**spec_doc(), "proposals": [{"failure_id": "F001", "index": 0},
                                                          {"failure_id": "F002", "index": 0}]})
    two = [{"failure_id": f, "fix_proposals": [proposal(env.defect_sha, start=5, end=6)], "retest": {"nodeids": []}}
           for f in ("F001", "F002")]
    env.write("results/D1-D.json", result_doc(env.defect_sha, analyses=two))
    env.write_plan()
    assert env.prepare() == R.EXIT_OK
    assert env.report()["patch"]["proposals"] == [{"failure_id": "F001", "index": 0}, {"failure_id": "F002", "index": 0}]
    for f2, code in ((proposal(env.defect_sha, start=6, end=6), "edit_outside_proposal_range"),
                     (proposal(env.defect_sha, start=5, end=6, side="test"), "proposal_sides_disagree")):
        e = Env(tmp_path / code, spec={**spec_doc(), "proposals": [{"failure_id": "F001", "index": 0},
                                                                   {"failure_id": "F002", "index": 0}]})
        e.write("results/D1-D.json", result_doc(e.defect_sha, analyses=[
            {"failure_id": "F001", "fix_proposals": [proposal(e.defect_sha)], "retest": {"nodeids": []}},
            {"failure_id": "F002", "fix_proposals": [f2], "retest": {"nodeids": []}}]))
        e.write_plan()
        assert e.prepare() == R.EXIT_PATCH and e.report()["stop_reason"] == code


# ---------- 테스트 약화 (AST) ----------

@pytest.mark.parametrize("after, finding", [
    (TESTS.replace('    assert main.double(2) == 4\n', '    main.double(2)\n'), "assert_changed"),
    (TESTS.replace('== ["Work"]', '== ["Work", "work"]'), "assert_changed"),
    (TESTS.replace("def test_gamma():", "@pytest.mark.skip\ndef test_gamma():"), "skip_or_xfail_added"),
    (TESTS.replace("def test_gamma():", "@pytest.mark.xfail\ndef test_gamma():"), "skip_or_xfail_added"),
    (TESTS.replace('    assert main.double(2) == 4\n', '    pytest.skip("x")\n    assert main.double(2) == 4\n'),
     "skip_or_xfail_added"),
    (TESTS.split("\n\ndef test_gamma")[0] + "\n", "test_function_set_changed"),
    (TESTS.replace("def test_gamma", "def check_gamma"), "test_function_set_changed"),
])
def test_weakening_findings(after, finding):
    assert finding in R.weakening_findings(TESTS, after)


def test_weakening_allows_non_assert_change():
    assert R.weakening_findings(TESTS, TESTS.replace("def test_alpha():\n", "def test_alpha():\n    x = 1\n")) == []


def test_test_side_patch_with_weakening_is_rejected(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    spec = spec_doc(file="tests/test_api.py", line_start=5, line_end=5,
                    old=['    assert main.dedup(["Work", "work"]) == ["Work"]'],
                    new=['    assert main.dedup(["Work", "work"]) is not None'])
    env = Env(tmp_path, spec=spec)
    tsha = sha(TESTS.encode())
    env.write("results/D1-D.json", result_doc(env.defect_sha, analyses=[
        {"failure_id": "F001", "fix_proposals": [proposal(tsha, path="tests/test_api.py", start=4, end=6, side="test")],
         "retest": {"nodeids": []}}]))
    env.write_plan()
    assert env.prepare() == R.EXIT_PATCH
    assert env.report()["stop_reason"] == "test_weakening" and env.report()["stop_detail"] == "assert_changed"


# ---------- apply: 승인 ----------

def test_apply_requires_exact_approval_and_leaves_no_attempt(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.prepare()
    for bad, code in ((None, "approval_required"), ("0" * 64, "approval_sha256_mismatch")):
        with pytest.raises(R.RepairError, match=code):
            env.apply(approve=bad)
    assert not (env.out / "attempt.json").exists() and sha((env.out / "src/main.py").read_bytes()) == env.defect_sha


def test_apply_detects_plan_result_spec_and_copy_changes(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    cases = []
    env = Env(tmp_path / "plan")
    env.prepare()
    env.full = False
    env.write_plan()                                                             # 확정 범위 축소 시도
    cases.append((env, "plan_changed"))
    env = Env(tmp_path / "result")
    env.prepare()
    r = result_doc(env.defect_sha)
    r["analyses"][0]["fix_proposals"][0]["description"] = "바뀐 응답"
    env.write("results/D1-D.json", r)                                           # 계획의 결과 SHA 와 달라진다
    cases.append((env, "result_sha256_mismatch"))
    env = Env(tmp_path / "spec")
    env.prepare()
    env.write("patches/D1.json", {**spec_doc(), "basis": "바뀐 근거"})
    cases.append((env, "patch_spec_changed"))
    env = Env(tmp_path / "copy")
    env.prepare()
    (env.out / "src/db.py").write_text("x = 2\n")                                # 승인 범위 밖 파일 변경
    cases.append((env, "copy_changed_since_prepare"))
    env = Env(tmp_path / "extra")
    env.prepare()
    (env.out / "src/tests/extra.py").write_text("x = 1\n")                       # 새 파일
    cases.append((env, "unexpected_file_set_in_copy"))
    for e, code in cases:
        with pytest.raises(R.RepairError, match=code):
            e.apply(approve=e.approve())
        assert not (e.out / "attempt.json").exists()


def test_needs_review_requires_exact_ack(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.write("results/D1-D.json", result_doc(env.defect_sha, needs_review=True))
    env.write_plan()
    env.prepare()
    assert env.report()["required_review_ack"] == REVIEW
    with pytest.raises(R.RepairError, match="review_ack_required"):
        env.apply()
    with pytest.raises(R.RepairError, match="review_ack_mismatch"):
        env.apply(ack=[REVIEW[0]])
    assert not (env.out / "attempt.json").exists()
    assert env.apply(ack=list(reversed(REVIEW))) == R.EXIT_OK and env.report("apply")["review_ack"] == REVIEW


def test_ack_without_review_is_rejected(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.prepare()
    with pytest.raises(R.RepairError, match="review_ack_mismatch"):
        env.apply(ack=["anything"])


def test_concurrent_apply_only_one_attempt(tmp_path, monkeypatch):
    calls = make_runner(monkeypatch, sleep=0.3)
    env = Env(tmp_path)
    env.prepare()
    approve, plan = env.approve(), env.plan
    results = []

    def go():
        try:
            results.append(R.cmd_apply(plan, "D1", approve, None, app_dir=env.app, out=lambda *_: None))
        except R.RepairError as exc:
            results.append(exc.code)
    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(map(str, results)) == ["0", "already_attempted"]
    assert sum(1 for c in calls if c[0].startswith("apply-targets")) == 1


def test_apply_does_not_read_defect_definition(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.prepare()
    monkeypatch.setattr(I, "load_defect", lambda *_: pytest.fail("apply must not read the defect definition"))
    assert env.apply() == R.EXIT_OK


# ---------- apply: 판정·복원 ----------

@pytest.mark.parametrize("kw, reason", [
    ({"status": {A: "failed"}}, "tests_not_passing"),
    ({"status": {A: "skipped"}}, "tests_not_passing"),
    ({"exc": R.RepairError("test_timeout", R.EXIT_VERIFY)}, "test_timeout"),
    ({"exc": RuntimeError("boom")}, "exception:RuntimeError"),
])
def test_failures_are_restored_and_not_success(tmp_path, monkeypatch, kw, reason):
    make_runner(monkeypatch, **kw)
    env = Env(tmp_path)
    env.prepare()
    assert env.apply() == R.EXIT_VERIFY
    a = env.report("apply")
    assert a["status"] == "failed" and a["success"] is False and a["failure_reason"] == reason
    assert a["restored_to_defect_state"] and a["src_cleaned"] and a["original_app_unchanged"]


def test_full_regression_failure_is_not_reduced_to_success(tmp_path, monkeypatch):
    make_runner(monkeypatch, full_extra=lambda fixed: {G: "failed"} if fixed else {})
    env = Env(tmp_path)
    env.prepare()
    assert env.apply() == R.EXIT_VERIFY
    a = env.report("apply")
    assert a["tests_after"]["ok"] and not a["full_regression_after"]["ok"] and a["success"] is False


def test_unexpected_file_written_during_tests_keeps_copy(tmp_path, monkeypatch):
    make_runner(monkeypatch, write_extra=True)
    env = Env(tmp_path)
    env.prepare()
    assert env.apply() == R.EXIT_RESTORE
    a = env.report("apply")
    assert a["status"] == "restore_failed" and a["failure_reason"] == "unexpected_file_set_in_copy"
    assert not a["src_cleaned"] and (env.out / "src").is_dir()                       # 복사본 보존


def test_restore_failure_keeps_copy(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.prepare()
    real, n = R.write_file, []

    def flaky(path, data):
        n.append(1)
        if len(n) == 2:                                                           # 두 번째 쓰기(복원)만 실패
            raise OSError("disk")
        real(path, data)
    monkeypatch.setattr(R, "write_file", flaky)
    assert env.apply() == R.EXIT_RESTORE
    a = env.report("apply")
    assert a["status"] == "restore_failed" and not a["restored_to_defect_state"] and not a["src_cleaned"]
    assert (env.out / "src").is_dir() and a["success"] is False


# ---------- JUnit 판정 ----------

def run_of(statuses, exit_code=None, load_ok=True):
    ok = all(s == "passed" for s in statuses.values())
    return {"exit_code": (0 if ok else 1) if exit_code is None else exit_code, "load_ok": load_ok,
            "outcomes": {n: {"status": s} for n, s in statuses.items()}}


@pytest.mark.parametrize("run, ok", [
    (run_of({A: "passed", B: "passed"}), True),
    (run_of({A: "passed"}), False),                                                 # 누락
    (run_of({A: "passed", B: "passed", G: "passed"}), False),                       # 예상 밖 테스트
    (run_of({A: "skipped", B: "passed"}, exit_code=0), False),                      # skip(=xfail)
    (run_of({A: "passed", B: "passed"}, exit_code=1), False),                       # 종료 코드 불일치
    (run_of({A: "passed", B: "passed"}, load_ok=False), False),                     # 복사본이 아닌 모듈·차단 꺼짐
    (run_of({A: "error", B: "passed"}), False),
])
def test_judge_targets(run, ok):
    assert R.judge_targets(run, {A: "passed", B: "passed"})["ok"] is ok


def test_judge_full_rules():
    base = R.full_baseline(run_of({A: "failed", B: "passed", G: "skipped"}), [A])
    assert base["usable"] and base["skipped"] == [G]
    assert R.judge_full(run_of({A: "passed", B: "passed", G: "skipped"}, exit_code=0), base)["ok"]  # 기존 skip 만
    assert not R.judge_full(run_of({A: "passed", B: "skipped", G: "skipped"}, exit_code=0), base)["ok"]  # 새 skip
    assert not R.judge_full(run_of({A: "passed", B: "passed"}), base)["ok"]                    # 테스트 집합 다름
    assert not R.judge_full(run_of({A: "passed", B: "failed", G: "skipped"}), base)["ok"]
    assert not R.full_baseline(run_of({A: "failed", B: "failed", G: "passed"}), [A], [B])["usable"]   # 대조 실패
    assert R.full_baseline(run_of({A: "failed", B: "passed", G: "failed"}), [A], [B])["additional_failure_count"] == 1
    assert not R.judge_full(run_of({A: "passed", B: "passed", G: "skipped"}, exit_code=0),
                            R.full_baseline(run_of({A: "failed", B: "passed", G: "failed"}), [A], [B]))["ok"]  # 추가 실패→skip


# ---------- 경로·격리·CLI ----------

@pytest.mark.parametrize("out_dir", ["test-results/phase6/x", "test-results/phase7", "test-results/phase7/../x",
                                     "C:/x", "/abs/x"])
def test_plan_out_dir_must_be_under_phase7(tmp_path, out_dir):
    env = Env(tmp_path)
    p = json.loads((env.base / "plan.json").read_text(encoding="utf-8"))
    p["out_dir"] = out_dir
    env.write("plan.json", p)
    with pytest.raises(R.RepairError):
        R.load_plan(env.base / "plan.json", env.base)


def test_existing_output_is_not_overwritten(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.prepare()
    with pytest.raises(R.RepairError, match="output_exists"):
        env.prepare()


def test_cleanup_refuses_link_inside_copy(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    env.prepare()
    try:
        os.symlink(tmp_path / "app", env.out / "src" / "lnk", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink not permitted here")
    with pytest.raises(R.RepairError, match="cleanup_link_found"):
        R.cleanup_src(env.plan, env.out)
    with pytest.raises(R.RepairError, match="copy_contains_link"):
        R.tree(env.out / "src")


def test_retest_nodeids_only_verified_and_allowed():
    r = result_doc("0" * 64)
    r["analyses"][0]["retest"]["nodeids"].append({"nodeid": "tests/test_ui.py::test_x", "status": "verified"})
    assert R.retest_nodeids(r) == [A, G]


def test_cli_error_has_code_only(tmp_path, capsys):
    rc = R.main(["apply", "--plan", str(tmp_path / "nope.json"), "--case", "D1"])
    assert rc == R.EXIT_INPUT and "plan_unreadable" in capsys.readouterr().err


def test_module_has_no_provider_or_network_imports():
    src = Path(R.__file__).read_text(encoding="utf-8")
    assert "providers" not in src and "urllib" not in src and "socket" not in src and "shell=True" not in src


# ---------- (M2.1) 읽기 전용 의존 파일 templates/index.html ----------

H = "templates/index.html"


def test_dependency_is_copied_with_matching_sha_and_in_approval(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_OK
    p = env.report()
    hsha = sha(HTML.encode("utf-8"))
    assert sha((env.out / "src" / H).read_bytes()) == hsha and p["original_app_sha256"][H] == hsha
    assert p["defect_state"]["tree_sha256"][H] == hsha and p["defect_state"]["other_files_unchanged"]
    mat = json.loads((env.out / "prepare/approval.json").read_text(encoding="utf-8"))["material"]
    assert mat["defect_tree_sha256"][H] == hsha                                       # 승인 SHA 원료에 포함
    assert H not in I.COPY_FILES and H not in I.MUTABLE_FILES and R.COPY_SET[-1] == H  # ai.inject 목록은 그대로
    assert env.apply() == R.EXIT_OK and env.report("apply")["src_cleaned"]


def test_missing_dependency_stops_without_output(tmp_path, monkeypatch):
    calls = make_runner(monkeypatch)
    env = Env(tmp_path)
    (env.app / H).unlink()
    with pytest.raises(R.RepairError, match="dependency_missing"):
        env.prepare()
    assert not env.out.exists() and calls == []
    assert R.main(["prepare", "--plan", str(tmp_path / "nope.json"), "--case", "D1"]) == R.EXIT_INPUT


def test_dependency_cannot_be_patch_target(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path, spec=spec_doc(file=H, line_start=1, line_end=1, old=[HTML.rstrip("\n")], new=["<p>x</p>"]))
    assert env.prepare() == R.EXIT_PATCH and env.report()["stop_reason"] == "edit_file_not_allowed"


def test_dependency_change_after_prepare_blocks_apply(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    for where, code in (("copy", "copy_changed_since_prepare"), ("app", "original_changed"),
                        ("copy_delete", "unexpected_file_set_in_copy")):
        env = Env(tmp_path / where)
        env.prepare()
        if where == "copy":
            (env.out / "src" / H).write_text("<p>바뀜</p>", encoding="utf-8")
        elif where == "app":
            (env.app / H).write_text("<p>바뀜</p>", encoding="utf-8")
        else:
            (env.out / "src" / H).unlink()
        with pytest.raises(R.RepairError, match=code):
            env.apply()
        assert not (env.out / "attempt.json").exists()


def test_dependency_change_during_prepare_tests_stops(tmp_path, monkeypatch):
    make_runner(monkeypatch, touch=("prepare-full", lambda p: p.write_text("<p>x</p>", encoding="utf-8")))
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_ISOLATION
    assert env.report()["stop_reason"] == "copy_changed_during_prepare"
    assert not (env.out / "prepare/approval.json").exists()


@pytest.mark.parametrize("change, reason", [
    (lambda p: p.write_text("<p>x</p>", encoding="utf-8"), "unexpected_file_change_during_tests"),
    (lambda p: p.unlink(), "unexpected_file_set_in_copy"),
])
def test_dependency_change_during_apply_tests_keeps_copy(tmp_path, monkeypatch, change, reason):
    make_runner(monkeypatch, touch=("apply-full", change))
    env = Env(tmp_path)
    env.prepare()
    assert env.apply() == R.EXIT_RESTORE
    a = env.report("apply")
    assert a["status"] == "restore_failed" and a["failure_reason"] == reason and a["success"] is False
    assert not a["restored_to_defect_state"] and not a["src_cleaned"] and (env.out / "src").is_dir()
    assert a["original_app_unchanged"] and (env.app / H).read_text(encoding="utf-8") == HTML


def test_read_dependency_rejects_escape_and_non_regular(tmp_path):
    app = fake_app(tmp_path / "app")
    for rel in ("../x", "templates/../main.py", "main.py", "tests/test_api.py"):
        with pytest.raises(R.RepairError, match="dependency_not_allowed"):
            R.read_dependency(app, rel)
    (app / H).unlink()
    (app / H).mkdir()
    with pytest.raises(R.RepairError, match="dependency_not_regular"):
        R.read_dependency(app, H)
    big = fake_app(tmp_path / "big")
    (big / H).write_bytes(b"x" * (I.MAX_FILE_BYTES + 1))
    with pytest.raises(R.RepairError, match="dependency_not_regular"):
        R.read_dependency(big, H)


def _junction(link: Path, target: Path) -> None:
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, OSError, AttributeError):
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("junction/symlink not permitted here")


def test_dependency_through_link_or_junction_is_rejected(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    outside = tmp_path / "outside"
    (outside).mkdir()
    (outside / "index.html").write_text(HTML, encoding="utf-8")
    env = Env(tmp_path)
    (env.app / H).unlink()
    (env.app / "templates").rmdir()
    _junction(env.app / "templates", outside)
    with pytest.raises(R.RepairError, match="dependency_is_link"):
        R.read_dependency(env.app, H)
    with pytest.raises(R.RepairError, match="dependency_is_link"):
        env.prepare()
    assert not env.out.exists()


# ---------- (M2.2) 전체 회귀 기준선의 추가 실패 ----------

def test_baseline_with_only_expected_failures_needs_no_baseline_ack(tmp_path, monkeypatch):
    make_runner(monkeypatch)
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_OK
    b = env.report()["full_regression_baseline"]
    assert b["usable"] and b["additional_baseline_failures"] == [] and b["review_required"] is False
    assert env.report()["required_baseline_ack"] == []
    with pytest.raises(R.RepairError, match="baseline_ack_mismatch"):
        env.apply(base_ack=[G])
    assert not (env.out / "attempt.json").exists()
    assert env.apply() == R.EXIT_OK


@pytest.mark.parametrize("bad", [
    {"run": {"exit_code": 0}, "problem": "exit_code_not_1"},                       # JUnit 결과와 종료 코드 불일치
    {"run": {"exit_code": 2}, "problem": "exit_code_not_1"},                       # 수집 오류·중단
    {"run": {"load_ok": False}, "problem": "load_not_ok"},
])
def test_baseline_rejects_run_problems(bad):
    run = run_of({A: "failed", B: "passed", G: "failed"})
    run.update(bad["run"])
    b = R.full_baseline(run, [A], [B])
    assert not b["usable"] and bad["problem"] in b["problems"]
    assert not R.full_baseline({"exit_code": 1, "load_ok": True, "outcomes": {}}, [A], [B])["usable"]


def test_additional_failure_recorded_in_approval_and_needs_exact_ack(tmp_path, monkeypatch):
    make_runner(monkeypatch, full_extra=lambda fixed: {} if fixed else {G: "failed"})
    env = Env(tmp_path)
    assert env.prepare() == R.EXIT_OK
    p = env.report()
    b = p["full_regression_baseline"]
    assert b["usable"] and b["review_required"] and b["additional_failure_count"] == 1
    assert [x["nodeid"] for x in b["additional_baseline_failures"]] == [G] and b["failed_or_error"] == sorted([A, G])
    mat = json.loads((env.out / "prepare/approval.json").read_text(encoding="utf-8"))["material"]
    assert mat["required_baseline_ack"] == [G] and p["required_baseline_ack"] == [G]
    assert mat["test_scope"]["full_regression_baseline"]["additional_baseline_failures"][0]["nodeid"] == G
    assert {"outcomes_sha256", "nodeids_sha256"} <= set(mat["test_scope"]["full_regression_baseline"])
    for bad, code in ((None, "baseline_ack_required"), ([A], "baseline_ack_mismatch"), ([G, A], "baseline_ack_mismatch")):
        with pytest.raises(R.RepairError, match=code):
            env.apply(base_ack=bad)
    with pytest.raises(R.RepairError, match="review_ack_mismatch"):              # needs_review 확인 칸으로는 안 된다
        env.apply(ack=[G])
    assert not (env.out / "attempt.json").exists()
    assert env.apply(base_ack=[G]) == R.EXIT_OK                                   # 수정 후 추가 실패도 해결
    a = env.report("apply")
    assert a["success"] and a["baseline_ack"] == [G] and a["full_regression_after"]["baseline_failures_passed"]


def test_review_ack_and_baseline_ack_are_separate(tmp_path, monkeypatch):
    make_runner(monkeypatch, full_extra=lambda fixed: {} if fixed else {G: "failed"})
    env = Env(tmp_path)
    env.write("results/D1-D.json", result_doc(env.defect_sha, needs_review=True))
    env.write_plan()
    env.prepare()
    with pytest.raises(R.RepairError, match="baseline_ack_required"):
        env.apply(ack=REVIEW)
    with pytest.raises(R.RepairError, match="review_ack_required"):
        env.apply(base_ack=[G])
    assert env.apply(ack=REVIEW, base_ack=[G]) == R.EXIT_OK
    assert env.report("apply")["review_ack"] == REVIEW and env.report("apply")["baseline_ack"] == [G]


def test_additional_failure_remaining_after_fix_fails_and_restores(tmp_path, monkeypatch):
    make_runner(monkeypatch, full_extra=lambda fixed: {G: "failed"})
    env = Env(tmp_path)
    env.prepare()
    assert env.apply(base_ack=[G]) == R.EXIT_VERIFY
    a = env.report("apply")
    assert a["tests_after"]["ok"] and not a["full_regression_after"]["ok"]           # 대상은 통과해도 전체에서 실패
    assert not a["full_regression_after"]["baseline_failures_passed"] and a["success"] is False
    assert a["restored_to_defect_state"] and a["src_cleaned"] and a["original_app_unchanged"]


def test_test_set_change_after_fix_fails(tmp_path, monkeypatch):
    new = "tests/test_api.py::test_new"
    make_runner(monkeypatch, full_extra=lambda fixed: {new: "passed"} if fixed else {G: "failed"})
    env = Env(tmp_path)
    env.prepare()
    assert env.apply(base_ack=[G]) == R.EXIT_VERIFY
    a = env.report("apply")
    assert not a["full_regression_after"]["same_test_set"] and a["success"] is False and a["restored_to_defect_state"]


def test_exception_type_only_from_junit_message():
    assert R._EXC_TYPE.match("AssertionError: assert 1 == 2").group(1) == "AssertionError"
    assert R._EXC_TYPE.match("assert ['Work'] == x") is None


def test_real_additional_failure_cycle_with_subprocess(tmp_path):
    env = Env(tmp_path)
    t = env.app / "tests/test_api.py"                                             # 결함이 건드리는 다른 테스트(합성)
    t.write_bytes(t.read_bytes() + b'\n\ndef test_delta():\n    assert main.dedup(["A", "a"]) == ["A"]\n')
    d = "tests/test_api.py::test_delta"
    assert env.prepare() == R.EXIT_OK
    b = env.report()["full_regression_baseline"]
    assert b["total"] == 4 and b["additional_failure_count"] == 1
    x = b["additional_baseline_failures"][0]
    assert x["nodeid"] == d and x["status"] == "failed" and x["exception_type"] == "AssertionError"
    junit = env.out / x["evidence"]["junit"]
    assert sha(junit.read_bytes()) == x["evidence"]["junit_sha256"]
    assert "message" not in x                                                     # 메시지 본문은 남기지 않는다
    with pytest.raises(R.RepairError, match="baseline_ack_required"):
        env.apply()
    assert env.apply(base_ack=[d]) == R.EXIT_OK
    a = env.report("apply")
    assert a["success"] and a["full_regression_after"]["total"] == 4 and a["src_cleaned"]
