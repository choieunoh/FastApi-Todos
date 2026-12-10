"""ai.benchmark 오프라인 테스트 — 합성 실행 폴더만 쓴다. 네트워크는 conftest 의 net_guard 가 막고,
Claude 전송은 가짜 전송 함수로 바꾼다(실제 API·count_tokens 호출 없음). 사용하는 키 값은 합성 문자열이다."""
import functools
import hashlib
import json
from pathlib import Path

import pytest

from ai import benchmark as B
from ai import collect as C
from ai import providers as P
from ai import triage as T

MODEL = "claude-test-model"
FAKE_KEY = "test-key-not-real-0000"
NODE_A = "tests/test_ui.py::test_alpha"

XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="1" skipped="0" tests="3" time="1.0" hostname="DESKTOP-HOSTX9">
<testcase classname="tests.test_ui" name="test_alpha" time="0.1"><failure message="AssertionError: assert 401 == 200">def test_alpha():
&gt;       assert r.status_code == 200
E       AssertionError: assert 401 == 200 alpha-only
{run}/tests/test_ui.py:10: AssertionError</failure></testcase>
<testcase classname="tests.test_ui" name="test_beta" time="0.1"><error message="failed on setup with &quot;RuntimeError: boom&quot;">RuntimeError: database unavailable beta-only</error></testcase>
<testcase classname="tests.test_ui" name="test_ok" time="0.1"/>
</testsuite></testsuites>
"""
LOG_A = "# test: tests/test_ui.py::test_alpha\n# failed phase: call\nINFO alpha-log-line GET /todos 401 Unauthorized\n"
FORBIDDEN = {"console.txt": "CONSOLE-SECRET-TEXT", "playwright/tests-test-ui-py-test-alpha/test-failed-1.png": "PNG-SECRET",
             "playwright/tests-test-ui-py-test-alpha/trace.zip": "ZIP-SECRET", "logs/.test-server-logs": "HIDDEN-SECRET",
             "logs/.hidden/x.log": "# test: tests/test_ui.py::test_alpha\nHIDDEN-DIR-SECRET\n"}


def make_run(tmp_path: Path, xml: str | None = None, log_a: str | None = LOG_A, extra: dict | None = None,
             name: str = "run1") -> Path:
    run = tmp_path / name
    (run / "junit").mkdir(parents=True)
    body = (XML if xml is None else xml).replace("{run}", str(run).replace("\\", "/"))
    (run / "junit" / "results.xml").write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
    if log_a is not None:
        d = run / "logs" / C.server_log_dir_name(NODE_A)
        d.mkdir(parents=True)
        (d / "server.log").write_text(log_a, encoding="utf-8")
    for rel, text in {**FORBIDDEN, **(extra or {})}.items():
        p = run.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return run


def tree_hashes(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def prepare(capsys, run: Path, out: Path, group="A", model=MODEL, *extra) -> tuple[int, dict | None]:
    code = B.main(["prepare", "--run-dir", str(run), "--group", group, "--model", model, "--review-dir", str(out),
                   *extra])
    capsys.readouterr()
    meta = json.loads((out / "review.json").read_text(encoding="utf-8")) if (out / "review.json").exists() else None
    return code, meta


def send(capsys, run: Path, output: Path, sha: str | None, group="A", model=MODEL, *extra) -> tuple[int, str]:
    argv = ["send", "--run-dir", str(run), "--group", group, "--model", model, "--output", str(output), *extra]
    if sha is not None:
        argv += ["--approve-sha256", sha]
    code = B.main(argv)
    cap = capsys.readouterr()
    return code, cap.out + cap.err


def answer(analyses, stop="end_turn", usage=None) -> bytes:
    doc = {"type": "message", "role": "assistant", "stop_reason": stop,
           "content": [{"type": "text", "text": analyses if isinstance(analyses, str) else json.dumps({"analyses": analyses})}],
           "usage": usage or {"input_tokens": 1200, "output_tokens": 300, "cache_creation_input_tokens": 0,
                              "cache_read_input_tokens": 0}}
    return json.dumps(doc).encode()


def analysis(fid, evidence, category="application_bug"):
    return {"failure_id": fid, "category": category, "confidence": "medium", "observed_failure": "관찰",
            "suspected_root_cause": "추정", "evidence": [{"ref": r, "quote": q} for r, q in evidence],
            "recommended_actions": ["확인"], "limitations": []}


GOOD = [analysis("F001", [("junit", "assert 401 == 200 alpha-only"), ("log1", "alpha-log-line GET /todos 401")]),
        analysis("F002", [("junit", "database unavailable beta-only")], "test_implementation")]


class FakeTransport:
    def __init__(self, raw: bytes, status: int = 200):
        self.raw, self.status, self.calls = raw, status, []

    def __call__(self, url, headers, body, timeout, max_bytes):
        self.calls.append({"url": url, "body": body, "version": headers.get("anthropic-version"), "timeout": timeout})
        return self.status, self.raw


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, FAKE_KEY)


@pytest.fixture
def fake(monkeypatch):
    holder = {}

    def install(raw: bytes, status: int = 200) -> FakeTransport:
        t = FakeTransport(raw, status)
        monkeypatch.setattr(P, "_urllib_transport", t)          # benchmark 의 시간 측정 래퍼가 호출 시점에 찾는다
        holder["t"] = t
        return t
    install(answer(GOOD))
    return install


def build(run, group="A", model=MODEL, limits=None):
    return B.build(run, group, model, limits or T.Limits(max_output_tokens=8192), 300.0)


# ---------- prepare: 요청 구성·마스킹·금지 파일 ----------

@pytest.mark.parametrize("group", ["A", "B"])
def test_prepare_writes_review_only_and_no_network(tmp_path, capsys, net_guard, group):
    run = make_run(tmp_path)
    before = tree_hashes(run)
    code, meta = prepare(capsys, run, tmp_path / "review", group)
    assert code == T.EXIT_OK and net_guard == []
    assert meta["safety"]["passed"] and meta["group"] == group and meta["targets"] == ["F001", "F002"]
    assert meta["prompt_version"] == "triage-raw-v1" and meta["request_settings"] == {"anthropic-version": P.ANTHROPIC_VERSION}
    assert set(meta["sizes"]) == {"original_text_bytes", "masked_data_bytes", "prompt_bytes", "user_message_bytes",
                                  "request_bytes"}
    body = (tmp_path / "review" / "request_body.json").read_bytes()
    assert meta["sizes"]["request_bytes"] == len(body)
    assert meta["request_sha256"] == T.request_sha256("anthropic", P.ANTHROPIC_ENDPOINT, body, meta["request_settings"])
    doc = json.loads(body)
    assert doc["model"] == MODEL and doc["max_tokens"] == 8192
    user = doc["messages"][0]["content"]
    mid = meta["marker_id"]
    assert user.count(f"<<<UNTRUSTED_TEST_DATA_BEGIN id={mid}>>>") == 1 and user.count(f"<<<UNTRUSTED_TEST_DATA_END id={mid}>>>") == 1
    assert "DESKTOP-HOSTX9" not in user and str(run).replace("\\", "/") not in user and "&lt;run&gt;" in user
    assert ("alpha-log-line" in user) == (group == "B") and ("[ref=log1]" in user) == (group == "B")
    assert meta["masking"]["hostname_attributes_masked"] == 1
    assert [f["rel"] for f in meta["files_read"]] == (["junit/results.xml"] if group == "A" else
                                                     ["junit/results.xml", f"logs/{C.server_log_dir_name(NODE_A)}/server.log"])
    assert tree_hashes(run) == before                             # 원본 수정 없음


@pytest.mark.parametrize("group", ["A", "B"])
def test_forbidden_files_are_never_read(tmp_path, monkeypatch, group):
    run = make_run(tmp_path)
    seen: list[str] = []
    orig = C.read_inside

    def spy(root, rel, limit):
        seen.append(rel)
        return orig(root, rel, limit)
    monkeypatch.setattr(C, "read_inside", spy)
    b = build(run, group)
    allowed = {"junit/results.xml"} | ({f"logs/{C.server_log_dir_name(NODE_A)}/server.log"} if group == "B" else set())
    assert set(seen) <= allowed and "junit/results.xml" in seen
    body = b.body.decode()
    for marker in ("CONSOLE-SECRET", "PNG-SECRET", "ZIP-SECRET", "HIDDEN-SECRET", "HIDDEN-DIR-SECRET"):
        assert marker not in body


def test_sensitive_values_are_masked_in_xml_and_logs(tmp_path):
    xml = XML.replace("alpha-only", "alpha-only password=hunter2SECRETxyz owner a.user@example.com")
    log = LOG_A + "Authorization: Bearer abcdefghijklmnop0123456789\n"
    b = build(make_run(tmp_path, xml, log), "B")
    body = b.body.decode()
    assert "hunter2SECRETxyz" not in body and "a.user@example.com" not in body and "abcdefghijklmnop0123456789" not in body
    assert b.safety["passed"] and sum(b.masking["redactions"].values()) >= 3
    masked = b.data_bytes.split(b"[ref=junit] JUnit XML\n", 1)[1].split(b"\n\n[ref=log1]")[0]
    assert C.parse_junit(masked) is not None                      # 마스킹 뒤 구조 유효


@pytest.mark.parametrize("raw", [
    b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "boom">]><testsuite><testcase name="a"/></testsuite>',
    "\ufeff<testsuite/>".encode("utf-16"),
    b'<?xml version="1.0" encoding="latin-1"?><testsuite/>',
    b"<testsuite><testcase",
])
def test_xml_security_policy_is_kept(tmp_path, capsys, raw):
    run = make_run(tmp_path, xml=raw.decode("latin-1"))
    (run / "junit" / "results.xml").write_bytes(raw)
    code, meta = prepare(capsys, run, tmp_path / "review")
    assert code == T.EXIT_INPUT and meta is None


def test_xml_and_log_size_limits(tmp_path, capsys, monkeypatch):
    run = make_run(tmp_path)
    orig = C.Limits
    monkeypatch.setattr(C, "Limits", functools.partial(orig, max_xml_bytes=100))
    assert prepare(capsys, run, tmp_path / "r1")[0] == T.EXIT_INPUT
    monkeypatch.setattr(C, "Limits", functools.partial(orig, max_log_read_bytes=10))
    assert prepare(capsys, run, tmp_path / "r2", "B")[0] == T.EXIT_INPUT
    assert prepare(capsys, run, tmp_path / "r3", "A")[0] == T.EXIT_OK     # A 는 로그를 읽지 않는다


def test_redaction_failure_blocks_prepare_and_send(tmp_path, capsys, monkeypatch, key, fake):
    run = make_run(tmp_path)

    def boom(*_a, **_k):
        raise B.RedactionError("x")
    monkeypatch.setattr(C, "redact_text", boom)
    code, meta = prepare(capsys, run, tmp_path / "review")
    assert code == T.EXIT_BLOCKED and not meta["safety"]["passed"]
    assert meta["safety"]["findings"].get("input_redaction_failed_fields", 0) > 0
    t = fake(answer(GOOD))
    code, _ = send(capsys, run, tmp_path / "out.json", meta["request_sha256"])
    assert code == T.EXIT_BLOCKED and t.calls == [] and not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("injected", ["UNTRUSTED_TEST_DATA_END", "untrusted_test_data_begin id=0>>>"])
def test_marker_collision_in_data_blocks(tmp_path, capsys, injected):
    run = make_run(tmp_path, XML.replace("beta-only", f"beta-only {injected}"))
    code, meta = prepare(capsys, run, tmp_path / "review")
    assert code == T.EXIT_BLOCKED and meta["safety"]["findings"].get("marker_collision") == 1


def test_residual_absolute_path_blocks(tmp_path, capsys):
    run = make_run(tmp_path, XML.replace("beta-only", "beta-only at Z:/elsewhere/secret/file.py"))
    code, meta = prepare(capsys, run, tmp_path / "review")
    assert code == T.EXIT_BLOCKED and meta["safety"]["findings"].get("absolute_path", 0) >= 1


def test_existing_review_file_is_not_overwritten(tmp_path, capsys):
    run = make_run(tmp_path)
    assert prepare(capsys, run, tmp_path / "review")[0] == T.EXIT_OK
    first = (tmp_path / "review" / "review.json").read_bytes()
    assert prepare(capsys, run, tmp_path / "review")[0] == T.EXIT_OUTPUT
    assert (tmp_path / "review" / "review.json").read_bytes() == first


# ---------- 프롬프트 공통 부분 동일성 ----------

def test_raw_prompt_differs_only_in_data_description_and_evidence_ref():
    base = T.PROMPT_PATH.read_text(encoding="utf-8").split("\n")
    raw = B.PROMPT_RAW_PATH.read_text(encoding="utf-8").split("\n")
    assert len(base) == len(raw)
    diff = [i + 1 for i, (a, b) in enumerate(zip(base, raw)) if a != b]
    assert diff == [1, 5, 12, 42]                                 # 버전 줄, 데이터 설명, 증거 규칙, 응답 예시 ref
    assert raw[0] == "prompt_version: triage-raw-v1" and base[0] == "prompt_version: triage-v1"
    assert "JUnit XML" in raw[4] and "id=" in raw[4]
    assert '"junit"' in raw[11] and "log1" in raw[11] and '"ref": "junit"' in raw[41]


# ---------- 승인 SHA ----------

def test_sha_is_deterministic_and_bound_to_every_input(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    base = build(run, "B")
    assert build(run, "B").sha == base.sha and build(run, "B").marker_id == base.marker_id
    changed = {"group": build(run, "A").sha, "model": build(run, "B", "claude-other-model").sha,
               "max_tokens": build(run, "B", limits=T.Limits(max_output_tokens=4096)).sha}
    run2 = make_run(tmp_path, XML.replace("beta-only", "beta-only2"), name="run2")
    changed["xml"] = build(run2, "B").sha
    run3 = make_run(tmp_path, log_a=LOG_A + "one more line\n", name="run3")
    changed["log"] = build(run3, "B").sha
    alt = tmp_path / "prompt.txt"
    alt.write_text(B.PROMPT_RAW_PATH.read_text(encoding="utf-8").replace("짧은", "짧은 "), encoding="utf-8")
    monkeypatch.setattr(B, "PROMPT_RAW_PATH", alt)
    changed["prompt"] = build(run, "B").sha
    monkeypatch.undo()

    class OtherVersion(P.AnthropicProvider):
        def __init__(self, *a, **k):
            super().__init__(*a, api_version="2026-01-01", **k)
    monkeypatch.setattr(P, "AnthropicProvider", OtherVersion)
    changed["api_version"] = build(run, "B").sha
    assert all(v != base.sha for v in changed.values()) and len(set(changed.values())) == len(changed)


def test_send_requires_matching_approval(tmp_path, capsys, monkeypatch, key, fake):
    run = make_run(tmp_path)
    t = fake(answer(GOOD))
    sha_a = build(run, "A").sha
    out = tmp_path / "out.json"
    assert send(capsys, run, out, None)[0] == T.EXIT_APPROVAL
    assert send(capsys, run, out, "not-a-sha")[0] == T.EXIT_APPROVAL
    assert send(capsys, run, out, build(run, "B").sha, "A")[0] == T.EXIT_APPROVAL     # 다른 group 의 승인
    assert send(capsys, run, out, sha_a, "A", "claude-other-model")[0] == T.EXIT_APPROVAL
    assert send(capsys, run, out, sha_a, "A", MODEL, "--max-output-tokens", "4096")[0] == T.EXIT_APPROVAL
    xml_path = run / "junit" / "results.xml"
    xml_path.write_bytes(xml_path.read_bytes().replace(b"beta-only", b"beta-only3"))   # prepare 뒤 입력 변경
    assert send(capsys, run, out, sha_a, "A")[0] == T.EXIT_APPROVAL
    assert t.calls == [] and not out.exists()


def test_triage_approval_cannot_be_used(tmp_path, capsys, key, fake):
    run = make_run(tmp_path)
    t = fake(answer(GOOD))
    triage_like = T.request_sha256("anthropic", P.ANTHROPIC_ENDPOINT, b"{}", {"anthropic-version": P.ANTHROPIC_VERSION})
    assert send(capsys, run, tmp_path / "o.json", triage_like)[0] == T.EXIT_APPROVAL and t.calls == []


def test_missing_key_with_valid_approval(tmp_path, capsys, monkeypatch, fake):
    monkeypatch.delenv(P.ANTHROPIC_API_KEY_ENV, raising=False)
    run = make_run(tmp_path)
    t = fake(answer(GOOD))
    code, text = send(capsys, run, tmp_path / "o.json", build(run).sha)
    assert code == T.EXIT_APPROVAL and t.calls == [] and "provider_not_configured" in text


# ---------- send: 응답 검증·증거·시간·토큰 ----------

def test_send_records_usage_timing_and_linked_evidence(tmp_path, capsys, key, fake, net_guard):
    run = make_run(tmp_path)
    t = fake(answer(GOOD, usage={"input_tokens": 1000, "output_tokens": 300, "cache_creation_input_tokens": 20,
                                 "cache_read_input_tokens": 5}))
    b = build(run, "B")
    out = tmp_path / "o.json"
    code, text = send(capsys, run, out, b.sha, "B", MODEL, "--price-input-per-1m", "2", "--price-output-per-1m", "10")
    assert code == T.EXIT_OK and net_guard == [] and FAKE_KEY not in text
    assert len(t.calls) == 1 and t.calls[0]["body"] == b.body and t.calls[0]["version"] == P.ANTHROPIC_VERSION
    assert t.calls[0]["timeout"] == 300.0
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["external_send"] and res["analysis_status"] == "completed" and res["needs_review"] is False
    assert isinstance(res["timing"]["api_round_trip_ms"], int) and res["timing"]["main_ms"] >= res["timing"]["api_round_trip_ms"]
    u = res["usage"]
    assert (u["input_tokens"], u["uncached_input_tokens"], u["cache_creation_input_tokens"], u["cache_read_input_tokens"],
            u["output_tokens"]) == (1025, 1000, 20, 5, 300)
    assert u["estimated_cost_usd"] is None and u["cost_basis"] == "cached_price_not_configured"
    assert res["response_check"]["structure_valid"] and res["response_check"]["evidence_linkage"] == {"linked": 3}
    assert all(e["in_sent_text"] and e["verified"] for a in res["analyses"] for e in a["evidence"])
    assert FAKE_KEY.encode() not in out.read_bytes()


def test_cross_case_evidence_is_not_accepted(tmp_path, capsys, key, fake):
    run = make_run(tmp_path)
    fake(answer([analysis("F001", [("junit", "database unavailable beta-only"), ("junit", "never sent text")]),
                 analysis("F002", [("log1", "alpha-log-line"), ("junit", "database unavailable beta-only")])]))
    out = tmp_path / "o.json"
    assert send(capsys, run, out, build(run, "B").sha, "B")[0] == T.EXIT_OK
    res = json.loads(out.read_text(encoding="utf-8"))
    f1, f2 = res["analyses"]
    assert [e["linkage"] for e in f1["evidence"]] == ["other_case_or_unlinked", "not_in_sent_text"]
    assert [e["linkage"] for e in f2["evidence"]] == ["other_case_or_unlinked", "linked"]
    assert f1["evidence_status"] == "unverified" and f2["evidence_status"] == "partially_verified"
    assert res["needs_review"] is True
    assert {"evidence_unverified:F001", "evidence_case_link_failed:F001", "evidence_partially_verified:F002",
            "evidence_case_link_failed:F002"} <= set(res["review_reasons"])
    assert res["response_check"]["evidence_in_sent_text"] == 3


def test_log_with_mismatched_header_is_not_linked(tmp_path, capsys, key, fake):
    run = make_run(tmp_path, log_a="# test: tests/test_ui.py::test_other\nINFO alpha-log-line\n")
    b = build(run, "B")
    assert b.linkage["log_mapping_status"]["F001"] == "conflict" and b.linkage["logs"] == {"log1": None}
    fake(answer([analysis("F001", [("log1", "alpha-log-line")]), GOOD[1]]))
    out = tmp_path / "o.json"
    assert send(capsys, run, out, b.sha, "B")[0] == T.EXIT_OK
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["analyses"][0]["evidence"][0]["linkage"] == "other_case_or_unlinked"
    assert "log_link_uncertain:F001" in res["review_reasons"] and res["needs_review"] is True


@pytest.mark.parametrize("raw,reason", [
    (answer("not json"), "invalid_json"),
    (answer(GOOD, stop="max_tokens"), "incomplete:length"),
    (answer([GOOD[0]]), "missing_failure_id:F002"),
    (answer([dict(GOOD[0], category="bogus"), GOOD[1]]), "invalid_category:F001"),
])
def test_invalid_response_is_rejected_not_saved_as_analysis(tmp_path, capsys, key, fake, raw, reason):
    run = make_run(tmp_path)
    fake(raw)
    out = tmp_path / "o.json"
    assert send(capsys, run, out, build(run).sha)[0] == T.EXIT_RESPONSE
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["analysis_status"] == "rejected" and res["analyses"] == [] and reason in res["response_check"]["rejection_reasons"]
    assert res["usage"]["output_tokens"] == 300                    # 거부여도 API 제공 사용량은 기록


def test_refusal_and_provider_error(tmp_path, capsys, key, fake):
    run = make_run(tmp_path)
    raw = json.loads(answer(GOOD, stop="refusal"))
    raw["stop_details"] = {"category": "cyber", "explanation": "원문은 기록하지 않음"}
    fake(json.dumps(raw).encode())
    out = tmp_path / "o.json"
    assert send(capsys, run, out, build(run).sha)[0] == T.EXIT_RESPONSE
    assert "원문은 기록하지 않음" not in out.read_text(encoding="utf-8")
    fake(b"{}", status=500)
    code, text = send(capsys, run, tmp_path / "o2.json", build(run).sha)
    assert code == T.EXIT_PROVIDER and "HTTP 500" in text and not (tmp_path / "o2.json").exists()


# ---------- compare ----------

def _c_fixture(tmp_path: Path, run: Path) -> tuple[Path, Path]:
    cdir = tmp_path / "c"
    cdir.mkdir()
    data = '{"failures": []}'
    body = {"model": MODEL, "max_tokens": 8192, "system": "SYSTEM PROMPT",
            "messages": [{"role": "user", "content": f"앞\n{P.DATA_BEGIN}\n{data}\n{P.DATA_END}\n뒤"}]}
    (cdir / "request_body.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    res = {"generator": "ai.triage", "provider": "anthropic", "is_mock": False, "analysis_status": "completed",
           "needs_review": False, "response_check": {"structure_valid": True},
           "usage": {"input_tokens": 5000, "output_tokens": 2000, "total_tokens": None, "cached_input_tokens": 0,
                     "uncached_input_tokens": 5000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                     "usage_source": P.USAGE_PROVIDER},
           "analyses": [{"failure_id": "F001", "category": "application_bug", "evidence": [{"verified": True}]},
                        {"failure_id": "F002", "category": "test_implementation", "evidence": [{"verified": False}]}]}
    (cdir / "triage_result.json").write_text(json.dumps(res), encoding="utf-8")
    return cdir / "triage_result.json", cdir / "request_body.json"


def test_compare_builds_table_and_keeps_c_read_only(tmp_path, capsys, key, fake):
    run = make_run(tmp_path)
    outs = {}
    for g in ("A", "B"):
        outs[g] = tmp_path / f"{g}.json"
        assert send(capsys, run, outs[g], build(run, g).sha, g)[0] == T.EXIT_OK
    c_res, c_body = _c_fixture(tmp_path, run)
    manifest = {"rows": [{"group": "A", "run": "r", "result": str(outs["A"])},
                         {"group": "B", "run": "r", "result": str(outs["B"])},
                         {"group": "C", "run": "r", "result": str(c_res), "request_body": str(c_body),
                          "run_dir": str(run), "cli_ms_user": 15601}]}
    mpath = tmp_path / "manifest.json"
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    before = tree_hashes(tmp_path / "c") | {"run:" + k: v for k, v in tree_hashes(run).items()}
    code = B.main(["compare", "--manifest", str(mpath), "--output-dir", str(tmp_path / "cmp")])
    capsys.readouterr()
    assert code == T.EXIT_OK
    assert tree_hashes(tmp_path / "c") | {"run:" + k: v for k, v in tree_hashes(run).items()} == before
    rows = json.loads((tmp_path / "cmp" / "comparison.json").read_text(encoding="utf-8"))["rows"]
    a, b, c = rows
    assert a["input_tokens"] == 1200 and a["total_tokens_calculated"] == 1500 and a["evidence_case_linked"] == 2
    assert a["original_text_bytes"] < b["original_text_bytes"] and a["request_bytes"] < b["request_bytes"]
    assert c["api_round_trip_ms"] is None and c["main_ms"] is None and c["cli_ms_user"] == 15601
    assert c["masked_data_bytes"] == len(b'{"failures": []}') and c["prompt_bytes"] == len(b"SYSTEM PROMPT")
    assert c["evidence_in_sent_text"] is None and c["evidence_case_linked"] == 1 and c["total_tokens_calculated"] == 7000
    assert c["original_text_bytes"] == b["original_text_bytes"]   # 같은 정의(JUnit + 허용 로그)
    assert all(r["accuracy"] is None and r["estimated_cost_usd"] is None for r in rows)
    md = (tmp_path / "cmp" / "comparison.md").read_text(encoding="utf-8")
    assert "미평가" in md and "미측정" in md and "15601" in md and "미산출" in md


def test_compare_uses_human_grades_and_prices(tmp_path, capsys, key, fake):
    run = make_run(tmp_path)
    out = tmp_path / "A.json"
    assert send(capsys, run, out, build(run).sha)[0] == T.EXIT_OK
    c_res, c_body = _c_fixture(tmp_path, run)
    mpath = tmp_path / "m.json"
    mpath.write_text(json.dumps({"rows": [{"group": "A", "run": "r", "result": str(out)},
                                          {"group": "C", "run": "r", "result": str(c_res), "request_body": str(c_body)}]}),
                     encoding="utf-8")
    gpath = tmp_path / "grades.json"
    gpath.write_text(json.dumps({"r": {"A": {"F001": "correct", "F002": "partial"}},
                                 "app_bug_truth": {"r": []}}), encoding="utf-8")
    code = B.main(["compare", "--manifest", str(mpath), "--grades", str(gpath), "--output-dir", str(tmp_path / "cmp"),
                   "--price-input-per-1m", "2", "--price-output-per-1m", "10", "--price-source", "사용자 확인 단가"])
    capsys.readouterr()
    assert code == T.EXIT_OK
    a, c = json.loads((tmp_path / "cmp" / "comparison.json").read_text(encoding="utf-8"))["rows"]
    assert a["accuracy"] == {"correct": 1, "partial": 1, "wrong": 0, "graded": 2} and c["accuracy"] is None
    assert a["application_bug_predictions"] == 1 and a["app_bug_misjudged"] == 1 and c["app_bug_misjudged"] == 1
    assert a["estimated_cost_usd"] == pytest.approx((1200 * 2 + 300 * 10) / 1e6) and a["price_source"] == "사용자 확인 단가"
    assert c["estimated_cost_usd"] == pytest.approx((5000 * 2 + 2000 * 10) / 1e6)
