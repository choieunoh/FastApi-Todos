"""ai.inject (Phase 6 M3) — 임시 폴더의 합성 소스만 쓴다. 실제 pytest 하위 실행·DB·네트워크를 쓰지 않는다."""
import copy
import hashlib
import json
import os
import re
import socket
import sys
from pathlib import Path

import pytest

from ai import inject as I

DEFECT_DIR = Path(I.__file__).parent / "defects"
REAL = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(DEFECT_DIR.glob("D*.json"))}

MAIN = "def f(tags):\n    seen = set()\n    if t not in seen:  # 원래 주석\n        seen.add(t)\n    return 1\n"


def fake_app(root: Path, crlf: bool = False) -> Path:
    for rel in I.COPY_FILES:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        text = MAIN if rel == "main.py" else f"# {rel}\nx = 1\n"
        p.write_bytes(text.replace("\n", "\r\n" if crlf else "\n").encode())
    (root / "todo.json").write_text("[]")                       # 복사 대상이 아니다
    (root / ".env").write_text("SECRET=1")
    return root


def defect(**over):
    d = copy.deepcopy(REAL["D1"])
    d.update(over)
    return d


# ---------- 정의 ----------

def test_real_definitions_are_valid_and_unique_in_real_source():
    assert sorted(REAL) == ["D1", "D2", "D3"]
    for d in REAL.values():
        I.validate_defect(d)
        data = (I.APP_DIR / d["mutation"]["file"]).read_bytes()          # 읽기만 한다
        nl = b"\r\n" if b"\r\n" in data else b"\n"
        assert data.count(d["mutation"]["original"].encode().replace(b"\n", nl)) == 1
        assert d["ground_truth"]["fix_side"] == ("test" if d["mutation"]["file"].startswith("tests/") else "application")
    assert REAL["D3"]["mutation"]["file"] == "tests/test_api.py" and REAL["D3"]["ground_truth"]["category"] == "test_implementation"
    assert {REAL["D1"]["ground_truth"]["category"], REAL["D2"]["ground_truth"]["category"]} == {"application_bug"}


@pytest.mark.parametrize("change,where", [
    (lambda d: d.update(extra=1), "keys"),
    (lambda d: d.update(id="X1"), "id"),
    (lambda d: d["mutation"].update(file="../main.py"), "mutation.file"),
    (lambda d: d["mutation"].update(file="db.py"), "mutation.file"),
    (lambda d: d["targets"]["expected_fail"].append("tests/test_api.py::t; rm -rf /"), "targets.nodeids"),
    (lambda d: d["targets"]["expected_pass"].append("tests/other.py::test_x"), "targets.nodeids"),
    (lambda d: d["targets"]["expected_pass"].append(d["targets"]["expected_fail"][0]), "targets.duplicate"),
    (lambda d: d["expected_failures"].clear(), "expected_failures"),
    (lambda d: d["ground_truth"].update(category="cosmic"), "ground_truth.category"),
    (lambda d: d["ground_truth"].update(fix_side="test"), "ground_truth.fix_side"),
    (lambda d: d["ground_truth"]["location"].update(file="tests/test_api.py"), "ground_truth.location"),
])
def test_definition_errors(change, where):
    d = defect()
    change(d)
    with pytest.raises(I.InjectError) as e:
        I.validate_defect(d)
    assert e.value.exit_code == I.EXIT_DEFINITION and e.value.detail == where


@pytest.mark.parametrize("orig,repl,code", [
    ("a = 1\n", "a = 1\n", "mutation_noop"),
    ("a = 1\n", "a = 2", "mutation_line_endings"),
    ("a = 1\n", "a = 2\nb = 3\n", "mutation_line_count"),
    ("a = 1\n", "a = 2  # 여기가 틀림\n", "mutation_new_comment"),
    ("a = 1  # 원래\n", "a = 2  # 원래 수정됨\n", "mutation_new_comment"),
    ("a = 1\n", "a_bug = 2\n", "mutation_marker"),
    ("   \n", "a\n", "mutation_text"),
])
def test_mutation_rules(orig, repl, code):
    with pytest.raises(I.InjectError) as e:
        I.validate_mutation(orig, repl)
    assert e.value.detail == code
    I.validate_mutation("a = 1  # 원래\n", "a = 2  # 원래\n")                     # 같은 주석 유지는 허용


# ---------- 복사·주입·복원 ----------

@pytest.mark.parametrize("crlf", [False, True])
def test_copy_mutate_restore_roundtrip(tmp_path, crlf):
    app = fake_app(tmp_path / "app", crlf)
    src = tmp_path / "out" / "src"
    hashes = I.make_copy(app, src)
    assert set(hashes) == set(I.COPY_FILES) and not (src / "todo.json").exists() and not (src / ".env").exists()
    assert all(hashlib.sha256((app / r).read_bytes()).hexdigest() == h for r, h in hashes.items())
    mut = {"file": "main.py", "original": "    if t not in seen:  # 원래 주석\n        seen.add(t)\n",
           "replacement": "    if t in seen:  # 원래 주석\n        seen.add(t)\n"}
    info = I.apply_mutation(src, mut)
    assert (info["line_start"], info["line_end"], info["changed_lines"]) == (3, 4, [3])
    assert I.tree_hashes(src)["db.py"] == hashes["db.py"] and info["sha256_before"] == hashes["main.py"]
    assert (b"\r\n" in (src / "main.py").read_bytes()) is crlf
    assert I.restore(src, info) == hashes["main.py"] and I.tree_hashes(src) == hashes
    assert I.tree_hashes(app) == hashes                                             # 원본은 그대로


def test_mutation_requires_exactly_one_match(tmp_path):
    src = tmp_path / "src"
    I.make_copy(fake_app(tmp_path / "app"), src)
    with pytest.raises(I.InjectError) as e:
        I.apply_mutation(src, {"file": "main.py", "original": "x = 404\n", "replacement": "x = 405\n"})
    assert e.value.code == "mutation_target_not_unique"
    (src / "main.py").write_text(MAIN + MAIN)
    with pytest.raises(I.InjectError):
        I.apply_mutation(src, {"file": "main.py", "original": "    return 1\n", "replacement": "    return 2\n"})


def test_copy_refuses_existing_output_and_missing_source(tmp_path):
    app = fake_app(tmp_path / "app")
    src = tmp_path / "src"
    src.mkdir()
    with pytest.raises(I.InjectError) as e:
        I.make_copy(app, src)
    assert e.value.code == "output_exists"
    (app / "db.py").unlink()
    with pytest.raises(I.InjectError) as e:
        I.make_copy(app, tmp_path / "src2")
    assert e.value.code == "source_missing"
    with pytest.raises(I.InjectError):
        I.read_source(app, ".env")


def test_copy_refuses_link(tmp_path):
    app = fake_app(tmp_path / "app")
    (app / "db.py").unlink()
    try:
        os.symlink(app / "auth.py", app / "db.py")
    except (OSError, NotImplementedError):
        pytest.skip("symlink 생성 권한 없음")
    with pytest.raises(I.InjectError) as e:
        I.make_copy(app, tmp_path / "src")
    assert e.value.code == "source_is_link"


def test_copy_refuses_junction(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows 전용")
    import subprocess
    app = fake_app(tmp_path / "app")
    real_tests = tmp_path / "real_tests"
    (app / "tests").rename(real_tests)
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(app / "tests"), str(real_tests)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("junction 생성 불가")
    with pytest.raises(I.InjectError) as e:
        I.make_copy(app, tmp_path / "src")
    assert e.value.code == "source_is_link"


def test_prepare_out_only_under_m3_and_not_existing(tmp_path, monkeypatch):
    with pytest.raises(I.InjectError) as e:
        I.prepare_out("D1", tmp_path)
    assert e.value.code == "output_outside_m3"
    fake_m3 = tmp_path / "m3"
    (fake_m3 / "D1").mkdir(parents=True)
    monkeypatch.setattr(I, "M3_ROOT", fake_m3)
    with pytest.raises(I.InjectError) as e:
        I.prepare_out("D1", fake_m3)
    assert e.value.code == "output_exists"


# ---------- 테스트 실행 인자·결과 판정 ----------

def test_pytest_command_is_fixed_and_allowlisted(tmp_path):
    cmd = I.build_pytest_command(tmp_path / "r.xml", ["tests/test_api.py::test_a", "tests/test_api.py::test_b[x-1]"])
    assert cmd[1:3] == ["-m", "pytest"]
    assert cmd[3:3 + len(I.PYTEST_FIXED_ARGS)] == list(I.PYTEST_FIXED_ARGS)
    assert "no:playwright" in cmd and "no:cacheprovider" in cmd and cmd[-2:] == ["tests/test_api.py::test_a",
                                                                                 "tests/test_api.py::test_b[x-1]"]
    for bad in ("tests/test_api.py::t --pdb", "-k x", "tests/test_ui.py::test_a", "../tests/test_api.py::t"):
        with pytest.raises(I.InjectError):
            I.build_pytest_command(tmp_path / "r.xml", [bad])


def test_child_env_drops_secrets(monkeypatch):
    for k in ("DATABASE_URL", "TEST_DATABASE_URL", "ANTHROPIC_API_KEY", "INTEGRATION_PASSWORD", "ARTIFACT_PROBE"):
        monkeypatch.setenv(k, "x")
    env = I.child_env({"A": "1"})
    assert not {"DATABASE_URL", "TEST_DATABASE_URL", "ANTHROPIC_API_KEY", "INTEGRATION_PASSWORD",
                "ARTIFACT_PROBE"} & set(env)
    assert env["PYTHONDONTWRITEBYTECODE"] == "1" and env["A"] == "1" and env["PYTHONPATH"] == str(I.REPO_ROOT)


JUNIT = """<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" tests="3">
<testcase classname="tests.test_api" name="test_a"/>
<testcase classname="tests.test_api" name="test_b[x-1]"><failure message="AssertionError: assert 'work' == 1">t</failure></testcase>
<testcase classname="tests.test_api" name="test_c"><error message="failed on setup">e</error></testcase>
</testsuite></testsuites>"""


def test_junit_outcomes_and_summary(tmp_path):
    p = tmp_path / "r.xml"
    p.write_text(JUNIT, encoding="utf-8")
    out = I.junit_outcomes(p)
    assert {k: v["status"] for k, v in out.items()} == {"tests/test_api.py::test_a": "passed",
                                                         "tests/test_api.py::test_b[x-1]": "failed",
                                                         "tests/test_api.py::test_c": "error"}
    run = {"exit_code": 1, "outcomes": out, "load_ok": True}
    exp = {"tests/test_api.py::test_b[x-1]": {"status": "failed", "phase": "call", "exception_type": "AssertionError",
                                              "message_contains": ["'work'"]}}
    s = I.summarize(run, ["tests/test_api.py::test_b[x-1]"], ["tests/test_api.py::test_a"], exp)
    assert not s["all_as_expected"] and s["unexpected_tests"] == ["tests/test_api.py::test_c"]
    del out["tests/test_api.py::test_c"]
    s = I.summarize(run, ["tests/test_api.py::test_b[x-1]"], ["tests/test_api.py::test_a"], exp)
    assert s["all_as_expected"] and s["targets"]["tests/test_api.py::test_b[x-1]"]["message_contains_found"] == 1
    exp["tests/test_api.py::test_b[x-1]"]["message_contains"] = ["다른 원인"]
    assert not I.summarize(run, ["tests/test_api.py::test_b[x-1]"], ["tests/test_api.py::test_a"], exp)["all_as_expected"]
    assert not I.summarize(run, ["tests/test_api.py::test_b[x-1]"], [], None)["all_as_expected"]   # Baseline 은 모두 통과


def test_check_loaded_requires_copy_modules_and_guard(tmp_path):
    src = tmp_path / "src"
    (src / "tests").mkdir(parents=True)
    good = {"guard": True, "modules": {"main": str(src / "main.py"), "conftest": str(src / "tests" / "conftest.py"),
                                       "test_api": str(src / "tests" / "test_api.py")}}
    assert I.check_loaded(good, src)
    assert not I.check_loaded({**good, "guard": False}, src)
    wrong = copy.deepcopy(good)
    wrong["modules"]["main"] = str(I.APP_DIR / "main.py")                             # 원본 앱을 불러온 경우
    assert not I.check_loaded(wrong, src)
    del wrong["modules"]["main"]
    assert not I.check_loaded(wrong, src)


def test_plugin_blocks_sockets_and_reports_modules(tmp_path, monkeypatch):
    import _socket
    # ai/tests conftest 의 차단 대신 이 플러그인 차단만 남긴다(차단 대상은 실제 연결 전에 거부된다)
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, getattr(_socket.socket, name))
    monkeypatch.setattr(socket.socket, "listen", socket.socket.listen)
    monkeypatch.setattr(socket, "create_connection", socket.create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    report = tmp_path / "load.json"
    monkeypatch.setenv(I.GUARD_ENV, "1")
    monkeypatch.setenv(I.LOAD_REPORT_ENV, str(report))
    I.pytest_configure(None)
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", 9))
    with pytest.raises(OSError):
        socket.getaddrinfo("example.com", 443)
    for addr in (("127.0.0.1", 5433), ("192.0.2.1", 80)):        # 직접 listen 하지 않은 포트·외부 주소
        s = socket.socket()
        try:
            with pytest.raises(OSError, match="ai.inject"):
                s.connect(addr)
            with pytest.raises(OSError, match="ai.inject"):
                s.connect_ex(addr)
        finally:
            s.close()
    # 같은 프로세스가 listen 한 루프백 포트는 허용(Windows asyncio 이벤트 루프의 socketpair)
    if hasattr(socket, "_fallback_socketpair"):
        a, b = socket._fallback_socketpair()
        a.close()
        b.close()
    import asyncio
    loop = asyncio.new_event_loop()
    loop.close()
    I.pytest_sessionfinish(None, 0)
    rep = json.loads(report.read_text(encoding="utf-8"))
    assert rep["guard"] is True and isinstance(rep["modules"], dict)


def test_plugin_inactive_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv(I.GUARD_ENV, raising=False)
    before = socket.socket.connect
    I.pytest_configure(None)
    I.pytest_sessionfinish(None, 0)
    assert socket.socket.connect is before


# ---------- 정답 분리·C/D 비교 ----------

def test_leak_findings(tmp_path):
    d = REAL["D1"]
    out = tmp_path / "m3" / "D1"
    clean = json.dumps({"code": d["mutation"]["replacement"], "msg": "assert ['Work', 'work'] == ['Work']"}).encode()
    assert I.leak_findings(clean, d, out) == []
    leaks = [d["ground_truth"]["fix_direction"], d["summary"], "ai/defects/D1.json", "test-results/phase6/m3/D1",
             d["mutation"]["original"], "this was injected"]
    found = [I.leak_findings(json.dumps({"x": s}, ensure_ascii=False).encode(), d, out) for s in leaks]
    assert found[0] == ["fix_direction"] and found[1] == ["summary"] and "defect_dir" in found[2]
    assert "out_dir_name" in found[3] and "original_code_line1" in found[4] and found[5] == ["marker_word"]


def test_common_part_equal():
    c = {"schema_version": "1.0", "generator": "ai.collect", "run_id": "r", "failures": [{"id": "F001"}]}
    d = {**c, "schema_version": "1.1", "generator": "ai.context", "base": {}, "code_context": {}}
    assert I.common_part_equal(c, d)
    d["failures"] = [{"id": "F001", "x": 1}]
    assert not I.common_part_equal(c, d)


def test_gt_coverage_counts_only_expected_failures():
    snip = {"id": "S01", "path": "main.py", "segments": [{"start": 10, "end": 20, "lines": ["x"] * 11}]}
    d = {"failures": [{"id": "F001", "nodeid": "tests/test_api.py::test_a",
                       "events": [{"location": {"file": "tests/test_api.py", "line": 5}}]},
                      {"id": "F002", "nodeid": "tests/test_api.py::test_other", "events": []}],
         "code_context": {"snippets": [snip],
                          "failures": [{"failure_id": "F001", "refs": [{"ref": "F001.code1", "snippet": "S01",
                                                                         "priority": 3, "reasons": ["handler_callee"]}],
                                        "omitted": []},
                                       {"failure_id": "F002", "refs": [], "omitted": []}]}}
    cov = I.gt_coverage(d, "main.py", 12, 13, ["tests/test_api.py::test_a"])
    assert list(cov) == ["F001"] and cov["F001"]["fully_covered"] and cov["F001"]["covering_refs"][0]["ref"] == "F001.code1"
    assert I.gt_coverage(d, "main.py", 30, 31, ["tests/test_api.py::test_a"])["F001"]["any_covered"] is False


def test_check_failure_events():
    c = {"failures": [{"nodeid": "tests/test_api.py::test_a", "status": "failed",
                       "events": [{"phase": "call", "exception_type": "AssertionError"}]}]}
    exp = {"tests/test_api.py::test_a": {"status": "failed", "phase": "call", "exception_type": "AssertionError",
                                         "message_contains": ["x"]},
           "tests/test_api.py::test_b": {"status": "failed", "phase": "call", "exception_type": "AssertionError",
                                         "message_contains": ["x"]}}
    r = I.check_failure_events(c, exp)
    assert r["tests/test_api.py::test_a"]["as_expected"] and not r["tests/test_api.py::test_b"]["as_expected"]


def test_run_dir_names_do_not_reveal_stage():
    # collect 의 run_id 는 실행 디렉터리 이름이므로 단계·결함 표식이 없어야 한다
    names = list(I.RUN_DIRS.values())
    assert len(set(names)) == 3
    for n in names:
        assert not re.search(r"defect|inject|mutat|ground|baseline|restor|base|fault|bug", n, re.I)
