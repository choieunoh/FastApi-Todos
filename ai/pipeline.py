"""Phase 5 — Jenkins 테스트 실패 분석 자동화의 판정·연결 단계 (ai.collect → ai.triage 재사용).

하위 명령
  analyze  pytest 종료 코드와 JUnit 상태를 판정하고, 분석할 수 있는 실패일 때만 Collector → Triage 를 실행한다.
           mock 은 결과를 쓰고, anthropic 은 Dry-run(검토 파일)만 쓴다 — 외부 전송 없음.
  send     (anthropic) 사람이 승인한 결정을 기록한다. approved + 전체 SHA 일치일 때만 1회 전송한다.
  verdict  agentic_summary.json 으로 최종 빌드 판정을 기록한다. AI 결과는 테스트 실패 판정을 바꾸지 않는다.

출력은 모두 --out-dir 안의 새 파일이다. 원본 증빙(--run-dir)은 읽기만 하고, 경로·원문은 요약에 넣지 않는다.
종료 코드: 0 정상, 1 verdict=FAILURE, 2 입력·사용법, 3 출력 경로, 4 전송하지 않음(미승인·SHA 불일치·중복),
          5 내부 오류, 6 요약은 썼지만 AI 단계 오류(Jenkins 에서 해당 단계만 UNSTABLE).
"""
from __future__ import annotations

import argparse
import contextlib
import hmac
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from ai import collect as C
from ai import triage as T

SCHEMA_VERSION = "1.0"
EXIT_OK, EXIT_FAILURE, EXIT_INPUT, EXIT_OUTPUT, EXIT_NOT_SENT, EXIT_INTERNAL, EXIT_AI_ERROR = 0, 1, 2, 3, 4, 5, 6
SUMMARY = "agentic_summary.json"
CONTEXT = "failure_context.json"
RESULT = "triage_result.json"
REVIEW_DIR = "review"
ATTEMPTED = "send.attempted"
JUNIT_REL = "junit/results.xml"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_BUILD_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
TRIAGE_STATUS = {T.EXIT_INPUT: "triage_input_error", T.EXIT_OUTPUT: "triage_output_error",
                 T.EXIT_BLOCKED: "blocked", T.EXIT_APPROVAL: "not_approved", T.EXIT_PROVIDER: "provider_error",
                 T.EXIT_RESPONSE: "rejected", T.EXIT_INTERNAL: "triage_internal_error"}
# AI 단계가 "끝났다"고 보는 상태. 그 밖은 AI 오류(빌드 판정은 테스트가 정한다)
AI_OK = {"skipped", "completed", "awaiting_approval"}


class PipelineError(Exception):
    def __init__(self, code: str, exit_code: int) -> None:
        super().__init__(code)
        self.code, self.exit_code = code, exit_code


# ---------- 경로 ----------

def _has_symlink(path: Path, stop: Path | None) -> bool:
    """path 와 그 조상(stop 까지)에 symlink·junction 이 있으면 True."""
    p = Path(os.path.abspath(path))
    stop_abs = Path(os.path.abspath(stop)) if stop else None
    while True:
        if p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()):
            return True
        if stop_abs is not None and p == stop_abs or p.parent == p:
            return False
        p = p.parent


def check_new_out_dir(out_dir: Path, base: Path, run_dir: Path | None) -> Path:
    """출력 폴더: base 안, symlink 없음, 아직 없음(재사용 금지), 증빙 폴더와 겹치지 않음."""
    if not base.is_dir() or base.is_symlink():
        raise PipelineError("base_invalid", EXIT_OUTPUT)
    b_abs, b_real, o = Path(os.path.abspath(base)), base.resolve(), Path(os.path.abspath(out_dir))
    if o == b_abs or not o.is_relative_to(b_abs) or not o.resolve().is_relative_to(b_real):
        raise PipelineError("out_dir_outside_base", EXIT_OUTPUT)
    if _has_symlink(o, b_abs):
        raise PipelineError("out_dir_symlink", EXIT_OUTPUT)
    if o.exists() or o.is_symlink():
        raise PipelineError("out_dir_exists", EXIT_OUTPUT)
    if run_dir is not None:
        r = run_dir.resolve()
        if o.resolve().is_relative_to(r) or r.is_relative_to(o.resolve()):
            raise PipelineError("out_dir_overlaps_run_dir", EXIT_OUTPUT)
    return o


def check_existing_out_dir(out_dir: Path) -> Path:
    o = Path(os.path.abspath(out_dir))
    if not o.is_dir() or _has_symlink(o, o.parent):
        raise PipelineError("out_dir_invalid", EXIT_OUTPUT)
    for name in (SUMMARY, CONTEXT, RESULT, ATTEMPTED, REVIEW_DIR):
        if (o / name).is_symlink():
            raise PipelineError("out_file_symlink", EXIT_OUTPUT)
    return o


def write_new_json(path: Path, doc: dict) -> None:
    with open(path, "xb") as f:                                    # 새 파일만
        f.write(T.dump(doc))


def replace_json(path: Path, doc: dict) -> None:
    """요약 갱신: 같은 폴더의 임시 파일 → os.replace (중간 상태를 남기지 않는다)."""
    if path.is_symlink() or not path.is_file():
        raise PipelineError("summary_missing", EXIT_OUTPUT)
    fd, tmp = tempfile.mkstemp(prefix=".summary-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(T.dump(doc))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path: Path, limit: int = 4 * 1024 * 1024) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise PipelineError(f"unreadable:{path.name}", EXIT_INPUT)
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PipelineError(f"invalid_json:{path.name}", EXIT_INPUT) from None
    if not isinstance(doc, dict):
        raise PipelineError(f"invalid_json:{path.name}", EXIT_INPUT)
    return doc


# ---------- 테스트 결과 판정 ----------

def inspect_junit(run_dir: Path) -> dict:
    """JUnit 상태만 본다(원문·메시지는 담지 않는다). status: missing | invalid | valid."""
    path = run_dir / JUNIT_REL
    info = {"status": "missing", "reason": None, "testcases": 0, "failed_testcases": 0}
    if path.is_symlink():
        info.update(status="invalid", reason="junit_symlink")
        return info
    if not path.is_file():
        info["reason"] = "junit_missing"
        return info
    if path.stat().st_size > C.Limits().max_xml_bytes:
        info.update(status="invalid", reason="junit_too_large")
        return info
    try:
        root = C.parse_junit(path.read_bytes())
    except C.CollectorError as exc:
        info.update(status="invalid", reason=exc.code)
        return info
    if root.tag not in ("testsuites", "testsuite"):
        info.update(status="invalid", reason="junit_unexpected_root")
        return info
    cases = list(root.iter("testcase"))
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    info.update(status="valid", testcases=len(cases), failed_testcases=failed)
    return info


def classify(exit_code: int, junit: dict) -> dict:
    """pytest 종료 코드 + JUnit → passed | failed(분석 가능) | execution_error(분석 안 함)."""
    reasons: list[str] = []
    if exit_code == 0:
        if junit["status"] != "valid":
            reasons.append(f"exit0_but_{junit['reason']}")
        elif junit["testcases"] == 0:
            reasons.append("exit0_but_no_testcases")
        elif junit["failed_testcases"]:
            reasons.append("exit0_but_failed_testcases")
        status = "execution_error" if reasons else "passed"
    elif exit_code == 1:
        if junit["status"] != "valid":
            reasons.append(f"exit1_{junit['reason']}")
        elif junit["failed_testcases"] == 0:
            reasons.append("exit1_without_failed_testcases")
        status = "execution_error" if reasons else "failed"
    else:                                                          # 2 중단, 3 내부 오류, 4 사용법, 5 테스트 없음, 그 밖
        reasons.append(f"pytest_exit_{exit_code}")
        status = "execution_error"
    return {"status": status, "analyzable": status == "failed", "reasons": reasons}


# ---------- 하위 도구 호출 (in-process, 콘솔에는 각 도구의 한 줄 요약만) ----------

def _call(main, argv: list[str]) -> int:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            rc = main(argv)
        except SystemExit as exc:                                  # argparse 오류
            rc = exc.code if isinstance(exc.code, int) else EXIT_INTERNAL
    for line in err.getvalue().splitlines()[:5]:                   # 오류 코드 줄만 (각 도구가 원문을 넣지 않는다)
        print(line[:300], file=sys.stderr)
    return rc


def _read_triage_result(out: Path, ai: dict) -> None:
    res_path = out / RESULT
    if not res_path.is_file():
        return
    res = read_json(res_path)
    ai["analysis_status"] = res.get("analysis_status")
    ai["is_mock"] = bool(res.get("is_mock"))
    ai["real_analysis"] = res.get("is_mock") is False and res.get("external_send") is True \
        and res.get("analysis_status") in ("completed", "completed_with_warnings")
    ai["needs_review"] = res.get("needs_review")
    ai["review_reasons"] = list(res.get("review_reasons") or [])[:50]
    ai["external_send"] = bool(res.get("external_send"))
    ai["analyses"] = len(res.get("analyses") or [])
    ai["result_file"] = RESULT


def run_triage_mock(out: Path, ai: dict, scenario: str) -> None:
    rc = _call(T.main, ["--input", str(out / CONTEXT), "--output", str(out / RESULT),
                        "--provider", "mock", "--mock-scenario", scenario])
    ai["triage_exit_code"] = rc
    _read_triage_result(out, ai)
    if rc != T.EXIT_OK:
        ai["status"] = TRIAGE_STATUS.get(rc, "triage_error")
    elif ai.get("analysis_status") == "skipped_no_failures":
        ai["status"] = "no_failures_in_context"
    else:
        ai["status"] = "completed"


def run_triage_dry(out: Path, ai: dict, model: str) -> None:
    review = out / REVIEW_DIR
    review.mkdir()
    rc = _call(T.main, ["--input", str(out / CONTEXT), "--provider", "anthropic", "--model", model,
                        "--review-dir", str(review)])
    ai["triage_exit_code"] = rc
    meta_path = review / "review.json"
    if meta_path.is_file():
        meta = read_json(meta_path)
        ai["request_sha256"] = meta.get("request_sha256")
        ai["request_bytes"] = meta.get("request_bytes")
        ai["model"] = meta.get("model")
        ai["safety_passed"] = bool((meta.get("safety") or {}).get("passed"))
        ai["review_files"] = [f"{REVIEW_DIR}/request_body.json", f"{REVIEW_DIR}/review.json"]
    if rc != T.EXIT_OK:
        ai["status"] = TRIAGE_STATUS.get(rc, "triage_error")
    elif not meta_path.is_file():                                  # 실패 없음 → 검토 파일 없이 끝남
        ai["status"] = "no_failures_in_context"
    elif ai.get("safety_passed") and _SHA256.match(str(ai.get("request_sha256") or "")):
        ai["status"] = "awaiting_approval"
    else:
        ai["status"] = "blocked"


# ---------- 하위 명령 ----------

def cmd_analyze(args) -> int:
    run_dir = Path(args.run_dir)
    if not run_dir.is_dir() or run_dir.is_symlink():
        raise PipelineError("run_dir_invalid", EXIT_INPUT)
    if args.build_id and not _BUILD_ID.match(args.build_id):
        raise PipelineError("build_id_invalid", EXIT_INPUT)
    if args.ai_mode == "anthropic" and not args.model:
        raise PipelineError("model_required", EXIT_INPUT)
    out = check_new_out_dir(Path(args.out_dir), Path(args.base), run_dir)
    out.mkdir(parents=True)

    junit = inspect_junit(run_dir)
    test = {"exit_code": args.test_exit_code, "scope": args.test_scope, "junit": junit, **classify(args.test_exit_code, junit)}
    ai = {"mode": args.ai_mode, "status": "skipped", "skip_reason": None, "collect_exit_code": None,
          "triage_exit_code": None, "analysis_status": None, "is_mock": args.ai_mode == "mock",
          "real_analysis": False, "needs_review": None, "review_reasons": [], "external_send": False,
          "send_attempted": False, "approval": None}
    if args.ai_mode == "mock":
        ai["mock_scenario"] = args.mock_scenario
    if test["status"] == "passed":
        ai["skip_reason"] = "tests_passed"
    elif not test["analyzable"]:
        ai["skip_reason"] = "test_result_not_analyzable"
    elif args.ai_mode == "off":
        ai["skip_reason"] = "ai_mode_off"
    else:
        rc = _call(C.main, ["--run-dir", str(run_dir), "--output", str(out / CONTEXT), "--junit", JUNIT_REL])
        ai["collect_exit_code"] = rc
        if rc != C.EXIT_OK:
            ai["status"] = "collect_failed"                        # Triage 를 부르지 않는다
        elif args.ai_mode == "mock":
            run_triage_mock(out, ai, args.mock_scenario)
        else:
            run_triage_dry(out, ai, args.model)
    summary = {"schema_version": SCHEMA_VERSION, "generator": "ai.pipeline", "build_id": args.build_id,
               "test": test, "ai": ai, "final": None,
               "notice": "Mock 결과(is_mock=true)는 실제 AI 분석이 아니다. AI 결과는 테스트 실패 판정을 바꾸지 않는다."}
    write_new_json(out / SUMMARY, summary)
    print(f"ai.pipeline: analyze test={test['status']} exit={args.test_exit_code} junit={junit['status']} "
          f"failed_testcases={junit['failed_testcases']} ai_mode={args.ai_mode} ai_status={ai['status']}"
          + (f" request_sha256={ai['request_sha256']}" if ai.get("request_sha256") else ""))
    return EXIT_OK if ai["status"] in AI_OK else EXIT_AI_ERROR


def _mark_attempted(out: Path) -> bool:
    """send.attempted 를 원자적으로 만든다(O_EXCL). 이미 있으면 False — 같은 출력 폴더의 두 번째 전송을 막는다."""
    try:
        fd = os.open(out / ATTEMPTED, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("ai.pipeline send attempted\n")
    return True


def cmd_send(args) -> int:
    out = check_existing_out_dir(Path(args.out_dir))
    summary = read_json(out / SUMMARY)
    ai = summary.get("ai") or {}
    if ai.get("mode") != "anthropic":
        raise PipelineError("send_requires_anthropic_mode", EXIT_INPUT)
    if (out / ATTEMPTED).exists() or ai.get("send_attempted"):
        ai["duplicate_send_blocked"] = True
        replace_json(out / SUMMARY, summary)
        print("ai.pipeline: send blocked — already attempted for this output (no retry)")
        return EXIT_NOT_SENT
    if ai.get("status") != "awaiting_approval":
        raise PipelineError("not_awaiting_approval", EXIT_INPUT)
    expected = str(ai.get("request_sha256") or "")
    given = (args.approve_sha256 or "").strip().lower()
    approval = {"decision": args.decision, "approver_recorded": bool(args.approver)}
    if args.decision != "approved":
        ai.update(status="not_approved", approval=approval)
        replace_json(out / SUMMARY, summary)
        print(f"ai.pipeline: send skipped decision={args.decision} external_send=no")
        return EXIT_NOT_SENT
    if not _SHA256.match(given) or not hmac.compare_digest(given, expected):
        approval["decision"] = "sha256_mismatch"
        ai.update(status="not_approved", approval=approval)
        replace_json(out / SUMMARY, summary)
        print("ai.pipeline: send skipped — approval sha256 mismatch, external_send=no")
        return EXIT_NOT_SENT
    if not _mark_attempted(out):
        ai["duplicate_send_blocked"] = True
        replace_json(out / SUMMARY, summary)
        print("ai.pipeline: send blocked — already attempted for this output (no retry)")
        return EXIT_NOT_SENT
    ai.update(send_attempted=True, approval=approval)
    replace_json(out / SUMMARY, summary)                           # 전송 전에 시도 기록부터 남긴다
    rc = _call(T.main, ["--input", str(out / CONTEXT), "--output", str(out / RESULT), "--provider", "anthropic",
                        "--model", str(ai.get("model") or ""), "--send", "--approve-sha256", given,
                        "--timeout", str(args.timeout)])
    ai["triage_exit_code"] = rc
    _read_triage_result(out, ai)
    ai["status"] = "completed" if rc == T.EXIT_OK else TRIAGE_STATUS.get(rc, "triage_error")
    replace_json(out / SUMMARY, summary)
    print(f"ai.pipeline: send ai_status={ai['status']} analysis_status={ai.get('analysis_status')} "
          f"needs_review={ai.get('needs_review')} external_send={'yes' if ai.get('external_send') else 'no'}")
    return EXIT_OK if rc == T.EXIT_OK else EXIT_AI_ERROR


def decide(summary: dict, step_errors: list[str]) -> dict:
    test, ai = summary.get("test") or {}, summary.get("ai") or {}
    reasons = list(test.get("reasons") or [])
    if test.get("status") == "failed":
        reasons.append("tests_failed")
    reasons += [f"step_error:{s}" for s in step_errors]
    build = "SUCCESS" if test.get("status") == "passed" and not step_errors else "FAILURE"
    status = ai.get("status")
    ai_result = "skipped" if status == "skipped" else \
        "awaiting_or_not_sent" if status in ("awaiting_approval", "not_approved") else \
        "ok" if status == "completed" else "error"
    return {"build_result": build, "ai_result": ai_result, "needs_review": ai.get("needs_review") is True,
            "is_mock": ai.get("is_mock") is True, "real_analysis": ai.get("real_analysis") is True,
            "reasons": reasons}


def cmd_verdict(args) -> int:
    out = check_existing_out_dir(Path(args.out_dir))
    summary = read_json(out / SUMMARY)
    steps = sorted({s for s in (args.step_error or []) if re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", s)})
    final = decide(summary, steps)
    summary["final"] = final
    replace_json(out / SUMMARY, summary)
    print(f"ai.pipeline: verdict build={final['build_result']} ai={final['ai_result']} "
          f"needs_review={'yes' if final['needs_review'] else 'no'} is_mock={'yes' if final['is_mock'] else 'no'} "
          f"reasons={','.join(final['reasons']) or '-'}")
    return EXIT_OK if final["build_result"] == "SUCCESS" else EXIT_FAILURE


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ai.pipeline", description="Phase 5 테스트 실패 분석 자동화")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze")
    a.add_argument("--run-dir", required=True, help="Phase 1 형식 증빙 폴더 (읽기만)")
    a.add_argument("--out-dir", required=True, help="새 출력 폴더 (없어야 한다)")
    a.add_argument("--base", required=True, help="출력 폴더가 들어가야 하는 상위 폴더")
    a.add_argument("--test-exit-code", type=int, required=True)
    a.add_argument("--test-scope", default="db-free", choices=("db-free", "probe"))
    a.add_argument("--ai-mode", default="mock", choices=("mock", "off", "anthropic"))
    a.add_argument("--mock-scenario", default="ok", choices=T.MOCK_SCENARIOS)
    a.add_argument("--model", help="(anthropic) 모델 이름")
    a.add_argument("--build-id")
    s = sub.add_parser("send")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--decision", required=True, choices=("approved", "rejected", "timeout", "aborted"))
    s.add_argument("--approve-sha256")
    s.add_argument("--approver", help="승인자 기록 여부만 남긴다(이름은 저장하지 않는다)")
    s.add_argument("--timeout", type=float, default=300.0)
    v = sub.add_parser("verdict")
    v.add_argument("--out-dir", required=True)
    v.add_argument("--step-error", action="append", help="필수 단계 오류 이름 (예: test_runner)")
    args = ap.parse_args(argv)
    try:
        return {"analyze": cmd_analyze, "send": cmd_send, "verdict": cmd_verdict}[args.cmd](args)
    except PipelineError as exc:
        print(f"ai.pipeline: error {exc.code}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:                                       # noqa: BLE001 — 원문 없이 종류만
        print(f"ai.pipeline: internal error ({type(exc).__name__})", file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
