"""(agentic-devops Phase 7 M2) 승인 기반 단일 수정·재테스트 루프 — M4 실제 AI 수정 제안을 패치로 옮겨 격리 복사본에서만 검증한다.

    python -m ai.repair prepare --plan <plan.json> --case D1                                   # 적용 없음
    python -m ai.repair apply   --plan <plan.json> --case D1 --approve-sha256 <SHA> [--ack-review <사유,...>]
                                [--ack-baseline-failures <nodeid,...>]
    python -m ai.repair summary --plan <plan.json>                                             # 집계·사후 대조

prepare: 허용 목록 격리 복사(ai.inject + 읽기 전용 의존 파일 templates/index.html) → 결함 상태 재현(SHA 확인) → 결함 상태 테스트(예상 실패 확인, 전체 회귀
         가능 여부) → 패치 명세 검증 → diff·승인 자료 기록. 패치는 적용하지 않는다.
apply:   승인 조건 전부 재검증 → 시도 기록 배타 생성(사례당 1회) → 패치 적용 → 확정 범위 테스트 → 판정
         → 결함 상태로 복원·무결성 확인 → 성공한 경우에만 src/ 정리. 복원·무결성 실패면 복사본을 보존한다.
summary: 보고서만 읽어 집계하고, 결함 정의(정답)와의 대조는 여기서만 사후에 한다.

패치 근거: 패치 명세(사람·Claude Code 작성)는 M4 결과 파일의 fix_proposals 를 참조해야 하고, 수정 줄은 그 제안의
검증된 대상 범위 안이어야 한다. 패치를 만들고 검증하는 함수는 결함 정의를 받지 않는다(역방향 mutation 금지).
결함 정의는 결함 재현과 대상 테스트 목록에만 쓴다.

한계: 테스트 약화 검사(AST)는 assert·skip/xfail·테스트 함수·데코레이터 변경만 막는다. 준비 데이터 변경 같은 의미상
약화는 잡지 못하므로 사용자 diff 검토가 필요하다. 테스트 통과는 확정된 범위의 결과일 뿐 수정의 일반적 정확성을
보장하지 않는다. 외부 호출·AI API·임의 명령 없음 — 하위 프로세스는 고정 인자 pytest 뿐이다.
종료 코드(기존 0~5·10~19·20~29 와 겹치지 않게): 0 완료·수정 성공, 30 입력, 31 격리·경로, 32 결함 재현·검증 범위,
33 승인, 34 패치 명세, 35 수정 후 검증 실패(복원 완료), 36 복원·무결성 실패(복사본 보존), 39 내부 오류.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ai import inject as I
from ai import triage as T

SCHEMA_VERSION = "1.0"
GENERATOR = "ai.repair"
APPROVAL_KIND = "ai.repair-approval-v1"
EXIT_OK, EXIT_INPUT, EXIT_ISOLATION, EXIT_DEFECT, EXIT_APPROVAL, EXIT_PATCH, EXIT_VERIFY, EXIT_RESTORE, \
    EXIT_INTERNAL = 0, 30, 31, 32, 33, 34, 35, 36, 39
OUT_PREFIX = "test-results/phase7/"
FULL_FILE = "tests/test_api.py"
APP_SIDE_FILES = ("main.py",)                     # application 제안이 고칠 수 있는 파일 (I.MUTABLE_FILES 안)
TEST_SIDE_FILES = ("tests/test_api.py",)
MAX_CHANGED_LINES = 10
# (M2.1) 전체 회귀에만 필요한 읽기 전용 의존 파일. 패치 대상(I.MUTABLE_FILES)이 아니고 I.COPY_FILES 도 바꾸지 않는다.
# '읽기 전용'은 운영체제 쓰기 방지가 아니라 패치 대상 제외 + 원본·복사본 SHA 일치 + 복사본 전체 무결성 검사다.
DEPENDENCY_FILES = ("templates/index.html",)
COPY_SET = (*I.COPY_FILES, *DEPENDENCY_FILES)
MAX_JSON_BYTES = 1024 * 1024
PLAN_KEYS = {"experiment", "description", "out_dir", "cases"}
CASE_KEYS = {"defect", "result", "result_sha256", "patch", "full_regression"}
SPEC_KEYS = {"case", "author", "basis", "proposals", "edit"}
EDIT_KEYS = {"file", "line_start", "line_end", "old", "new"}
VALID_RESULT = ("completed", "completed_with_warnings")
_CASE = re.compile(r"^D[1-9]\d{0,2}$")
_SKIP_NAMES = {"skip", "skipif", "xfail", "importorskip"}
_EXC_TYPE = re.compile(r"^([A-Za-z_][\w.]{0,99}):")                # JUnit 메시지에서 예외 이름만(본문은 남기지 않는다)


class RepairError(Exception):
    def __init__(self, code: str, exit_code: int, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.exit_code, self.detail = code, exit_code, detail


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _need(cond: bool, code: str, exit_code: int = EXIT_INPUT, detail: str = "") -> None:
    if not cond:
        raise RepairError(code, exit_code, detail)


def _read_json(path: Path, code: str) -> tuple[dict, bytes]:
    try:
        st = os.lstat(path)
        _need(not I._is_link(path) and st.st_size <= MAX_JSON_BYTES, code)
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise RepairError(code, EXIT_INPUT) from None
    _need(isinstance(doc, dict), code)
    return doc, raw


def _rel_ok(p) -> bool:
    return isinstance(p, str) and bool(p) and not p.startswith("/") and "\\" not in p and ":" not in p \
        and ".." not in p.split("/")


# ---------- 계획·패치 명세·M4 결과 ----------

def load_plan(path: Path, base: Path | None = None) -> dict:
    """계획 파일: 상대 경로만, 출력은 test-results/phase7/ 아래, 사례별 결과 SHA·전체 회귀 여부를 고정한다."""
    plan, raw = _read_json(Path(path), "plan_unreadable")
    _need(set(plan) == PLAN_KEYS and isinstance(plan["cases"], dict) and plan["cases"], "plan_keys")
    _need(_rel_ok(plan["out_dir"]) and (plan["out_dir"].rstrip("/") + "/").startswith(OUT_PREFIX)
          and plan["out_dir"].rstrip("/") + "/" != OUT_PREFIX, "plan_out_dir", EXIT_ISOLATION)
    for cid, c in plan["cases"].items():
        _need(bool(_CASE.match(cid)) and isinstance(c, dict) and set(c) == CASE_KEYS, "plan_case", detail=cid)
        _need(all(_rel_ok(c[k]) for k in ("defect", "result", "patch")), "plan_path", detail=cid)
        _need(isinstance(c["result_sha256"], str) and bool(T._SHA256.match(c["result_sha256"])), "plan_sha", detail=cid)
        _need(isinstance(c["full_regression"], bool), "plan_full_regression", detail=cid)
    plan["_sha256"], plan["_base"] = _sha(raw), Path(base) if base else T.REPO_ROOT
    return plan


def resolve(plan: dict, rel: str) -> Path:
    return plan["_base"] / rel


def case_out(plan: dict, case: str) -> Path:
    _need(case in plan["cases"], "unknown_case", detail=case)
    root = (plan["_base"] / OUT_PREFIX).resolve()
    out = plan["_base"] / plan["out_dir"] / case
    _need(out.resolve().is_relative_to(root), "output_outside_phase7", EXIT_ISOLATION)
    return out


def plan_case_material(plan: dict, case: str) -> dict:
    return {"plan_sha256": plan["_sha256"], "out_dir": plan["out_dir"], "case": case, **plan["cases"][case]}


def load_result(plan: dict, case: str) -> tuple[dict, str]:
    """M4 D 조건 결과. 계획에 고정한 SHA 와 같아야 한다(응답이 바뀌면 중단)."""
    c = plan["cases"][case]
    res, raw = _read_json(resolve(plan, c["result"]), "result_unreadable")
    sha = _sha(raw)
    _need(hmac.compare_digest(sha, c["result_sha256"]), "result_sha256_mismatch", EXIT_APPROVAL)
    _need(res.get("label") == f"{case}-D" and res.get("condition") == "D", "result_not_d_condition")
    _need(res.get("analysis_status") in VALID_RESULT and isinstance(res.get("analyses"), list), "result_not_valid")
    return res, sha


def load_spec(plan: dict, case: str) -> tuple[dict, str]:
    spec, raw = _read_json(resolve(plan, plan["cases"][case]["patch"]), "patch_spec_unreadable")
    _need(set(spec) == SPEC_KEYS and spec["case"] == case, "patch_spec_keys", EXIT_PATCH)
    _need(isinstance(spec["author"], str) and spec["author"].strip() and isinstance(spec["basis"], str)
          and spec["basis"].strip(), "patch_spec_author_basis", EXIT_PATCH)
    p = spec["proposals"]
    _need(isinstance(p, list) and p and all(isinstance(x, dict) and set(x) == {"failure_id", "index"}
                                           and isinstance(x["failure_id"], str) and isinstance(x["index"], int)
                                           and not isinstance(x["index"], bool) for x in p), "patch_spec_proposals",
          EXIT_PATCH)
    _need(len({(x["failure_id"], x["index"]) for x in p}) == len(p), "patch_spec_duplicate_proposal", EXIT_PATCH)
    e = spec["edit"]
    _need(isinstance(e, dict) and set(e) == EDIT_KEYS and isinstance(e["file"], str)
          and all(isinstance(e[k], int) and not isinstance(e[k], bool) for k in ("line_start", "line_end"))
          and 1 <= e["line_start"] <= e["line_end"]
          and all(isinstance(e[k], list) and all(isinstance(s, str) and "\n" not in s and "\r" not in s for s in e[k])
                  for k in ("old", "new")), "patch_spec_edit", EXIT_PATCH)
    return spec, _sha(raw)


def retest_nodeids(result: dict) -> list[str]:
    """AI 재테스트 제안 중 로컬 검증을 통과한 nodeid 만(실행 허용 형식인 것)."""
    out = []
    for a in result["analyses"]:
        for n in (a.get("retest") or {}).get("nodeids", []):
            nid = n.get("nodeid") if isinstance(n, dict) else None
            if n.get("status") == "verified" and isinstance(nid, str) and I._NODEID.match(nid) \
                    and nid.split("::", 1)[0] in I.TEST_FILES and nid not in out:
                out.append(nid)
    return out


def required_ack(result: dict) -> list[str]:
    v = result.get("validator") or {}
    return sorted(v.get("review_reasons") or []) if v.get("needs_review") else []


# ---------- 패치 (결함 정의를 받지 않는다) ----------

def _split(data: bytes) -> tuple[list[str], str]:
    text = data.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    _need(nl == "\r\n" or "\r" not in text, "mixed_line_endings", EXIT_PATCH)
    return text.split(nl), nl


def weakening_findings(before: str, after: str) -> list[str]:
    """테스트 파일 약화 검사(AST). 의미상 약화는 잡지 못한다 — 사용자 diff 검토가 필요하다."""
    try:
        tb, ta = ast.parse(before), ast.parse(after)
    except SyntaxError:
        return ["syntax_error"]

    def tests(tree):
        return {n.name: [ast.dump(d) for d in n.decorator_list] for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")}

    def asserts(tree):
        return Counter(ast.dump(n) for n in ast.walk(tree) if isinstance(n, ast.Assert))

    def skips(tree):
        return sum(1 for n in ast.walk(tree) if (isinstance(n, ast.Attribute) and n.attr in _SKIP_NAMES)
                   or (isinstance(n, ast.Name) and n.id in _SKIP_NAMES))
    out = []
    fb, fa = tests(tb), tests(ta)
    if set(fb) != set(fa):
        out.append("test_function_set_changed")
    if any(fb[k] != fa[k] for k in set(fb) & set(fa)):
        out.append("test_decorator_changed")
    if asserts(tb) != asserts(ta):
        out.append("assert_changed")
    if skips(ta) > skips(tb):
        out.append("skip_or_xfail_added")
    return out


def build_patch(spec: dict, result: dict, src: Path) -> dict:
    """패치 명세 + M4 결과 + 결함 상태 복사본 → 검증된 패치. 결함 정의·정답은 쓰지 않는다."""
    e = spec["edit"]
    f = e["file"]
    _need(f in I.MUTABLE_FILES, "edit_file_not_allowed", EXIT_PATCH, f)
    by_id = {a.get("failure_id"): a for a in result["analyses"]}
    props = []
    for ref in spec["proposals"]:
        a = by_id.get(ref["failure_id"])
        fps = (a or {}).get("fix_proposals") or []
        _need(0 <= ref["index"] < len(fps), "proposal_not_found", EXIT_PATCH, ref["failure_id"])
        props.append((ref, fps[ref["index"]]))
    path = src / f
    I.check_no_links(src, path)
    before = path.read_bytes()
    before_sha = _sha(before)
    sides = set()
    for ref, p in props:
        t = p.get("target") or {}
        _need(p.get("target_verified") is True and p.get("side_matches_file") is True, "proposal_not_verified",
              EXIT_PATCH, ref["failure_id"])
        _need(t.get("path") == f, "edit_file_differs_from_proposal", EXIT_PATCH, ref["failure_id"])
        _need(isinstance(t.get("line_start"), int) and isinstance(t.get("line_end"), int)
              and t["line_start"] <= e["line_start"] and e["line_end"] <= t["line_end"], "edit_outside_proposal_range",
              EXIT_PATCH, ref["failure_id"])
        _need(t.get("file_sha256") == before_sha, "proposal_file_sha_differs_from_copy", EXIT_PATCH, ref["failure_id"])
        sides.add(p.get("side"))
    _need(len(sides) == 1, "proposal_sides_disagree", EXIT_PATCH)
    side = sides.pop()
    _need((side == "application" and f in APP_SIDE_FILES) or (side == "test" and f in TEST_SIDE_FILES),
          "side_file_mismatch", EXIT_PATCH, f"{side}:{f}")
    lines, nl = _split(before)
    s, n = e["line_start"], e["line_end"]
    _need(n <= len(lines) - (1 if lines and lines[-1] == "" else 0), "edit_beyond_file", EXIT_PATCH)
    _need(lines[s - 1:n] == e["old"], "edit_old_mismatch", EXIT_PATCH)
    _need(e["new"] != e["old"], "edit_noop", EXIT_PATCH)
    _need(max(len(e["old"]), len(e["new"])) <= MAX_CHANGED_LINES, "edit_too_large", EXIT_PATCH)
    new_lines = lines[:s - 1] + e["new"] + lines[n:]
    after_text = nl.join(new_lines)
    after = after_text.encode("utf-8")
    try:
        ast.parse(after_text)
    except SyntaxError:
        raise RepairError("patched_file_syntax_error", EXIT_PATCH) from None
    if f in TEST_SIDE_FILES:
        weak = weakening_findings(before.decode("utf-8"), after_text)
        _need(not weak, "test_weakening", EXIT_PATCH, ",".join(weak))
    diff = "".join(difflib.unified_diff([x + "\n" for x in lines[s - 1:n]], [x + "\n" for x in e["new"]],
                                        fromfile=f"a/{f}", tofile=f"b/{f}", lineterm="\n", n=0))
    diff = f"# {f} lines {s}-{n} (defect-state copy)\n" + diff
    return {"file": f, "side": side, "line_start": s, "line_end": n, "old": e["old"], "new": e["new"],
            "proposals": [r for r, _ in props], "before_sha256": before_sha, "after_sha256": _sha(after),
            "after_bytes": after, "diff": diff, "changed_lines": max(len(e["old"]), len(e["new"]))}


def approval_material(plan: dict, case: str, spec_sha: str, result_sha: str, patch: dict, tree: dict,
                      scope: dict, ack: list[str], baseline_ack: list[str]) -> dict:
    """승인 SHA 의 원료: 실제 수정 내용·AI 응답 SHA·제안 참조·대상 SHA·계획·확정 테스트 범위·review 사유."""
    return {"kind": APPROVAL_KIND, "case": case, "plan": plan_case_material(plan, case), "patch_spec_sha256": spec_sha,
            "result_sha256": result_sha, "proposals": patch["proposals"],
            "edit": {k: patch[k] for k in ("file", "side", "line_start", "line_end", "old", "new")},
            "target_sha256_before": patch["before_sha256"], "target_sha256_after": patch["after_sha256"],
            "defect_tree_sha256": tree, "test_scope": scope, "required_review_ack": ack,
            "required_baseline_ack": baseline_ack}


def required_baseline_ack(scope: dict) -> list[str]:
    """(M2.2) 결함 상태 전체 회귀의 추가 실패 nodeid — apply 전에 사용자가 정확히 확인해야 한다."""
    b = scope.get("full_regression_baseline") or {}
    return sorted(x["nodeid"] for x in b.get("additional_baseline_failures") or [])


# ---------- 테스트 실행·판정 ----------

def run_tests(src: Path, run_dir: Path, args: list[str]) -> dict:
    """고정 인자 pytest(소켓 차단 플러그인 포함)를 복사본에서 실행한다. args 는 허용 nodeid 또는 전체 파일 하나."""
    _need(bool(args) and (args == [FULL_FILE] or all(I._NODEID.match(a) and a.split("::", 1)[0] in I.TEST_FILES
                                                       for a in args)), "test_args_not_allowed", EXIT_INTERNAL)
    if run_dir.exists():
        raise RepairError("output_exists", EXIT_ISOLATION, run_dir.name)
    (run_dir / "junit").mkdir(parents=True)
    (run_dir / "data").mkdir()
    load, junit = run_dir / "load.json", run_dir / "junit" / "results.xml"
    env = I.child_env({I.GUARD_ENV: "1", I.LOAD_REPORT_ENV: str(load), I.SRC_ROOT_ENV: str(src.resolve()),
                       "TODO_FILE": str(run_dir / "data" / "todo.json"),
                       "TEMPLATE_FILE": str(run_dir / "data" / "task_templates.json"),
                       "TEST_SERVER_LOG_DIR": str(run_dir / "logs")})
    cmd = [sys.executable, "-m", "pytest", *I.PYTEST_FIXED_ARGS, f"--junitxml={junit}", *args]
    try:
        r = subprocess.run(cmd, cwd=src, env=env, capture_output=True, timeout=I.SUBPROCESS_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise RepairError("test_timeout", EXIT_VERIFY) from None
    except (OSError, subprocess.SubprocessError):
        raise RepairError("test_not_run", EXIT_VERIFY) from None
    (run_dir / "pytest.log").write_bytes(r.stdout + b"\n--- stderr ---\n" + r.stderr)
    if not junit.is_file() or not load.is_file():
        raise RepairError("test_no_report", EXIT_VERIFY, f"exit={r.returncode}")
    loaded = json.loads(load.read_text(encoding="utf-8"))
    outcomes = {}
    for k, v in I.junit_outcomes(junit).items():
        m = _EXC_TYPE.match(v.get("message") or "") if v["status"] in ("failed", "error") else None
        outcomes[k] = {"status": v["status"], "exception_type": m.group(1) if m else None}
    return {"exit_code": r.returncode, "outcomes": outcomes, "load_ok": I.check_loaded(loaded, src),
            "junit": f"runs/{run_dir.name}/junit/results.xml", "junit_sha256": _sha(junit.read_bytes())}


def judge_targets(run: dict, expect: dict[str, str | None]) -> dict:
    """대상별 정확한 상태. expect 값 None 은 기록만. 누락·예상 밖 테스트·skip·종료 코드 불일치는 실패."""
    out = run["outcomes"]
    rows = {n: {"status": out[n]["status"] if n in out else "missing", "required": req} for n, req in expect.items()}
    extra = sorted(set(out) - set(expect))
    all_passed = all(v["status"] == "passed" for v in out.values()) and bool(out)
    ok = run["load_ok"] and not extra and all(r["status"] != "missing" for r in rows.values()) \
        and all(r["required"] is None or r["status"] == r["required"] for r in rows.values()) \
        and run["exit_code"] == (0 if all_passed else 1)
    return {"exit_code": run["exit_code"], "load_ok": run["load_ok"], "targets": rows, "unexpected_tests": extra,
            "ok": ok}


def full_baseline(run: dict, expected_fail: list[str], expected_pass: list[str] = ()) -> dict:
    """결함 상태의 전체 파일 실행. 예상 실패는 모두 failed, 정상 대조는 모두 passed, 오류(error) 0, 종료 코드 1,
    대상 누락 없음이어야 쓸 수 있다. (M2.2) 그 밖의 failed 는 추가 실패로 기록만 한다 — 결함 때문이라고 단정하지 않고
    사용자가 apply 전에 정확한 목록을 확인해야 하며, 수정 후에는 모두 passed 여야 한다(judge_full)."""
    st = {n: v["status"] for n, v in run["outcomes"].items()}
    bad = sorted(n for n, s in st.items() if s in ("failed", "error"))
    problems = []
    if not run["load_ok"]:
        problems.append("load_not_ok")
    if not st:
        problems.append("no_tests")
    if run["exit_code"] != 1:
        problems.append("exit_code_not_1")
    if any(s == "error" for s in st.values()):
        problems.append("error_status")
    if any(n not in st for n in (*expected_fail, *expected_pass)):
        problems.append("target_missing")
    if any(st.get(n) not in (None, "failed") for n in expected_fail):
        problems.append("expected_fail_not_failing")
    if any(st.get(n) not in (None, "passed") for n in expected_pass):
        problems.append("control_not_passing")
    additional = [{"nodeid": n, "status": st[n], "exception_type": run["outcomes"][n].get("exception_type"),
                   "evidence": {"junit": run.get("junit"), "junit_sha256": run.get("junit_sha256")}}
                  for n in bad if n not in expected_fail and n not in expected_pass]
    return {"usable": not problems, "problems": problems, "exit_code": run["exit_code"], "load_ok": run["load_ok"],
            "total": len(st), "failed_or_error": bad, "skipped": sorted(n for n, s in st.items() if s == "skipped"),
            "nodeids_sha256": _sha(canonical(sorted(st))), "outcomes_sha256": _sha(canonical(sorted(st.items()))),
            "additional_baseline_failures": additional, "additional_failure_count": len(additional),
            "review_required": bool(additional)}


def judge_full(run: dict, base: dict) -> dict:
    """수정 후 전체 파일: 실패·오류 0, 같은 테스트 집합, skip 은 결함 상태에서 이미 skip 이던 것만."""
    st = {n: v["status"] for n, v in run["outcomes"].items()}
    bad = sorted(n for n, s in st.items() if s in ("failed", "error"))
    skipped = sorted(n for n, s in st.items() if s == "skipped")
    same_set = _sha(canonical(sorted(st))) == base["nodeids_sha256"]
    fixed = all(st.get(n) == "passed" for n in base["failed_or_error"])          # 예상·추가 실패 모두 passed
    ok = run["load_ok"] and run["exit_code"] == 0 and not bad and same_set and fixed \
        and set(skipped) <= set(base["skipped"])
    return {"exit_code": run["exit_code"], "load_ok": run["load_ok"], "total": len(st), "failed_or_error": bad,
            "skipped": skipped, "same_test_set": same_set, "baseline_failures_passed": fixed, "ok": ok}


# ---------- 격리 복사본 ----------

def read_dependency(app_dir: Path, rel: str) -> bytes:
    """읽기 전용 의존 파일: 허용 목록만, 모든 경로 단계가 링크·정션이 아니고 일반 파일·크기 제한 안일 때만."""
    _need(rel in DEPENDENCY_FILES, "dependency_not_allowed", EXIT_ISOLATION, rel)
    cur, st = Path(app_dir), None
    _need(not I._is_link(cur), "dependency_is_link", EXIT_ISOLATION, rel)
    for part in rel.split("/"):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError:
            raise RepairError("dependency_missing", EXIT_ISOLATION, rel) from None
        _need(not I._is_link(cur), "dependency_is_link", EXIT_ISOLATION, rel)
    _need(st is not None and stat.S_ISREG(st.st_mode) and st.st_size <= I.MAX_FILE_BYTES, "dependency_not_regular",
          EXIT_ISOLATION, rel)
    return cur.read_bytes()


def copy_dependencies(app_dir: Path, src: Path) -> dict[str, str]:
    """의존 파일을 복사본에 새로 만들고 원본·복사본 SHA 일치를 확인한다."""
    out = {}
    for rel in DEPENDENCY_FILES:
        data = read_dependency(app_dir, rel)
        dst = src / rel
        I.check_no_links(src, dst)
        I.write_new(dst, data)
        _need(_sha(dst.read_bytes()) == _sha(data), "dependency_copy_mismatch", EXIT_ISOLATION, rel)
        out[rel] = _sha(data)
    return out


def tree(src: Path) -> dict[str, str]:
    """복사본 전체 검사: 링크·정션 없음, 파일 집합이 허용 목록과 정확히 같음(새 파일도 변경으로 본다), 파일별 SHA."""
    I.check_no_links(src, src)
    found = set()
    for dirpath, dirnames, filenames in os.walk(src):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            _need(not I._is_link(p), "copy_contains_link", EXIT_ISOLATION)
            if name in filenames:
                found.add(p.relative_to(src).as_posix())
    _need(found == set(COPY_SET), "unexpected_file_set_in_copy", EXIT_ISOLATION)
    return {**I.tree_hashes(src), **{rel: _sha((src / rel).read_bytes()) for rel in DEPENDENCY_FILES}}


def app_hashes(app_dir: Path) -> dict[str, str]:
    return {**{rel: _sha(I.read_source(app_dir, rel)) for rel in I.COPY_FILES},
            **{rel: _sha(read_dependency(app_dir, rel)) for rel in DEPENDENCY_FILES}}


def write_file(path: Path, data: bytes) -> None:
    path.write_bytes(data)


def cleanup_src(plan: dict, out: Path) -> bool:
    """phase7 루트 안의 src/ 만, 안에 링크·정션이 없을 때만 지운다."""
    src = out / "src"
    root = (plan["_base"] / OUT_PREFIX).resolve()
    _need(src.resolve().is_relative_to(root) and src.resolve() != root, "cleanup_outside_phase7", EXIT_ISOLATION)
    I.check_no_links(plan["_base"], src)
    for dirpath, dirnames, filenames in os.walk(src):
        for name in dirnames + filenames:
            _need(not I._is_link(Path(dirpath) / name), "cleanup_link_found", EXIT_ISOLATION)
    shutil.rmtree(src)
    return not src.exists()


# ---------- prepare ----------

def cmd_prepare(plan: dict, case: str, app_dir: Path = I.APP_DIR, out=print) -> int:
    t0 = time.perf_counter()
    o = case_out(plan, case)
    _need(not o.exists() and not o.is_symlink(), "output_exists", EXIT_ISOLATION, case)
    I.check_no_links(plan["_base"], o)
    T.check_location(o / "prepare" / "report.json")
    c = plan["cases"][case]
    result, result_sha = load_result(plan, case)
    spec, spec_sha = load_spec(plan, case)
    defect = I.load_defect(resolve(plan, c["defect"]))                   # 결함 재현·대상 목록에만 쓴다
    _need(defect["id"] == case, "defect_case_mismatch")
    rep = {"schema_version": SCHEMA_VERSION, "generator": GENERATOR, "case": case, "status": None, "timing_ms": {},
           "api_calls": 0, "plan_sha256": plan["_sha256"], "result_sha256": result_sha, "patch_spec_sha256": spec_sha}

    def done(status: str, code: int, **kw) -> int:
        rep.update(status=status, exit_code=code, **kw)
        rep["timing_ms"]["total"] = round((time.perf_counter() - t0) * 1000)
        T.write_new(o / "prepare" / "report.json", T.dump(rep))
        out(f"ai.repair: prepare case={case} status={status} exit={code}"
            + (f" approval_sha256={rep['approval_sha256']}" if status == "prepared" else "") + " external_send=no")
        return code

    originals = app_hashes(app_dir)
    rep["original_app_sha256"] = originals
    try:
        return _prepare_body(plan, case, app_dir, o, c, result, spec, spec_sha, result_sha, defect, rep, originals,
                             done)
    except (RepairError, I.InjectError) as exc:                          # 멈춘 이유를 보고서로 남긴다(적용 없음)
        return done("stopped", exc.exit_code if isinstance(exc, RepairError) else EXIT_ISOLATION,
                    stop_reason=exc.code, stop_detail=exc.detail)


def _prepare_body(plan, case, app_dir, o, c, result, spec, spec_sha, result_sha, defect, rep, originals, done) -> int:
    targets = defect["targets"]
    src = o / "src"
    copied = {**I.make_copy(app_dir, src), **copy_dependencies(app_dir, src)}
    _need(copied == originals, "copy_mismatch", EXIT_ISOLATION)
    info = I.apply_mutation(src, defect["mutation"])
    defect_tree = tree(src)
    rep["defect_state"] = {"file": info["file"], "line_start": info["line_start"], "line_end": info["line_end"],
                           "sha256": info["sha256_after"], "tree_sha256": defect_tree,
                           "other_files_unchanged": all(h == copied[r] for r, h in defect_tree.items()
                                                        if r != info["file"])}
    _need(rep["defect_state"]["other_files_unchanged"], "defect_state_unexpected", EXIT_DEFECT)

    retest = retest_nodeids(result)
    nodes = list(dict.fromkeys([*targets["expected_fail"], *targets["expected_pass"], *retest]))
    expect_defect = {n: ("failed" if n in targets["expected_fail"] else "passed" if n in targets["expected_pass"]
                         else None) for n in nodes}
    for n, e in defect["expected_failures"].items():
        expect_defect[n] = e["status"]
    t1 = time.perf_counter()
    d = judge_targets(run_tests(src, o / "runs" / "prepare-targets", nodes), expect_defect)
    rep["defect_tests"] = d
    if d["ok"] and c["full_regression"]:
        rep["full_regression_baseline"] = full_baseline(run_tests(src, o / "runs" / "prepare-full", [FULL_FILE]),
                                                        targets["expected_fail"], targets["expected_pass"])
    rep["timing_ms"]["defect_tests"] = round((time.perf_counter() - t1) * 1000)
    if not d["ok"]:
        return done("stopped", EXIT_DEFECT, stop_reason="defect_not_reproduced")
    if c["full_regression"] and not rep["full_regression_baseline"]["usable"]:
        return done("stopped", EXIT_DEFECT, stop_reason="full_regression_unavailable",
                    stop_detail=",".join(rep["full_regression_baseline"]["problems"]))

    patch = build_patch(spec, result, src)                              # 결함 정의를 넘기지 않는다
    _need(tree(src) == defect_tree, "copy_changed_during_prepare", EXIT_ISOLATION)
    scope = {"targets": {n: "passed" for n in nodes}, "ai_retest_nodeids": retest,
             "full_regression": c["full_regression"],
             "full_regression_baseline": ({k: rep["full_regression_baseline"][k] for k in
                                           ("total", "failed_or_error", "skipped", "nodeids_sha256", "outcomes_sha256",
                                           "additional_baseline_failures", "additional_failure_count",
                                           "review_required")}
                                          if c["full_regression"] else None)}
    ack, base_ack = required_ack(result), required_baseline_ack(scope)
    material = approval_material(plan, case, spec_sha, result_sha, patch, defect_tree, scope, ack, base_ack)
    sha = _sha(canonical(material))
    T.write_new(o / "prepare" / "patch.diff", patch["diff"].encode("utf-8"))
    T.write_new(o / "prepare" / "approval.json", T.dump({"approval_sha256": sha, "material": material}))
    _need(app_hashes(app_dir) == originals, "original_changed", EXIT_ISOLATION)
    return done("prepared", EXIT_OK, approval_sha256=sha, patch={k: patch[k] for k in
              ("file", "side", "line_start", "line_end", "changed_lines", "before_sha256", "after_sha256",
               "proposals")}, test_scope=scope, required_review_ack=ack, required_baseline_ack=base_ack, patch_author=spec["author"],
                original_app_unchanged=True)


# ---------- apply ----------

def cmd_apply(plan: dict, case: str, approve: str | None, ack: list[str] | None, app_dir: Path = I.APP_DIR,
              out=print, baseline_ack: list[str] | None = None) -> int:
    t0 = time.perf_counter()
    o = case_out(plan, case)
    _need(bool(approve), "approval_required", EXIT_APPROVAL)
    prep, _ = _read_json(o / "prepare" / "report.json", "prepare_report_missing")
    _need(prep.get("status") == "prepared", "case_not_prepared", EXIT_APPROVAL)
    _need(prep.get("plan_sha256") == plan["_sha256"], "plan_changed", EXIT_APPROVAL)
    attempt = o / "attempt.json"
    _need(not attempt.exists(), "already_attempted", EXIT_APPROVAL)
    src = o / "src"
    _need(src.is_dir(), "copy_missing", EXIT_ISOLATION)
    result, result_sha = load_result(plan, case)
    spec, spec_sha = load_spec(plan, case)
    _need(spec_sha == prep["patch_spec_sha256"], "patch_spec_changed", EXIT_APPROVAL)
    defect_tree = tree(src)
    _need(defect_tree == prep["defect_state"]["tree_sha256"], "copy_changed_since_prepare", EXIT_APPROVAL)
    originals = app_hashes(app_dir)
    _need(originals == prep["original_app_sha256"], "original_changed", EXIT_ISOLATION)
    patch = build_patch(spec, result, src)
    ack_need, base_need = required_ack(result), required_baseline_ack(prep["test_scope"])
    material = approval_material(plan, case, spec_sha, result_sha, patch, defect_tree, prep["test_scope"], ack_need,
                                 base_need)
    sha = _sha(canonical(material))
    _need(hmac.compare_digest(sha, prep["approval_sha256"]), "approval_material_changed", EXIT_APPROVAL)
    _need(hmac.compare_digest(sha, approve.strip().lower()), "approval_sha256_mismatch", EXIT_APPROVAL)
    given = sorted(ack or [])
    if ack_need:
        _need(bool(given), "review_ack_required", EXIT_APPROVAL)
    _need(given == ack_need, "review_ack_mismatch", EXIT_APPROVAL)
    base_given = sorted(baseline_ack or [])                               # (M2.2) AI needs_review 확인과 별개
    if base_need:
        _need(bool(base_given), "baseline_ack_required", EXIT_APPROVAL)
    _need(base_given == base_need, "baseline_ack_mismatch", EXIT_APPROVAL)

    try:                                                                 # 원자적 배타 생성: 사례당 1회
        with open(attempt, "xb") as f:
            f.write(T.dump({"case": case, "approval_sha256": sha, "review_ack": given, "baseline_ack": base_given,
                            "started_utc": _now(),
                            "notice": "적용 시도 기록 — 있으면 이 사례는 다시 적용하지 않는다."}))
    except FileExistsError:
        raise RepairError("already_attempted", EXIT_APPROVAL) from None

    target = src / patch["file"]
    defect_bytes = target.read_bytes()
    rep = {"schema_version": SCHEMA_VERSION, "generator": GENERATOR, "case": case, "approval_sha256": sha,
           "review_ack": given, "baseline_ack": base_given, "api_calls": 0, "patch_author": spec["author"], "timing_ms": {},
           "patch": {k: patch[k] for k in ("file", "side", "line_start", "line_end", "changed_lines",
                                           "before_sha256", "after_sha256", "proposals")}}
    verdict, reason = "failed", None
    try:
        write_file(target, patch["after_bytes"])
        patched_tree = tree(src)
        expected_tree = {**defect_tree, patch["file"]: patch["after_sha256"]}
        _need(patched_tree == expected_tree, "unexpected_file_change_after_apply", EXIT_VERIFY)
        t1 = time.perf_counter()
        scope = prep["test_scope"]
        tr = judge_targets(run_tests(src, o / "runs" / "apply-targets", list(scope["targets"])), scope["targets"])
        rep["tests_after"] = tr
        ok = tr["ok"]
        if scope["full_regression"]:                                    # 승인된 범위를 줄이지 않는다
            fr = judge_full(run_tests(src, o / "runs" / "apply-full", [FULL_FILE]), scope["full_regression_baseline"])
            rep["full_regression_after"] = fr
            ok = ok and fr["ok"]
        rep["timing_ms"]["tests_after"] = round((time.perf_counter() - t1) * 1000)
        _need(tree(src) == expected_tree, "unexpected_file_change_during_tests", EXIT_VERIFY)
        verdict = "passed" if ok else "failed"
        reason = None if ok else "tests_not_passing"
    except Exception as exc:                                             # noqa: BLE001 — 어떤 예외든 복원으로 간다
        verdict, reason = "failed", exc.code if isinstance(exc, RepairError) else f"exception:{type(exc).__name__}"
    rep.update(verdict=verdict, failure_reason=reason)

    restored = False                                                     # 성공·실패 모두 결함 상태로 되돌린 뒤 정리
    try:
        write_file(target, defect_bytes)
        restored = tree(src) == defect_tree and app_hashes(app_dir) == originals
    except Exception:                                                    # noqa: BLE001
        restored = False
    rep["restored_to_defect_state"] = restored
    rep["original_app_unchanged"] = _safe(lambda: app_hashes(app_dir) == originals)
    if restored and rep["original_app_unchanged"]:
        rep["src_cleaned"] = _safe(lambda: cleanup_src(plan, o))
    else:
        rep["src_cleaned"] = False                                       # 복원·무결성 실패: 복사본 보존
    if not restored or not rep["original_app_unchanged"]:
        rep.update(status="restore_failed", success=False, exit_code=EXIT_RESTORE)
    else:
        rep.update(status=verdict, success=verdict == "passed",
                   exit_code=EXIT_OK if verdict == "passed" else EXIT_VERIFY)
    rep["timing_ms"]["total"] = round((time.perf_counter() - t0) * 1000)
    T.write_new(o / "apply" / "report.json", T.dump(rep))
    out(f"ai.repair: apply case={case} status={rep['status']} success={rep['success']} exit={rep['exit_code']}"
        + (f" reason={reason}" if reason else "") + " external_send=no")
    return rep["exit_code"]


def _safe(fn) -> bool:
    try:
        return bool(fn())
    except Exception:                                                    # noqa: BLE001
        return False


# ---------- summary (정답 대조는 여기서만) ----------

def cmd_summary(plan: dict, out=print) -> int:
    rows = {}
    for case, c in plan["cases"].items():
        o = case_out(plan, case)
        prep = _read_json(o / "prepare" / "report.json", "prepare_report_missing")[0] \
            if (o / "prepare" / "report.json").is_file() else None
        app = _read_json(o / "apply" / "report.json", "apply_report_missing")[0] \
            if (o / "apply" / "report.json").is_file() else None
        row = {"prepared": prep is not None and prep.get("status") == "prepared",
               "prepare_status": prep and prep.get("status"), "defect_reproduced": bool(prep and prep.get("defect_tests", {}).get("ok")),
               "applied": app is not None, "apply_status": app and app.get("status"),
               "success": bool(app and app.get("success")), "restored": app and app.get("restored_to_defect_state"),
               "src_cleaned": app and app.get("src_cleaned"), "original_app_unchanged": app and app.get("original_app_unchanged"),
               "patch": prep and prep.get("patch"), "patch_author": prep and prep.get("patch_author"),
               "approval_sha256": app and app.get("approval_sha256"), "review_ack": app and app.get("review_ack"),
               "baseline_ack": app and app.get("baseline_ack"),
               "timing_ms": {"prepare": prep and prep.get("timing_ms"), "apply": app and app.get("timing_ms")},
               "api_calls": 0}
        if prep and prep.get("patch"):
            defect = I.load_defect(resolve(plan, c["defect"]))                # 사후 대조 전용
            p, ds, gt = prep["patch"], prep["defect_state"], defect["ground_truth"]
            row["post_hoc"] = {
                "gt_file_match": p["file"] == gt["location"]["file"],
                "fix_side_matches_gt": p["side"] == gt["fix_side"],
                "edit_overlaps_defect_lines": p["file"] == ds["file"] and p["line_start"] <= ds["line_end"]
                and ds["line_start"] <= p["line_end"],
                "patched_bytes_equal_original": p["after_sha256"] == prep["original_app_sha256"].get(p["file"])}
        rows[case] = row
    doc = {"schema_version": SCHEMA_VERSION, "generator": GENERATOR, "plan_sha256": plan["_sha256"], "cases": rows,
           "notes": ["성공은 확정 범위 테스트 결과로만 판정했다. 원본과의 바이트 일치는 사후 관찰이다.",
                     "패치는 Claude Code 가 M4 AI 수정 제안을 근거로 작성했고 사용자가 승인했다. Claude Code 는 정답을 알고 있었다(비독립).",
                     "AST 약화 검사는 의미상 약화를 잡지 못한다. 추가 AI API 호출은 없다."]}
    p = plan["_base"] / plan["out_dir"] / "summary.json"
    T.check_location(p)
    T.write_new(p, T.dump(doc))
    out(f"ai.repair: summary cases={len(rows)} success={sum(r['success'] for r in rows.values())} external_send=no")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ai.repair", description="승인 기반 단일 수정·재테스트 루프")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "apply", "summary"):
        s = sub.add_parser(name)
        s.add_argument("--plan", required=True)
        if name != "summary":
            s.add_argument("--case", required=True)
    sub.choices["apply"].add_argument("--approve-sha256")
    sub.choices["apply"].add_argument("--ack-review", help="needs_review 사유 코드(쉼표 구분, 결과와 정확히 같아야 함)")
    sub.choices["apply"].add_argument("--ack-baseline-failures",
                                      help="결함 상태 전체 회귀의 추가 실패 nodeid(쉼표 구분, prepare 기록과 정확히 같아야 함)")
    args = ap.parse_args(argv)
    try:
        plan = load_plan(Path(args.plan))
        if args.cmd == "prepare":
            return cmd_prepare(plan, args.case)
        if args.cmd == "apply":
            ack = [x.strip() for x in args.ack_review.split(",") if x.strip()] if args.ack_review else None
            base = [x.strip() for x in args.ack_baseline_failures.split(",") if x.strip()] \
                if args.ack_baseline_failures else None
            return cmd_apply(plan, args.case, args.approve_sha256, ack, baseline_ack=base)
        return cmd_summary(plan)
    except RepairError as exc:
        print(f"ai.repair: error {exc.code}" + (f": {exc.detail}" if exc.detail else ""), file=sys.stderr)
        return exc.exit_code
    except (I.InjectError, T.TriageError) as exc:
        print(f"ai.repair: error {exc.code}", file=sys.stderr)
        return EXIT_ISOLATION
    except Exception as exc:                                             # noqa: BLE001
        print(f"ai.repair: internal error ({type(exc).__name__})", file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
