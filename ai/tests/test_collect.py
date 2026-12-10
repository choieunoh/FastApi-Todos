"""ai.collect 단위 테스트 — tmp_path 에 만든 합성 실행 폴더만 쓴다(Phase 1 아티팩트·DB·브라우저 없음)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

from ai import collect as C
from ai.redact import MARK, RedactionError

REPO = Path(__file__).resolve().parents[2]
SECRET = "SyntheticS3cretValue123"


# ---------- 합성 실행 폴더 ----------

def tc_xml(classname: str, name: str, body: str = "", time: str | None = "0.5") -> str:
    t = f' time="{time}"' if time is not None else ""
    return f'<testcase classname="{classname}" name="{name}"{t}>{body}</testcase>'


def failure(message: str, trace: str, tag: str = "failure") -> str:
    from xml.sax.saxutils import escape, quoteattr
    return f"<{tag} message={quoteattr(message)}>{escape(trace)}</{tag}>"


def suites(*cases: str, attrs: str | None = None) -> str:
    a = attrs if attrs is not None else f'name="pytest" tests="{len(cases)}" time="1.0" timestamp="2026-12-11T00:00:00"'
    return f'<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite {a}>{"".join(cases)}' \
           f"</testsuite></testsuites>"


def log_text(nodeid: str, phase: str, body: list[str], label: str = "srv-stdout") -> str:
    return "\n".join([f"# test: {nodeid}", f"# failed phase: {phase}",
                      f"# source: {label} (stdout.log) bytes 0..10", *body]) + "\n"


def make_run(tmp_path: Path, xml: str, logs: dict | None = None, pw: dict | None = None) -> Path:
    run = tmp_path / "runs" / "07-synthetic"
    (run / "junit").mkdir(parents=True)
    (run / "junit" / "results.xml").write_text(xml, encoding="utf-8")
    for d, files in (logs or {}).items():
        (run / "logs" / d).mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (run / "logs" / d / name).write_text(text, encoding="utf-8")
    for d, files in (pw or {}).items():
        (run / "playwright" / d).mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (run / "playwright" / d / name).write_bytes(data)
    return run


def run_cli(run: Path, out: Path, capsys, *extra: str) -> tuple[int, dict | None, str, str]:
    code = C.main(["--run-dir", str(run), "--output", str(out), *extra])
    captured = capsys.readouterr()
    doc = json.loads(out.read_text(encoding="utf-8")) if code == 0 else None
    return code, doc, captured.out, captured.err


def trace_ending(path: str, line: int, exc: str, extra: str = "") -> str:
    return f"def test():\n>       assert x\nE       {exc}: {extra}\n\n{path}:{line}: {exc}"


UI = "tests/test_probe.py::test_ui[chromium]"


# ---------- JUnit 파싱 ----------

def test_parses_failure_error_skip_and_pass(tmp_path, capsys):
    xml = suites(
        tc_xml("tests.test_probe", "test_ok"),
        tc_xml("tests.test_probe", "test_assert", failure("AssertionError: 의도한 프로브 실패\nassert 1 == 2",
                                                            trace_ending(r"tests\test_probe.py", 29, "AssertionError"))),
        tc_xml("tests.test_probe", "test_setup", failure('failed on setup with "RuntimeError: 의도한 setup 실패"',
                                                           trace_ending(r"tests\test_probe.py", 46, "RuntimeError"),
                                                           tag="error"), time="0.097"),
        tc_xml("tests.test_probe", "test_skip", '<skipped message="skip" />'),
    )
    code, doc, out, err = run_cli(make_run(tmp_path, xml), tmp_path / "out" / "c.json", capsys)
    assert code == 0 and err == "" and "ai.collect: ok" in out
    s = doc["summary"]
    assert (s["tests"], s["passed"], s["failures"], s["errors"], s["skipped"], s["failing_testcases"]) == (4, 1, 1, 1, 1, 2)
    assert sorted(s["junit_attributes"]["missing"]) == ["errors", "failures", "skipped"]
    f1, f2 = doc["failures"]
    assert [f1["status"], f2["status"]] == ["failed", "error"]
    e1, e2 = f1["events"][0], f2["events"][0]
    assert (e1["kind"], e1["phase"], e1["phase_source"], e1["exception_type"]) == \
        ("failure", "call", "junit_failure_element", "AssertionError")
    assert (e2["kind"], e2["phase"], e2["exception_type"]) == ("error", "setup", "RuntimeError")
    assert e1["location"] == {"file": "tests/test_probe.py", "line": 29, "exception": "AssertionError"}
    assert "의도한 프로브 실패" in e1["message"] and f2["time_s"] == 0.097
    assert f1["nodeid"] == "tests/test_probe.py::test_assert" and f1["nodeid_source"] == "derived_from_junit"
    assert "test_ok" not in json.dumps(doc["failures"])                      # 통과 테스트 상세 없음
    assert doc["schema_version"] == C.SCHEMA_VERSION and doc["run_id"] == "07-synthetic"


def test_no_failures(tmp_path, capsys):
    code, doc, _, _ = run_cli(make_run(tmp_path, suites(tc_xml("tests.t", "a"), tc_xml("tests.t", "b"))),
                              tmp_path / "o.json", capsys)
    assert code == 0 and doc["failures"] == [] and doc["summary"]["passed"] == 2 and doc["warnings"] == []


def test_failure_and_teardown_error_in_one_testcase(tmp_path, capsys):
    body = failure("AssertionError: a", trace_ending("tests/t.py", 3, "AssertionError")) + \
        failure('failed on teardown with "ValueError: b"', trace_ending("tests/t.py", 9, "ValueError"), tag="error")
    code, doc, _, _ = run_cli(make_run(tmp_path, suites(tc_xml("tests.t", "a", body))), tmp_path / "o.json", capsys)
    s = doc["summary"]
    assert code == 0 and (s["failures"], s["errors"], s["failing_testcases"]) == (1, 1, 1)
    assert [e["phase"] for e in doc["failures"][0]["events"]] == ["call", "teardown"]
    assert doc["failures"][0]["status"] == "error"


def test_multiple_suites_root_testsuite_and_missing_attrs(tmp_path, capsys):
    xml = ('<testsuites><testsuite name="a" tests="1" failures="1" errors="0" skipped="0">'
           + tc_xml("tests.t", "x", "<failure>no message attr</failure>", time=None)
           + '</testsuite><testsuite name="b">' + tc_xml("tests.u", "y") + "</testsuite></testsuites>")
    code, doc, _, _ = run_cli(make_run(tmp_path, xml), tmp_path / "o.json", capsys)
    assert code == 0 and doc["summary"]["tests"] == 2 and len(doc["source"]["suites"]) == 2
    ev = doc["failures"][0]["events"][0]
    assert ev["message"] == "" and ev["exception_type"] == "unknown" and ev["location"] is None
    assert doc["failures"][0]["time_s"] is None
    single = '<testsuite name="s" tests="1">' + tc_xml("tests.t", "z") + "</testsuite>"
    code, doc, _, _ = run_cli(make_run(tmp_path / "2", single), tmp_path / "o2.json", capsys)
    assert code == 0 and doc["summary"]["tests"] == 1


@pytest.mark.parametrize("xml, code_name", [
    (f"<testsuites><testsuite><testcase name='password={SECRET}'", "junit_parse_error"),
    ('<?xml version="1.0"?><!DOCTYPE t [<!ENTITY x "y">]><testsuites>&x;</testsuites>', "junit_dtd_not_allowed"),
    ("<other/>", "junit_unknown_root"),
])
def test_bad_xml_exit_2_without_content_or_output(tmp_path, capsys, xml, code_name):
    out = tmp_path / "o.json"
    code, _, stdout, err = run_cli(make_run(tmp_path, xml), out, capsys)
    assert code == C.EXIT_INPUT and code_name in err and SECRET not in err + stdout and not out.exists()


def test_missing_inputs_and_xml_size_limit(tmp_path, capsys):
    assert run_cli(tmp_path / "nope", tmp_path / "o.json", capsys)[0] == C.EXIT_INPUT
    run = make_run(tmp_path, suites(tc_xml("tests.t", "a")))
    (run / "junit" / "results.xml").unlink()
    code, _, _, err = run_cli(run, tmp_path / "o.json", capsys)
    assert code == C.EXIT_INPUT and "junit_not_found" in err
    run2 = make_run(tmp_path / "b", suites(*[tc_xml("tests.t", f"t{i}") for i in range(20)]))
    code, _, _, err = run_cli(run2, tmp_path / "o.json", capsys, "--max-xml-bytes", "200")
    assert code == C.EXIT_INPUT and "junit_too_large" in err


# ---------- 이름 규칙: Phase 1 실제 구현과 같아야 한다 ----------

NODEIDS = [UI, "tests/test_ui.py::test_b5_edit_form_prefilled", "tests/test_m.py::TestK::test_x[a-b]",
           "tests/test_m.py::test_q[it's,1,2]", "tests/test_m.py::test_long[" + "x" * 300 + "]",
           "tests/test_m.py::test_k[한글]"]


@pytest.mark.parametrize("nodeid", NODEIDS)
def test_log_dir_name_matches_server_logs(nodeid):
    spec = importlib.util.spec_from_file_location("phase1_server_logs", REPO / "fastapi-app" / "tests" / "server_logs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert C.server_log_dir_name(nodeid) == module.safe_name(nodeid)


@pytest.mark.parametrize("nodeid", NODEIDS)
def test_playwright_dir_name_matches_pytest_playwright(nodeid):
    slugify = pytest.importorskip("slugify").slugify
    truncate = pytest.importorskip("pytest_playwright.pytest_playwright")._truncate_file_name
    ours = C.playwright_dir_name(nodeid)
    if not nodeid.isascii():
        assert ours is None                                            # 음역 규칙을 재현하지 않는다 → 매핑 안 함
    else:
        assert ours == truncate(slugify(nodeid))


def test_nodeid_candidates_reverse_junit_mangling():
    assert C.nodeid_candidates("tests.test_m.TestK", "test_x[a.b]") == [
        "tests/test_m/TestK.py::test_x[a.b]", "tests/test_m.py::TestK::test_x[a.b]", "tests.py::test_m::TestK::test_x[a.b]"]
    assert C.nodeid_candidates("", "t") == ["t"] and C.nodeid_candidates("a", "") == []


# ---------- 매핑 ----------

def ui_run(tmp_path, extra_logs=None, extra_pw=None, body=None):
    xml = suites(tc_xml("tests.test_probe", "test_ui[chromium]", failure(
        "AssertionError: Locator expected to be visible", trace_ending(r"tests\test_probe.py", 36, "AssertionError"))))
    logs = {C.server_log_dir_name(UI): {"srv-stdout.log": log_text(UI, "call", body or [
        'ACCESS pid=7 127.0.0.1 - "GET / HTTP/1.1" 200 0.003s', '127.0.0.1 - "GET / HTTP/1.1" 200 0.003s'])}}
    pw = {C.playwright_dir_name(UI): {"test-failed-1.png": b"\x89PNG fake", "trace.zip": b"PK fake TRACE_MARKER_ZIP"}}
    logs.update(extra_logs or {})
    pw.update(extra_pw or {})
    return make_run(tmp_path, xml, logs, pw)


def test_maps_logs_screenshot_and_trace_metadata_only(tmp_path, capsys):
    run = ui_run(tmp_path, extra_pw={C.playwright_dir_name(UI) + "-retry1": {"trace.zip": b"PK"}})
    code, doc, _, _ = run_cli(run, tmp_path / "o.json", capsys)
    f = doc["failures"][0]
    logs, pw = f["artifacts"]["server_logs"], f["artifacts"]["playwright"]
    assert code == 0 and f["nodeid"] == UI and f["nodeid_source"] == "artifact_header"
    assert logs["status"] == "mapped" and logs["sources"][0]["header_phase"] == "call"
    assert logs["sources"][0]["path"] == f"logs/{C.server_log_dir_name(UI)}/srv-stdout.log"
    assert pw["status"] == "mapped" and pw["screenshots"] == [
        {"path": f"playwright/{C.playwright_dir_name(UI)}/test-failed-1.png", "bytes": len(b"\x89PNG fake")}]
    assert len(pw["traces"]) == 1 and pw["retry_dirs"] == [f"playwright/{C.playwright_dir_name(UI)}-retry1"]
    text = json.dumps(doc, ensure_ascii=False)
    assert "TRACE_MARKER_ZIP" not in text and "PNG fake" not in text            # 원본 내용은 넣지 않는다
    assert doc["artifact_mapping"]["server_logs"] == {"mapped": 1, "unmatched_dirs": 0}


def test_class_based_test_maps_by_header(tmp_path, capsys):
    nid = "tests/test_m.py::TestK::test_x"
    xml = suites(tc_xml("tests.test_m.TestK", "test_x", failure("AssertionError: a", "x")))
    run = make_run(tmp_path, xml, {C.server_log_dir_name(nid): {"s.log": log_text(nid, "call", ["line"])}})
    code, doc, _, _ = run_cli(run, tmp_path / "o.json", capsys)
    assert code == 0 and doc["failures"][0]["artifacts"]["server_logs"]["status"] == "mapped"


def test_duplicate_testcase_is_not_linked(tmp_path, capsys):
    case = tc_xml("tests.test_probe", "test_ui[chromium]", failure("AssertionError: a", "x"))
    logs = {C.server_log_dir_name(UI): {"s.log": log_text(UI, "call", ["SECRET_LINE_DUP"])}}
    code, doc, _, _ = run_cli(make_run(tmp_path, suites(case, case), logs), tmp_path / "o.json", capsys)
    assert code == 0 and all(f["artifacts"]["server_logs"]["status"] == "ambiguous" for f in doc["failures"])
    assert "SECRET_LINE_DUP" not in json.dumps(doc)


def test_header_mismatch_is_conflict(tmp_path, capsys):
    xml = suites(tc_xml("tests.test_probe", "test_ui[chromium]", failure("AssertionError: a", "x")))
    other = "tests/test_probe.py::test_ui-chromium"                    # 같은 폴더 이름, 다른 nodeid
    logs = {C.server_log_dir_name(UI): {"s.log": log_text(other, "call", ["OTHER_TEST_LINE"])}}
    code, doc, _, _ = run_cli(make_run(tmp_path, xml, logs), tmp_path / "o.json", capsys)
    assert code == 0 and doc["failures"][0]["artifacts"]["server_logs"]["status"] == "conflict"
    assert "OTHER_TEST_LINE" not in json.dumps(doc) and any(w["code"] == "log_header_mismatch" for w in doc["warnings"])


def test_playwright_name_collision_is_ambiguous(tmp_path, capsys):
    a, b = "test_a[x-y]", "test_a[x_y]"                                # slug 가 같다
    xml = suites(*[tc_xml("tests.t", n, failure("AssertionError: a", "x")) for n in (a, b)])
    pw = {C.playwright_dir_name(f"tests/t.py::{a}"): {"trace.zip": b"PK"}}
    code, doc, _, _ = run_cli(make_run(tmp_path, xml, pw=pw), tmp_path / "o.json", capsys)
    assert code == 0 and [f["artifacts"]["playwright"]["status"] for f in doc["failures"]] == ["ambiguous"] * 2


def test_missing_artifacts_and_unmatched_dirs(tmp_path, capsys):
    xml = suites(tc_xml("tests.t", "test_plain", failure("AssertionError: a", "x")))
    run = make_run(tmp_path, xml, {"tests-other.py-test_z": {"s.log": log_text("tests/other.py::test_z", "call", [])}},
                   {"tests-other-py-test-z": {"trace.zip": b"PK"}})
    code, doc, _, _ = run_cli(run, tmp_path / "o.json", capsys)
    arts = doc["failures"][0]["artifacts"]
    assert code == 0 and arts["server_logs"]["status"] == "not_found" and arts["playwright"]["status"] == "not_found"
    assert {w["code"] for w in doc["warnings"]} >= {"unmatched_log_dirs", "unmatched_playwright_dirs"}


# ---------- 중복 로그 ----------

def test_dedupe_only_exact_adjacent_access_pairs():
    raw = '127.0.0.1 - "GET /todos HTTP/1.1" 401 0.003s'
    pair = [f"ACCESS pid=7 {raw}", raw]
    assert C.dedupe_access_lines(pair) == ([pair[0]], 1)
    assert C.dedupe_access_lines(pair + pair) == ([pair[0], pair[0]], 2)          # 실제 두 번의 요청은 둘 다 남는다
    assert C.dedupe_access_lines([raw, raw]) == ([raw, raw], 0)                     # JSON 서버(원문만)는 그대로
    other = '127.0.0.1 - "GET /todos HTTP/1.1" 401 0.004s'
    assert C.dedupe_access_lines([pair[0], other]) == ([pair[0], other], 0)         # 다른 줄이면 그대로
    assert C.dedupe_access_lines(["ACCESS pid=7 hello", "hello"]) == (["ACCESS pid=7 hello", "hello"], 0)


def test_dedupe_applied_in_document(tmp_path, capsys):
    body = ['ACCESS pid=7 127.0.0.1 - "GET / HTTP/1.1" 200 0.003s', '127.0.0.1 - "GET / HTTP/1.1" 200 0.003s',
            'ACCESS pid=7 127.0.0.1 - "GET /todos HTTP/1.1" 200 0.002s', '127.0.0.1 - "GET /todos HTTP/1.1" 200 0.002s']
    code, doc, _, _ = run_cli(ui_run(tmp_path, body=body), tmp_path / "o.json", capsys)
    src = doc["failures"][0]["artifacts"]["server_logs"]["sources"][0]
    assert code == 0 and src["duplicate_lines_removed"] == 2 and src["lines"] == 2
    assert doc["size"]["duplicate_log_lines_removed"] == 2 and src["content"].count("ACCESS pid=") == 2


# ---------- 크기 제한 ----------

def test_truncation_keeps_message_head_and_last_location(tmp_path, capsys):
    trace = "\n".join(f"line {i} filler text" for i in range(400)) + "\n" + "tests/t.py:77: AssertionError"
    xml = suites(tc_xml("tests.t", "a", failure("AssertionError: " + "m" * 100, trace)))
    code, doc, _, _ = run_cli(make_run(tmp_path, xml), tmp_path / "o.json", capsys,
                              "--max-trace-chars", "500", "--max-message-chars", "40")
    ev = doc["failures"][0]["events"][0]
    assert code == 0 and ev["trace_truncated"] and ev["message_truncated"]
    assert ev["trace"].endswith("tests/t.py:77: AssertionError") and ev["location"]["line"] == 77
    assert ev["message"].startswith("AssertionError: mmm") and "[truncated" in ev["message"]
    assert doc["truncation"]["applied"] and doc["truncation"]["fields_truncated"] == 2


def test_max_failures_and_output_limit(tmp_path, capsys):
    cases = [tc_xml("tests.t", f"t{i}", failure("AssertionError: a", "x" * 3000)) for i in range(3)]
    run = make_run(tmp_path, suites(*cases))
    code, doc, _, _ = run_cli(run, tmp_path / "a.json", capsys, "--max-failures", "2")
    assert code == 0 and len(doc["failures"]) == 2 and doc["truncation"]["failures_omitted"] == 1
    code, doc, _, _ = run_cli(run, tmp_path / "b.json", capsys, "--max-output-bytes", "9000")
    size = (tmp_path / "b.json").stat().st_size
    assert code == 0 and size <= 9000 and doc["truncation"]["output_limit_applied"]
    assert doc["size"]["output_bytes"] == size and len(doc["failures"]) < 3
    code, _, _, err = run_cli(run, tmp_path / "c.json", capsys, "--max-output-bytes", "500")
    assert code == C.EXIT_SIZE and "output_too_large" in err and not (tmp_path / "c.json").exists()


# ---------- 경로·파일 안전 ----------

def test_symlink_to_outside_is_not_read(tmp_path, capsys):
    outside = tmp_path / "outside.log"
    outside.write_text(log_text(UI, "call", [f"OUTSIDE {SECRET}"]), encoding="utf-8")
    run = ui_run(tmp_path)
    link_dir = run / "logs" / "linked"
    link_dir.mkdir()
    try:
        os.symlink(outside, link_dir / "x.log")
        os.symlink(tmp_path, run / "logs" / "dirlink", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("이 환경에서는 심볼릭 링크를 만들 수 없다")
    code, doc, _, _ = run_cli(run, tmp_path / "o.json", capsys)
    assert code == 0 and "OUTSIDE" not in json.dumps(doc) and SECRET not in json.dumps(doc)
    assert any(w["code"] == "skipped_links_or_unreadable" for w in doc["warnings"])


def test_output_path_rules(tmp_path, capsys):
    run = ui_run(tmp_path)
    code, _, _, err = run_cli(run, run / "inside.json", capsys)
    assert code == C.EXIT_OUTPUT and "output_inside_run_dir" in err and not (run / "inside.json").exists()
    out = tmp_path / "o.json"
    out.write_text("keep", encoding="utf-8")
    code, _, _, err = run_cli(run, out, capsys)
    assert code == C.EXIT_OUTPUT and "output_exists" in err and out.read_text(encoding="utf-8") == "keep"
    code, doc, _, _ = run_cli(run, out, capsys, "--overwrite")
    assert code == 0 and doc["schema_version"] == C.SCHEMA_VERSION


def test_inputs_are_not_modified(tmp_path, capsys):
    run = ui_run(tmp_path)

    def digest() -> dict:
        return {p.relative_to(run).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(run.rglob("*")) if p.is_file()}
    before = digest()
    assert run_cli(run, tmp_path / "o.json", capsys)[0] == 0
    assert digest() == before


# ---------- 마스킹 ----------

def test_no_synthetic_secret_or_absolute_path_in_output(tmp_path, capsys):
    nid = f"tests/t.py::test_s[token={SECRET}]"
    trace = (f"headers = {{'Authorization': 'Bearer {SECRET}', 'Cookie': 'todo_session={SECRET}'}}\n"
             f"url = postgresql://todo_app:{SECRET}@db:5432/x\nfile {tmp_path}{os.sep}x.py\n"
             f"tests/t.py:5: AssertionError")
    xml = suites(tc_xml("tests.t", f"test_s[token={SECRET}]",
                          failure(f"AssertionError: password={SECRET} X-CSRF-Token: {SECRET}", trace)))
    logs = {C.server_log_dir_name(nid): {"s.log": log_text(nid, "call", [f"Set-Cookie: todo_session={SECRET}",
                                                                          f"GET /x?csrf_token={SECRET} 403"])}}
    out = tmp_path / "o.json"
    code, doc, stdout, err = run_cli(make_run(tmp_path, xml, logs), out, capsys)
    text = out.read_text(encoding="utf-8")
    assert code == 0 and SECRET not in text and SECRET not in stdout + err
    assert str(tmp_path) not in text and str(tmp_path).replace("\\", "/") not in text
    assert doc["redaction"]["total"] >= 7 and MARK in text
    logs_view = doc["failures"][0]["artifacts"]["server_logs"]
    assert logs_view["status"] == "mapped" and "[REDACTED_DIR]" in logs_view["dir"]
    assert "403" in logs_view["sources"][0]["content"]                     # 분석 정보는 남는다


def test_redaction_failure_does_not_emit_original(tmp_path, capsys, monkeypatch):
    def boom(text, stats=None):
        raise RedactionError("redaction failed (ValueError)")
    monkeypatch.setattr(C, "redact_text", boom)
    xml = suites(tc_xml("tests.t", "a", failure(f"AssertionError: {SECRET}", f"trace {SECRET}")))
    out = tmp_path / "o.json"
    code, doc, _, _ = run_cli(make_run(tmp_path, xml), out, capsys)
    text = out.read_text(encoding="utf-8")
    assert code == 0 and SECRET not in text and C.REDACTION_FAILED in text and doc["redaction"]["failed_fields"] > 0


# ---------- XML 입력 보안 (UTF-16 DTD 우회 수정 회귀) ----------

def xml_run(tmp_path: Path, data: bytes) -> Path:
    run = make_run(tmp_path, "<testsuites/>")
    (run / "junit" / "results.xml").write_bytes(data)
    return run


_GOOD = suites(tc_xml("tests.t", "a", failure("AssertionError: 한국어 메시지 — 값이 다릅니다", "tests/t.py:3: AssertionError")))


@pytest.mark.parametrize("data", [
    _GOOD.encode("utf-8"),
    b"\xef\xbb\xbf" + _GOOD.encode("utf-8"),
    _GOOD.replace('encoding="utf-8"', 'encoding="UTF-8"').encode("utf-8"),
], ids=["utf8", "utf8-bom", "utf8-upper-decl"])
def test_xml_utf8_accepted_with_korean(tmp_path, capsys, data):
    code, doc, _, _ = run_cli(xml_run(tmp_path, data), tmp_path / "o.json", capsys)
    assert code == 0 and doc["summary"]["failures"] == 1
    assert "한국어 메시지" in doc["failures"][0]["events"][0]["message"]


_DTD_DOC = f'<?xml version="1.0" encoding="{{enc}}"?><!DOCTYPE t [<!ENTITY a "EXPANDED">]>' \
           f'<testsuites><testsuite name="&a;">{SECRET}</testsuite></testsuites>'


@pytest.mark.parametrize("data, code_name", [
    (b'<?xml version="1.0"?><!DOCTYPE testsuites><testsuites/>', "junit_dtd_not_allowed"),
    (b'<!DOCTYPE t [<!ENTITY a "b">]><testsuites name="&a;"/>', "junit_dtd_not_allowed"),
    (b'<!DOCTYPE t [<!ENTITY x SYSTEM "file:///synthetic/not-real.txt">]><testsuites>&x;</testsuites>',
     "junit_dtd_not_allowed"),
    (b'<!DOCTYPE t [<!ENTITY % p SYSTEM "http://synthetic.invalid/p.dtd"> %p;]><testsuites/>',
     "junit_dtd_not_allowed"),
    (_DTD_DOC.format(enc="UTF-16").encode("utf-16-le").join([b"\xff\xfe", b""]), "junit_encoding_not_allowed"),
    (_DTD_DOC.format(enc="UTF-16").encode("utf-16-be").join([b"\xfe\xff", b""]), "junit_encoding_not_allowed"),
    (_DTD_DOC.format(enc="UTF-16").encode("utf-16-le"), "junit_encoding_not_allowed"),       # BOM 없음
    (_DTD_DOC.format(enc="UTF-16").encode("utf-16-be"), "junit_encoding_not_allowed"),       # BOM 없음
    (_DTD_DOC.format(enc="UTF-32").encode("utf-32"), "junit_encoding_not_allowed"),
    (b"<testsuites>\x00</testsuites>", "junit_encoding_not_allowed"),
    (b'<testsuites name="\xc3\x28"/>', "junit_encoding_invalid"),
    (b'<?xml version="1.0" encoding="ISO-8859-1"?><testsuites/>', "junit_encoding_not_allowed"),
    (b'<?xml version="1.0" encoding="UTF-16"?><testsuites/>', "junit_encoding_not_allowed"),
    (b"<testsuites><testsuite></testsuites>", "junit_parse_error"),
], ids=["utf8-doctype", "utf8-internal-entity", "external-entity", "parameter-entity", "utf16le-bom-dtd",
        "utf16be-bom-dtd", "utf16le-no-bom", "utf16be-no-bom", "utf32", "nul-byte", "bad-utf8",
        "decl-latin1", "decl-utf16-in-utf8", "malformed"])
def test_xml_rejected_exit_2_before_elementtree(tmp_path, capsys, monkeypatch, data, code_name):
    calls = []
    real = C.ET.fromstring
    monkeypatch.setattr(C.ET, "fromstring", lambda d, *a, **k: calls.append(1) or real(d, *a, **k))
    out = tmp_path / "o.json"
    code, _, stdout, err = run_cli(xml_run(tmp_path, data), out, capsys)
    assert code == C.EXIT_INPUT and code_name in err and not out.exists()
    assert SECRET not in err + stdout and "EXPANDED" not in err + stdout and "<" not in err
    assert calls == []                                        # 검증을 통과하기 전에는 ElementTree 파싱 없음


def test_xml_parser_level_rejects_doctype_even_if_prefilter_misses(monkeypatch):
    import re as _re
    monkeypatch.setattr(C, "_DTD", _re.compile(rb"(?!x)x"))   # 사전 정규식 무력화
    for doc in (b'<!DOCTYPE t [<!ENTITY a "b">]><testsuites name="&a;"/>',
                b'<!DOCTYPE t SYSTEM "file:///synthetic/none.dtd"><testsuites/>'):
        with pytest.raises(C.CollectorError) as ei:
            C.parse_junit(doc)
        assert ei.value.code == "junit_dtd_not_allowed" and ei.value.exit_code == C.EXIT_INPUT


def test_unrelated_internal_value_error_is_not_input_error(tmp_path, capsys, monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("synthetic internal")
    monkeypatch.setattr(C, "dedupe_access_lines", boom)
    code, _, _, err = run_cli(ui_run(tmp_path), tmp_path / "o.json", capsys)
    assert code == C.EXIT_INTERNAL and "synthetic internal" not in err


# ---------- 합성 아티팩트 통합 (마스킹·locator·반복 요청) ----------

PW = "SynthPassw0rdValue7731"
API_KEY = "sk-ant-SyntheticApiKey0123456789"
SESSION = "SynthSessionTok3nValue5529"
CSRF = "SynthCsrfTok3nValue8814"
HOME_USER = "synthhomeuser"
SECRETS = (PW, API_KEY, SESSION, CSRF, HOME_USER)
SETUP = "tests/test_probe.py::test_setup"
LOCATOR = 'get_by_test_id("todo-item")'


def synthetic_run(tmp_path: Path) -> Path:
    msg = (f"AssertionError: Locator expected to be visible\nActual value: hidden\nCall log:\n"
           f"  - waiting for {LOCATOR}\n  - login password={PW}")
    trace = (f"C:\\Users\\{HOME_USER}\\proj\\tests\\test_probe.py:36: in test_ui\n"
             f"    api_key = '{API_KEY}'\nE   AssertionError: Locator expected to be visible\n"
             f"tests\\test_probe.py:36: AssertionError")
    xml = suites(
        tc_xml("tests.test_probe", "test_ui[chromium]", failure(msg, trace)),
        tc_xml("tests.test_probe", "test_setup", failure('failed on setup with "RuntimeError: synthetic setup failure"',
                                                         "tests/test_probe.py:46: RuntimeError", tag="error")))

    def pair(req: str) -> list[str]:
        return [f"ACCESS pid=7 {req}", req]
    r401 = '127.0.0.1 - "GET /todos HTTP/1.1" 401 0.002s'
    ui_body = (pair('127.0.0.1 - "GET / HTTP/1.1" 200 0.003s') + pair(r401) + pair(r401)   # /todos 실제 2회
               + [f"Cookie: todo_session={SESSION}", f"X-CSRF-Token: {CSRF}",
                  f'{{"username": "synthetic", "password": "{PW}"}}', f"Authorization: Bearer {API_KEY}"])
    setup_body = pair('127.0.0.1 - "GET /probe-setup-marker HTTP/1.1" 404 0.001s')
    logs = {C.server_log_dir_name(UI): {"srv-stdout.log": log_text(UI, "call", ui_body)},
            C.server_log_dir_name(SETUP): {"srv-stdout.log": log_text(SETUP, "setup", setup_body)}}
    pw = {C.playwright_dir_name(UI): {"test-failed-1.png": b"\x89PNG fake", "trace.zip": b"PK fake"}}
    return make_run(tmp_path, xml, logs, pw)


def tree_digest(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*"))
            if p.is_file()}


def assert_no_secret(text: str) -> None:
    for s in SECRETS:
        assert s not in text
        assert s[:10] not in text and s[-10:] not in text          # 잘린 조각도 없어야 한다


def test_synthetic_artifacts_masked_and_analysis_preserved(tmp_path, capsys):
    run = synthetic_run(tmp_path)
    before = tree_digest(run)
    out = tmp_path / "o.json"
    code, doc, stdout, err = run_cli(run, out, capsys)
    text = out.read_text(encoding="utf-8")
    assert code == 0 and tree_digest(run) == before
    assert_no_secret(text + stdout + err)
    assert doc["redaction"]["total"] > 0 and doc["redaction"]["failed_fields"] == 0
    f_ui, f_setup = doc["failures"]
    ev = f_ui["events"][0]
    assert (ev["kind"], ev["phase"], ev["exception_type"]) == ("failure", "call", "AssertionError")
    assert LOCATOR in ev["message"] and ev["location"]["line"] == 36
    es = f_setup["events"][0]
    assert (es["kind"], es["phase"], es["exception_type"]) == ("error", "setup", "RuntimeError")
    ui_src = f_ui["artifacts"]["server_logs"]["sources"][0]
    assert f_ui["artifacts"]["server_logs"]["status"] == "mapped" and f_ui["artifacts"]["playwright"]["status"] == "mapped"
    assert ui_src["duplicate_lines_removed"] == 3                    # 기록 중복만 제거
    assert ui_src["content"].count('"GET /todos HTTP/1.1" 401') == 2  # 실제 반복 2회는 보존
    assert '"GET / HTTP/1.1" 200' in ui_src["content"]
    st_src = f_setup["artifacts"]["server_logs"]["sources"][0]
    assert st_src["header_phase"] == "setup" and '"GET /probe-setup-marker HTTP/1.1" 404' in st_src["content"]
    assert st_src["duplicate_lines_removed"] == 1


@pytest.mark.parametrize("limit", [20, 33, 47, 61, 75, 90, 110, 140])
def test_synthetic_secrets_not_exposed_at_truncation_boundaries(tmp_path, capsys, limit):
    run = synthetic_run(tmp_path)
    out = tmp_path / "o.json"
    code, doc, stdout, err = run_cli(run, out, capsys, "--max-message-chars", str(limit),
                                     "--max-trace-chars", str(limit), "--max-log-chars", str(limit * 2))
    assert code == 0 and doc["truncation"]["applied"]
    assert_no_secret(out.read_text(encoding="utf-8") + stdout + err)


def test_synthetic_redaction_failure_emits_no_original(tmp_path, capsys, monkeypatch):
    def boom(text, stats=None):
        raise RedactionError("redaction failed (ValueError)")
    monkeypatch.setattr(C, "redact_text", boom)
    run = synthetic_run(tmp_path)
    out = tmp_path / "o.json"
    code, doc, stdout, err = run_cli(run, out, capsys)
    assert code == 0 and doc["redaction"]["failed_fields"] > 0
    assert_no_secret(out.read_text(encoding="utf-8") + stdout + err)
