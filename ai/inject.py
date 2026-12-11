"""(agentic-devops Phase 6 M3) 합성 결함 주입 실험 — 격리된 복사본에서만 결함을 넣고 C·D 문서를 만든다.

    python -m ai.inject --defect ai/defects/D1.json        # 결과: test-results/phase6/m3/D1/

사례 하나당 한 번: 허용 목록 복사 → Baseline(대상 테스트 통과) → 결함 1곳 주입 → 결함 상태 테스트(예상 실패 확인)
→ ai.collect 로 C 문서 → ai.context 로 D 문서(결함 상태 복사본이 소스) → 정답 위치 포함 여부 → 복사본 복원
→ Restoration(대상 테스트 다시 통과). 예상과 다르면 그 자리에서 멈추고 보고서만 남긴다(결함·테스트를 고쳐 다시 돌리지 않는다).

안전 장치
- 원본(fastapi-app/)은 읽기만 한다. 복사본은 test-results/phase6/m3/<id>/ (Git 제외) 안에만 만들고 기존 출력은 덮어쓰지 않는다.
- 복사는 COPY_FILES 허용 목록만, 모든 경로 단계가 링크·정션이 아니고 일반 파일일 때만. 데이터·.env·자격 증명·.git 은 복사하지 않는다.
- 결함은 원본 문자열이 대상 파일에 정확히 한 번 있을 때만 넣고, 줄 수가 같아야 하며, 새 주석·표식을 넣을 수 없다.
- pytest 는 고정 인자(-p no:playwright -p no:cacheprovider -p ai.inject)와 정의 파일의 허용된 nodeid 만으로 실행한다.
  환경 변수는 허용 목록만 넘긴다(DB 접속 정보·API 키는 넘기지 않는다). 테스트 프로세스 안에서는 소켓 연결을 막고,
  main·conftest·test_api 모듈이 복사본에서 불러와졌는지 기록해 확인한다.
- 정답(결함 정의·정답 위치·수정 방향)은 C·D 문서에 넣지 않는다. 생성 뒤 문서에서 정답 문자열·원래 코드·실험 경로가
  보이지 않는지 검사한다.

종료 코드(수집기 0~5·triage 10~19 와 겹치지 않게): 0 완료, 20 정의 오류, 21 격리·복사·경로 오류, 22 Baseline 실패,
23 결함 상태 결과가 예상과 다름, 24 수집기·context 실패 또는 정답 분리 위반, 25 복원 실패, 26 복사본이 아닌 모듈을 불러옴,
29 내부 오류.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "fastapi-app"
M3_ROOT = REPO_ROOT / "test-results" / "phase6" / "m3"
# 복사 허용 목록 — DB-free test_api 실행과 context 소스 색인에 필요한 것만
COPY_FILES = ("main.py", "db.py", "auth.py", "pyproject.toml",
              "tests/conftest.py", "tests/server_logs.py", "tests/test_api.py")
MUTABLE_FILES = ("main.py", "tests/test_api.py")
TEST_FILES = ("tests/test_api.py",)
MAX_FILE_BYTES = 1024 * 1024
SUBPROCESS_TIMEOUT = 600
EXIT_OK, EXIT_DEFINITION, EXIT_ISOLATION, EXIT_BASELINE, EXIT_MUTATION, EXIT_PIPELINE, EXIT_RESTORE, EXIT_LOAD, \
    EXIT_INTERNAL = 0, 20, 21, 22, 23, 24, 25, 26, 29
PYTEST_FIXED_ARGS = ("-p", "no:playwright", "-p", "no:cacheprovider", "-p", "ai.inject", "-q")
# 하위 프로세스에 넘기는 환경 변수(Windows 실행에 필요한 것만). DB·API 키·통합 테스트 변수는 넘기지 않는다.
ENV_ALLOW = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
             "HOMEDRIVE", "HOMEPATH", "HOME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "LANG", "LC_ALL", "TZ")
GUARD_ENV, LOAD_REPORT_ENV, SRC_ROOT_ENV = "AI_INJECT_GUARD", "AI_INJECT_LOAD_REPORT", "AI_INJECT_SRC_ROOT"
_LOOPBACK = ("127.0.0.1", "::1")
# 실행 디렉터리 이름은 collect 의 run_id 가 되므로 단계를 드러내지 않는 이름을 쓴다(대응은 report.json 에만).
RUN_DIRS = {"baseline": "run1", "mutated": "run2", "restored": "run3"}
DEFECT_KEYS = {"id", "summary", "mutation", "targets", "expected_failures", "ground_truth"}
GT_KEYS = {"location", "category", "acceptable_categories", "fix_side", "change_kind", "fix_direction"}
CATEGORIES = ("application_bug", "test_expectation", "test_implementation", "authentication", "locator",
              "fixture_setup", "environment", "timing", "insufficient_evidence", "unknown")
CHANGE_KINDS = ("modify_condition", "modify_value", "add_validation", "modify_test_expectation", "other")
_ID = re.compile(r"^D[1-9]\d{0,2}$")
_NODEID = re.compile(r"^tests/[A-Za-z0-9_]+\.py::[A-Za-z_][A-Za-z0-9_]*(?:\[[A-Za-z0-9_.,:=+-]{1,100}\])?$")
# 결함 코드에 정답을 알려 주는 표식이 들어가지 않게(대소문자 무시)
_MARKERS = re.compile(r"bug|fixme|todo|xxx|hack|inject|defect|mutat|ground|정답|결함|버그|주입", re.I)


class InjectError(Exception):
    def __init__(self, code: str, exit_code: int, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.exit_code, self.detail = code, exit_code, detail


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------- 결함 정의 ----------

def _comments(text: str) -> list[str]:
    return [line.split("#", 1)[1].strip() for line in text.splitlines() if "#" in line]


def validate_mutation(original, replacement) -> None:
    def bad(code: str) -> None:
        raise InjectError("definition_invalid", EXIT_DEFINITION, code)
    if not isinstance(original, str) or not isinstance(replacement, str) or not original.strip():
        bad("mutation_text")
    if original == replacement:
        bad("mutation_noop")
    if not original.endswith("\n") or not replacement.endswith("\n") or "\r" in original + replacement:
        bad("mutation_line_endings")
    if original.count("\n") != replacement.count("\n"):
        bad("mutation_line_count")                                # 줄 번호가 바뀌지 않게
    if any(c not in _comments(original) for c in _comments(replacement)):
        bad("mutation_new_comment")                               # 원래 없던 주석은 넣지 않는다
    if _MARKERS.search(replacement) and not _MARKERS.search(original):
        bad("mutation_marker")


def validate_defect(d) -> dict:
    def need(cond: bool, where: str) -> None:
        if not cond:
            raise InjectError("definition_invalid", EXIT_DEFINITION, where)
    need(isinstance(d, dict) and set(d) == DEFECT_KEYS, "keys")
    need(isinstance(d["id"], str) and bool(_ID.match(d["id"])), "id")
    need(isinstance(d["summary"], str) and bool(d["summary"].strip()), "summary")
    m = d["mutation"]
    need(isinstance(m, dict) and set(m) == {"file", "original", "replacement"}, "mutation")
    need(m["file"] in MUTABLE_FILES, "mutation.file")
    validate_mutation(m["original"], m["replacement"])
    t = d["targets"]
    need(isinstance(t, dict) and set(t) == {"expected_fail", "expected_pass"}, "targets")
    nodes = [*t["expected_fail"], *t["expected_pass"]] if all(isinstance(t[k], list) for k in t) else []
    need(bool(t["expected_fail"]) and all(isinstance(n, str) and _NODEID.match(n)
                                          and n.split("::", 1)[0] in TEST_FILES for n in nodes), "targets.nodeids")
    need(len(set(nodes)) == len(nodes), "targets.duplicate")
    ef = d["expected_failures"]
    need(isinstance(ef, dict) and set(ef) == set(t["expected_fail"]), "expected_failures")
    for n, e in ef.items():
        need(isinstance(e, dict) and set(e) == {"status", "phase", "exception_type", "message_contains"}
             and e["status"] in ("failed", "error") and isinstance(e["phase"], str)
             and isinstance(e["exception_type"], str) and isinstance(e["message_contains"], list)
             and all(isinstance(x, str) and x for x in e["message_contains"]), f"expected_failures.{n}")
    g = d["ground_truth"]
    need(isinstance(g, dict) and set(g) == GT_KEYS, "ground_truth")
    loc = g["location"]
    need(isinstance(loc, dict) and set(loc) == {"file", "function"} and loc["file"] == m["file"]
         and isinstance(loc["function"], str), "ground_truth.location")
    need(g["category"] in CATEGORIES and isinstance(g["acceptable_categories"], list)
         and g["category"] in g["acceptable_categories"]
         and all(c in CATEGORIES for c in g["acceptable_categories"]), "ground_truth.category")
    need(g["fix_side"] == ("test" if m["file"].startswith("tests/") else "application"), "ground_truth.fix_side")
    need(g["change_kind"] in CHANGE_KINDS and isinstance(g["fix_direction"], str) and g["fix_direction"].strip(),
         "ground_truth.fix")
    return d


def load_defect(path: Path) -> dict:
    try:
        raw = path.read_bytes()
        if len(raw) > 64 * 1024:
            raise ValueError
        d = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise InjectError("definition_unreadable", EXIT_DEFINITION) from None
    return validate_defect(d)


# ---------- 격리된 복사본 ----------

def _is_link(path: Path) -> bool:
    from ai.context import _is_link_stat
    return _is_link_stat(path, os.lstat(path))


def check_no_links(base: Path, target: Path) -> None:
    """base 부터 target 까지(존재하는 단계만) 링크·정션이 없어야 한다."""
    try:
        rel = target.resolve().relative_to(base.resolve())
    except ValueError:
        raise InjectError("path_outside_base", EXIT_ISOLATION) from None
    cur = base
    if _is_link(cur):
        raise InjectError("path_is_link", EXIT_ISOLATION)
    for part in rel.parts:
        cur = cur / part
        if not cur.exists() and not cur.is_symlink():
            break
        if _is_link(cur):
            raise InjectError("path_is_link", EXIT_ISOLATION)


def read_source(app_dir: Path, rel: str) -> bytes:
    if rel not in COPY_FILES:
        raise InjectError("copy_not_allowed", EXIT_ISOLATION, rel)
    cur = app_dir
    st = None
    for part in PurePosixPath(rel).parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError:
            raise InjectError("source_missing", EXIT_ISOLATION, rel) from None
        if _is_link(cur):
            raise InjectError("source_is_link", EXIT_ISOLATION, rel)
    if st is None or not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
        raise InjectError("source_not_regular", EXIT_ISOLATION, rel)
    return cur.read_bytes()


def write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "xb") as f:
            f.write(data)
    except FileExistsError:
        raise InjectError("output_exists", EXIT_ISOLATION, path.name) from None


def make_copy(app_dir: Path, src: Path) -> dict[str, str]:
    """허용 목록만 복사하고 {상대 경로: SHA-256} 을 돌려준다. 원본·복사본 SHA 가 같아야 한다."""
    if src.exists() or src.is_symlink():
        raise InjectError("output_exists", EXIT_ISOLATION, "src")
    hashes = {}
    for rel in COPY_FILES:
        data = read_source(app_dir, rel)
        dst = src / rel
        write_new(dst, data)
        if sha256(dst.read_bytes()) != sha256(data):
            raise InjectError("copy_mismatch", EXIT_ISOLATION, rel)
        hashes[rel] = sha256(data)
    return hashes


def _nl(data: bytes) -> bytes:
    return b"\r\n" if b"\r\n" in data else b"\n"


def apply_mutation(src: Path, mutation: dict) -> dict:
    """원본 문자열이 정확히 한 번 있을 때만 바꾼다. 줄 번호(1부터)와 전후 SHA 를 돌려준다."""
    path = src / mutation["file"]
    check_no_links(src, path)
    data = path.read_bytes()
    nl = _nl(data)
    old = mutation["original"].encode("utf-8").replace(b"\n", nl)
    new = mutation["replacement"].encode("utf-8").replace(b"\n", nl)
    if data.count(old) != 1:
        raise InjectError("mutation_target_not_unique", EXIT_DEFINITION, f"count={data.count(old)}")
    i = data.index(old)
    line_start = data[:i].count(b"\n") + 1
    line_end = line_start + old.count(b"\n") - 1
    mutated = data[:i] + new + data[i + len(old):]
    path.write_bytes(mutated)
    if path.read_bytes() != mutated:
        raise InjectError("mutation_write_failed", EXIT_ISOLATION)
    changed = [n + 1 for n, (a, b) in enumerate(zip(data.splitlines(), mutated.splitlines())) if a != b]
    if data.count(b"\n") != mutated.count(b"\n") or not changed or min(changed) < line_start or max(changed) > line_end:
        raise InjectError("mutation_scope_unexpected", EXIT_ISOLATION)
    return {"file": mutation["file"], "line_start": line_start, "line_end": line_end, "changed_lines": changed,
            "sha256_before": sha256(data), "sha256_after": sha256(mutated), "original_bytes": data}


def restore(src: Path, info: dict) -> str:
    path = src / info["file"]
    check_no_links(src, path)
    path.write_bytes(info["original_bytes"])
    got = sha256(path.read_bytes())
    if got != info["sha256_before"]:
        raise InjectError("restore_sha_mismatch", EXIT_RESTORE)
    return got


def tree_hashes(src: Path) -> dict[str, str]:
    return {rel: sha256((src / rel).read_bytes()) for rel in COPY_FILES}


# ---------- 테스트 실행 ----------

def child_env(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOW}
    env.update(PYTHONPATH=str(REPO_ROOT), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.update(extra)
    return env


def build_pytest_command(junit: Path, nodeids: list[str]) -> list[str]:
    for n in nodeids:
        if not _NODEID.match(n) or n.split("::", 1)[0] not in TEST_FILES:
            raise InjectError("nodeid_not_allowed", EXIT_DEFINITION)
    return [sys.executable, "-m", "pytest", *PYTEST_FIXED_ARGS, f"--junitxml={junit}", *nodeids]


def junit_outcomes(junit: Path) -> dict[str, dict]:
    from ai.collect import parse_junit
    root = parse_junit(junit.read_bytes())
    out = {}
    for tc in root.iter("testcase"):
        cls, name = tc.get("classname", ""), tc.get("name", "")
        nodeid = f"{cls.replace('.', '/')}.py::{name}"
        status, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                status = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                message = (el.get("message") or "") + "\n" + (el.text or "")
                break
        out[nodeid] = {"status": status, "message": message}
    return out


def run_pytest(src: Path, run_dir: Path, nodeids: list[str]) -> dict:
    """대상 테스트만 복사본에서 실행한다. 결과·불러온 모듈 위치를 돌려준다(메시지 원문은 보고서에 넣지 않는다)."""
    if run_dir.exists():
        raise InjectError("output_exists", EXIT_ISOLATION, run_dir.name)
    (run_dir / "junit").mkdir(parents=True)
    (run_dir / "data").mkdir()
    load = run_dir / "load.json"
    junit = run_dir / "junit" / "results.xml"
    env = child_env({GUARD_ENV: "1", LOAD_REPORT_ENV: str(load), SRC_ROOT_ENV: str(src.resolve()),
                     "TODO_FILE": str(run_dir / "data" / "todo.json"),
                     "TEMPLATE_FILE": str(run_dir / "data" / "task_templates.json"),
                     "TEST_SERVER_LOG_DIR": str(run_dir / "logs")})
    try:
        r = subprocess.run(build_pytest_command(junit, nodeids), cwd=src, env=env, capture_output=True,
                           timeout=SUBPROCESS_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        raise InjectError("pytest_not_run", EXIT_INTERNAL) from None
    (run_dir / "pytest.log").write_bytes(r.stdout + b"\n--- stderr ---\n" + r.stderr)
    if not junit.is_file() or not load.is_file():
        raise InjectError("pytest_no_report", EXIT_INTERNAL, f"exit={r.returncode}")
    loaded = json.loads(load.read_text(encoding="utf-8"))
    outcomes = junit_outcomes(junit)
    return {"exit_code": r.returncode, "outcomes": outcomes, "loaded": loaded,
            "load_ok": check_loaded(loaded, src), "nodeids": nodeids}


def check_loaded(loaded: dict, src: Path) -> bool:
    """main·conftest·test_api 가 모두 복사본에서 불러와졌는지, 소켓 차단이 켜졌는지."""
    root = src.resolve()
    files = loaded.get("modules", {})
    need = {"main": "main.py", "conftest": "tests/conftest.py", "test_api": "tests/test_api.py"}
    try:
        return loaded.get("guard") is True and all(
            Path(files[k]).resolve() == (root / v).resolve() for k, v in need.items())
    except (KeyError, TypeError, OSError):
        return False


def summarize(run: dict, expected_fail: list[str], expected_pass: list[str], expectations: dict | None) -> dict:
    """대상별 실제 결과와 예상 일치 여부. expectations 가 None 이면 모두 통과해야 한다."""
    res, ok = {}, run["load_ok"]
    for n in [*expected_fail, *expected_pass]:
        o = run["outcomes"].get(n)
        st = o["status"] if o else "missing"
        if expectations is None or n in expected_pass:
            match = st == "passed"
            detail = {}
        else:
            e = expectations[n]
            found = [s for s in e["message_contains"] if o and s in o["message"]]
            match = st == e["status"] and len(found) == len(e["message_contains"])
            detail = {"message_contains_found": len(found), "message_contains_expected": len(e["message_contains"])}
        res[n] = {"status": st, "as_expected": match, **detail}
        ok = ok and match
    extra = sorted(set(run["outcomes"]) - set(res))
    return {"exit_code": run["exit_code"], "load_ok": run["load_ok"], "targets": res, "unexpected_tests": extra,
            "all_as_expected": ok and not extra}


# ---------- C·D 문서 ----------

def run_module(args: list[str], cwd: Path) -> int:
    try:
        r = subprocess.run([sys.executable, "-m", *args], cwd=cwd, env=child_env({}), capture_output=True,
                           timeout=SUBPROCESS_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        raise InjectError("module_not_run", EXIT_INTERNAL, args[0]) from None
    return r.returncode


def leak_findings(data: bytes, defect: dict, out_dir: Path) -> list[str]:
    """C·D 문서에서 정답·결함 정의·원래 코드·실험 경로가 보이면 그 종류를 돌려준다(값은 넣지 않는다)."""
    text = data.decode("utf-8", "replace")
    g = defect["ground_truth"]
    checks = {"summary": defect["summary"], "fix_direction": g["fix_direction"],
              "defect_dir": "ai/defects", "out_dir_name": "phase6/m3", "out_dir_abs": str(out_dir),
              "out_dir_abs_posix": out_dir.as_posix(), "out_dir_abs_json": json.dumps(str(out_dir))[1:-1]}
    found = [k for k, v in checks.items() if v and v in text]
    for i, line in enumerate(defect["mutation"]["original"].splitlines()):
        s = line.split("#", 1)[0].strip()
        if s and s not in defect["mutation"]["replacement"] and json.dumps(s, ensure_ascii=False)[1:-1] in text:
            found.append(f"original_code_line{i + 1}")
    if re.search(r"\b(?:defect|inject|mutat|ground[_ ]truth)\w*", text, re.I):
        found.append("marker_word")
    return found


def common_part_equal(c_doc: dict, d_doc: dict) -> bool:
    skip = {"schema_version", "generator", "base", "code_context"}
    return {k: v for k, v in d_doc.items() if k not in skip} == {k: v for k, v in c_doc.items()
                                                                if k not in ("schema_version", "generator")}


def gt_coverage(d_doc: dict, file: str, start: int, end: int, expected_fail: list[str]) -> dict:
    from ai import context as C
    cc = d_doc["code_context"]
    by_id = {s["id"]: s for s in cc["snippets"]}
    out = {}
    for f, pf in zip(d_doc["failures"], cc["failures"]):
        if f["nodeid"] not in expected_fail:
            continue
        cov = C.location_coverage(d_doc, file, start, end, f["id"])
        refs = [{"ref": r["ref"], "priority": r["priority"], "reasons": r["reasons"]}
                for r in pf["refs"] if by_id[r["snippet"]]["path"] == file and any(
                    s["start"] <= end and start <= s["end"] for s in by_id[r["snippet"]]["segments"])]
        locs = [{"file": e["location"]["file"], "line": e["location"]["line"]} for e in f["events"] if e.get("location")]
        out[f["id"]] = {"nodeid": f["nodeid"], **cov, "covering_refs": refs, "failure_locations": locs,
                        "code_refs": len(pf["refs"]), "omitted": len(pf["omitted"])}
    return out


def check_failure_events(c_doc: dict, expectations: dict) -> dict:
    """수집된 실패의 단계·예외 종류가 정의와 같은지(메시지 원문은 넣지 않는다)."""
    res = {}
    by_node = {f["nodeid"]: f for f in c_doc["failures"]}
    for n, e in expectations.items():
        f = by_node.get(n)
        ev = f["events"][0] if f and f["events"] else {}
        res[n] = {"collected": f is not None, "status": f and f["status"], "phase": ev.get("phase"),
                  "exception_type": ev.get("exception_type"),
                  "as_expected": bool(f) and f["status"] == e["status"] and ev.get("phase") == e["phase"]
                  and ev.get("exception_type") == e["exception_type"]}
    return res


# ---------- 실험 1회 ----------

def run_case(defect: dict, out: Path, app_dir: Path = APP_DIR) -> dict:
    src, runs = out / "src", out / "runs"
    t = defect["targets"]
    targets = [*t["expected_fail"], *t["expected_pass"]]
    rep: dict = {"id": defect["id"], "status": None, "stopped_at": None, "steps": {}, "run_dirs": dict(RUN_DIRS),
                 "notice": "보고서·결함 정의·정답은 AI 입력이 아니다. C·D 문서(c/, d/)만 분석 입력 후보다."}
    steps = rep["steps"]

    def stop(step: str, code: str, exit_code: int) -> dict:
        rep.update(status="stopped", stopped_at=step, stop_reason=code, exit_code=exit_code)
        return rep

    originals = {rel: sha256(read_source(app_dir, rel)) for rel in COPY_FILES}
    copied = make_copy(app_dir, src)
    steps["copy"] = {"files": copied, "matches_original": copied == originals}
    if copied != originals:
        return stop("copy", "copy_mismatch", EXIT_ISOLATION)

    b = summarize(run_pytest(src, runs / RUN_DIRS["baseline"], targets), t["expected_fail"], t["expected_pass"], None)
    steps["baseline"] = b
    if not b["load_ok"]:
        return stop("baseline", "module_not_from_copy", EXIT_LOAD)
    if b["exit_code"] != 0 or not b["all_as_expected"]:
        return stop("baseline", "baseline_not_passing", EXIT_BASELINE)

    info = apply_mutation(src, defect["mutation"])
    try:
        return _after_mutation(defect, out, src, runs, info, copied, originals, rep, stop, app_dir)
    except Exception:
        if sha256((src / info["file"]).read_bytes()) != info["sha256_before"]:
            restore(src, info)                                    # 예외로 멈춰도 복사본을 결함 상태로 두지 않는다
        raise


def _after_mutation(defect, out, src, runs, info, copied, originals, rep, stop, app_dir) -> dict:
    t = defect["targets"]
    targets = [*t["expected_fail"], *t["expected_pass"]]
    steps = rep["steps"]
    steps["mutation"] = {k: v for k, v in info.items() if k != "original_bytes"}
    steps["mutation"]["other_files_unchanged"] = all(
        h == copied[rel] for rel, h in tree_hashes(src).items() if rel != info["file"])
    m = summarize(run_pytest(src, runs / RUN_DIRS["mutated"], targets), t["expected_fail"], t["expected_pass"],
                  defect["expected_failures"])
    steps["mutated_tests"] = m
    if not m["load_ok"]:
        restore(src, info)
        return stop("mutated_tests", "module_not_from_copy", EXIT_LOAD)
    if m["exit_code"] != 1 or not m["all_as_expected"] or not steps["mutation"]["other_files_unchanged"]:
        steps["restore"] = {"sha256": restore(src, info)}
        return stop("mutated_tests", "unexpected_outcome", EXIT_MUTATION)

    c_path, d_path = out / "c" / "failure_context.json", out / "d" / "failure_context_d.json"
    rc = run_module(["ai.collect", "--run-dir", str(runs / RUN_DIRS["mutated"]), "--output", str(c_path)], cwd=src)
    steps["collect"] = {"exit_code": rc}
    if rc != 0 or not c_path.is_file():
        steps["restore"] = {"sha256": restore(src, info)}
        return stop("collect", "collector_failed", EXIT_PIPELINE)
    c_raw = c_path.read_bytes()
    c_doc = json.loads(c_raw)
    steps["collect"].update(bytes=len(c_raw), sha256=sha256(c_raw), failures=len(c_doc["failures"]),
                            events=check_failure_events(c_doc, defect["expected_failures"]))
    rc = run_module(["ai.context", "--input", str(c_path), "--source-root", str(src), "--output", str(d_path)],
                    cwd=REPO_ROOT)
    steps["context"] = {"exit_code": rc}
    if rc != 0 or not d_path.is_file():
        steps["restore"] = {"sha256": restore(src, info)}
        return stop("context", "context_failed", EXIT_PIPELINE)
    d_raw = d_path.read_bytes()
    d_doc = json.loads(d_raw)
    cc = d_doc["code_context"]
    src_sha = {f["path"]: f["sha256"] for f in cc["source"]["files"]}
    steps["context"].update(bytes=len(d_raw), sha256=sha256(d_raw), totals=cc["totals"], warnings=cc["warnings"],
                            base_sha_matches_c=d_doc["base"]["sha256"] == sha256(c_raw),
                            source_is_mutated_copy=src_sha.get(info["file"]) == info["sha256_after"])
    steps["ground_truth"] = {"file": info["file"], "line_start": info["line_start"], "line_end": info["line_end"],
                             "function": defect["ground_truth"]["location"]["function"],
                             "coverage": gt_coverage(d_doc, info["file"], info["line_start"], info["line_end"],
                                                     t["expected_fail"])}
    steps["separation"] = {"common_failure_info_equal": common_part_equal(c_doc, d_doc),
                           "c_leaks": leak_findings(c_raw, defect, out), "d_leaks": leak_findings(d_raw, defect, out)}
    events_ok = all(v["as_expected"] for v in steps["collect"]["events"].values())

    steps["restore"] = {"sha256": restore(src, info)}
    restored = tree_hashes(src)
    steps["restore"]["all_files_match_original"] = restored == originals
    if restored != originals:
        return stop("restore", "restore_mismatch", EXIT_RESTORE)
    r = summarize(run_pytest(src, runs / RUN_DIRS["restored"], targets), t["expected_fail"], t["expected_pass"], None)
    steps["restored_tests"] = r
    if not r["load_ok"]:
        return stop("restored_tests", "module_not_from_copy", EXIT_LOAD)
    if r["exit_code"] != 0 or not r["all_as_expected"]:
        return stop("restored_tests", "restoration_not_passing", EXIT_RESTORE)
    sep = steps["separation"]
    if sep["c_leaks"] or sep["d_leaks"] or not sep["common_failure_info_equal"] or not events_ok \
            or not steps["context"]["base_sha_matches_c"] or not steps["context"]["source_is_mutated_copy"]:
        return stop("separation", "separation_or_event_check_failed", EXIT_PIPELINE)
    steps["original_app_unchanged"] = {rel: sha256(read_source(app_dir, rel)) for rel in COPY_FILES} == originals
    if not steps["original_app_unchanged"]:
        return stop("final", "original_changed", EXIT_ISOLATION)
    rep.update(status="completed", exit_code=EXIT_OK)
    return rep


def prepare_out(defect_id: str, out_root: Path = M3_ROOT) -> Path:
    from ai import triage as T
    out = out_root / defect_id
    if not out.resolve().is_relative_to(M3_ROOT.resolve()):
        raise InjectError("output_outside_m3", EXIT_ISOLATION)
    if out.exists() or out.is_symlink():
        raise InjectError("output_exists", EXIT_ISOLATION, defect_id)
    check_no_links(REPO_ROOT, out)
    try:
        T.check_location(out / "report.json")
    except T.TriageError as exc:
        raise InjectError(exc.code, EXIT_ISOLATION) from None
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ai.inject", description="격리된 복사본에서 합성 결함 1건 실험")
    ap.add_argument("--defect", required=True, help="ai/defects/<id>.json")
    args = ap.parse_args(argv)
    try:
        defect = load_defect(Path(args.defect))
        out = prepare_out(defect["id"])
        try:
            rep = run_case(defect, out)
        except InjectError as exc:
            rep = {"id": defect["id"], "status": "stopped", "stop_reason": exc.code, "exit_code": exc.exit_code}
        write_new(out / "report.json", (json.dumps(rep, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        print(f"ai.inject: {defect['id']} status={rep['status']} exit={rep['exit_code']}"
              + (f" stopped_at={rep.get('stopped_at')} reason={rep.get('stop_reason')}" if rep["status"] != "completed" else ""))
        return rep["exit_code"]
    except InjectError as exc:
        print(f"ai.inject: error {exc.code}" + (f": {exc.detail}" if exc.detail else ""), file=sys.stderr)
        return exc.exit_code
    except Exception as exc:                                      # noqa: BLE001
        print(f"ai.inject: internal error ({type(exc).__name__})", file=sys.stderr)
        return EXIT_INTERNAL


# ---------- pytest 플러그인 (복사본 테스트 프로세스 안에서만, -p ai.inject) ----------

def pytest_configure(config) -> None:
    if os.environ.get(GUARD_ENV) != "1":
        return

    def deny(*_a, **_k):
        raise OSError("network disabled by ai.inject")

    # 이 프로세스가 직접 listen 한 루프백 포트만 허용한다(Windows asyncio 의 socketpair 대체 구현용).
    # 외부 주소·DB 포트 등 다른 연결은 모두 막는다.
    own_ports: set[int] = set()
    orig_listen, orig_connect, orig_connect_ex = socket.socket.listen, socket.socket.connect, socket.socket.connect_ex

    def guarded_listen(self, *a, **k):
        result = orig_listen(self, *a, **k)
        try:
            name = self.getsockname()
            if isinstance(name, tuple) and name[0] in _LOOPBACK:
                own_ports.add(int(name[1]))
        except OSError:
            pass
        return result

    def _allowed(address) -> bool:
        return (isinstance(address, tuple) and len(address) >= 2 and address[0] in _LOOPBACK
                and isinstance(address[1], int) and address[1] in own_ports)

    def guarded_connect(self, address):
        if not _allowed(address):
            deny()
        return orig_connect(self, address)

    def guarded_connect_ex(self, address):
        if not _allowed(address):
            deny()
        return orig_connect_ex(self, address)

    socket.socket.listen = guarded_listen                        # type: ignore[method-assign]
    socket.socket.connect = guarded_connect                      # type: ignore[method-assign]
    socket.socket.connect_ex = guarded_connect_ex                # type: ignore[method-assign]
    socket.create_connection = deny                              # type: ignore[assignment]
    socket.getaddrinfo = deny                                    # type: ignore[assignment]


def pytest_sessionfinish(session, exitstatus) -> None:
    path = os.environ.get(LOAD_REPORT_ENV)
    if os.environ.get(GUARD_ENV) != "1" or not path:
        return
    mods = {}
    for name in ("main", "db", "auth", "conftest", "test_api", "server_logs"):
        m = sys.modules.get(name)
        if m is not None and getattr(m, "__file__", None):
            mods[name] = os.path.realpath(m.__file__)
    for name, m in list(sys.modules.items()):                    # rootdir 기준 이름(tests.test_api 등)도
        f = getattr(m, "__file__", None) or ""
        if name.endswith("test_api") and "test_api" not in mods and f:
            mods["test_api"] = os.path.realpath(f)
        if name.endswith("conftest") and "conftest" not in mods and f:
            mods["conftest"] = os.path.realpath(f)
    Path(path).write_text(json.dumps({"guard": socket.socket.connect.__name__ == "guarded_connect" and socket.getaddrinfo.__name__ == "deny", "modules": mods}),
                          encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
