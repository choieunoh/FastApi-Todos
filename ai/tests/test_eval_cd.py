"""ai.eval_cd (Phase 6 M4) — 합성 소스·합성 결함·임시 계획 파일·가짜 transport 만 쓴다. 실제 앱·DB·네트워크·API 를 쓰지 않는다."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from ai import context as X
from ai import eval_cd as E
from ai import providers as P
from ai import triage as T
from ai import triage_code as TC
from ai.tests.test_context import MAIN, cdoc, fail, ln, make_src

API_TESTS = '''\
def test_alpha(client):
    r = client.put("/items/1", json={"title": "b"})
    assert r.json()["done"] is False


def test_beta(client):
    r = client.post("/items", json={"title": "a"})
    assert r.status_code == 201
'''
NODE_A = "tests/test_api.py::test_alpha"
NODE_B = "tests/test_api.py::test_beta"
FAKE_KEY = "sk-ant-test-SyntheticEvalCd000999"
GT_FIX = "합성 수정 방향 문장 GTFIXDIRECTION 은 요청에 들어가면 안 된다."
GT_SUMMARY = "합성 결함 요약 GTSUMMARYTEXT 은 요청에 들어가면 안 된다."


def defect(case="D1", nodes=(NODE_A, NODE_B)):
    return {"id": case, "summary": GT_SUMMARY,
            "mutation": {"file": "main.py", "original": '    item["done"] = not done\n',
                         "replacement": '    item["done"] = done\n'},
            "targets": {"expected_fail": list(nodes), "expected_pass": []},
            "expected_failures": {n: {"status": "failed", "phase": "call", "exception_type": "AssertionError",
                                      "message_contains": ["x"]} for n in nodes},
            "ground_truth": {"location": {"file": "main.py", "function": "apply_done"}, "category": "application_bug",
                             "acceptable_categories": ["application_bug"], "fix_side": "application",
                             "change_kind": "modify_value", "fix_direction": GT_FIX}}


def setup_base(tmp_path, cases=("D1",), plan_over=None):
    """tmp_path 아래에 계획 파일·D 입력·결함·M3 보고서를 만든다(모두 상대 경로)."""
    base = tmp_path / "base"
    src = make_src(base / "src", extra={"tests/test_api.py": API_TESTS})
    line_a = ln(API_TESTS, 'assert r.json()["done"]')
    line_b = ln(API_TESTS, "assert r.status_code == 201")
    gt_line = ln(MAIN, 'item["done"] = done')
    plan_cases = {}
    for cid in cases:
        c = cdoc([fail("F001", NODE_A, file="tests/test_api.py", line=line_a, message="assert True is False"),
                  fail("F002", NODE_B, file="tests/test_api.py", line=line_b, message="assert 200 == 201")])
        d = X.extract(c, json.dumps(c).encode(), src)
        (base / "d").mkdir(exist_ok=True)
        (base / "d" / f"{cid}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        (base / "defects").mkdir(exist_ok=True)
        (base / "defects" / f"{cid}.json").write_text(json.dumps(defect(cid), ensure_ascii=False), encoding="utf-8")
        (base / "m3").mkdir(exist_ok=True)
        (base / "m3" / f"{cid}.json").write_text(json.dumps({"steps": {"ground_truth": {
            "file": "main.py", "function": "apply_done", "line_start": gt_line, "line_end": gt_line}}}),
            encoding="utf-8")
        plan_cases[cid] = {"d_input": f"d/{cid}.json", "defect": f"defects/{cid}.json", "m3_report": f"m3/{cid}.json"}
    order = [f"{cid}-{c}" for cid in cases for c in ("C", "D")]
    plan = {"experiment": "t", "description": "합성", "provider": "anthropic", "model": "claude-sonnet-5-5",
            "anthropic_version": P.ANTHROPIC_VERSION, "max_output_tokens": 8192, "timeout_seconds": 300,
            "prompt": "ai/prompts/triage-code.txt", "out_dir": "out", "cases": plan_cases, "call_order": order}
    plan.update(plan_over or {})
    (base / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return base, E.load_plan(base / "plan.json", base)


def analysis(fid, nodeid, **over):
    a = {"failure_id": fid, "category": "application_bug", "confidence": "medium", "observed_failure": "관찰",
         "suspected_root_cause": "추정", "evidence": [{"ref": f"{fid}.event1.message", "quote": "assert"}],
         "fix_proposals": [], "retest": {"scope": "failed_only", "nodeids": [nodeid], "rationale": "이유"},
         "recommended_actions": [], "limitations": []}
    a.update(over)
    return a


def messages_raw(analyses, stop="end_turn"):
    return json.dumps({"type": "message", "role": "assistant", "stop_reason": stop,
                       "content": [{"type": "text", "text": json.dumps({"analyses": analyses}, ensure_ascii=False)}],
                       "usage": {"input_tokens": 1200, "output_tokens": 300, "cache_creation_input_tokens": 0,
                                 "cache_read_input_tokens": 0}}).encode()


@pytest.fixture
def fake_api(monkeypatch):
    calls = []

    def install(raw=None, status=200, error=None):
        def fake(url, headers, body, timeout, max_bytes):
            calls.append({"body": body, "timeout": timeout, "version": headers.get("anthropic-version")})
            if error:
                raise error
            return status, raw if raw is not None else messages_raw([analysis("F001", NODE_A), analysis("F002", NODE_B)])
        monkeypatch.setattr(P, "_urllib_transport", fake)
        monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, FAKE_KEY)
        return calls
    return install


def send(plan, label, out=None):
    b = E.build(plan, label)
    return E.cmd_send(plan, label, b.sha, out=out or (lambda *_: None)), b


def read(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


# ---------- 계획·통제 조건 ----------

def test_plan_validation(tmp_path):
    base, plan = setup_base(tmp_path)
    assert plan["model"] == "claude-sonnet-5-5" and plan["anthropic_version"] == "2026-10-21"
    for over in ({"anthropic_version": "2025-01-01"}, {"prompt": "ai/prompts/triage.txt"}, {"out_dir": "../x"},
                 {"out_dir": "/abs"}, {"call_order": ["D1-C"]}, {"call_order": ["D1-C", "D1-C"]},
                 {"timeout_seconds": 0}, {"max_output_tokens": -1}):
        p = json.loads((base / "plan.json").read_text(encoding="utf-8"))
        p.update(over)
        (base / "bad.json").write_text(json.dumps(p), encoding="utf-8")
        with pytest.raises(E.EvalError):
            E.load_plan(base / "bad.json", base)
    with pytest.raises(E.EvalError):
        E.parse_label("D1-X")


def test_real_plan_file_is_valid_and_fixed():
    plan = E.load_plan(T.REPO_ROOT / "ai" / "experiments" / "m4-plan.json")
    assert plan["model"] == "claude-sonnet-5-5" and plan["max_output_tokens"] == 8192
    assert plan["timeout_seconds"] == 300 and plan["anthropic_version"] == "2026-10-21"
    assert plan["call_order"] == ["D1-C", "D1-D", "D2-D", "D2-C", "D3-C", "D3-D"]


def test_c_and_d_requests_differ_only_in_code_context(tmp_path):
    _, plan = setup_base(tmp_path)
    c, d = E.build(plan, "D1-C"), E.build(plan, "D1-D")
    assert c.control["passed"] and d.control["passed"]
    bc, bd = json.loads(c.body), json.loads(d.body)
    assert bc["system"] == bd["system"] and bc["model"] == bd["model"] == "claude-sonnet-5-5"
    assert bc["max_tokens"] == bd["max_tokens"] == 8192
    assert E.common_part(c.payload) == E.common_part(d.payload)
    assert all(f["code"] == [] and "code_context_omitted" not in f for f in c.payload["failures"])
    assert any(f["code"] for f in d.payload["failures"])
    assert c.code_summary["code_refs_sent"] == 0 and d.code_summary["code_refs_sent"] > 0
    assert c.sha != d.sha and c.paired_sha == d.sha and d.paired_sha == c.sha
    assert c.settings["condition"] == "C" and d.settings["request_kind"] == "triage-code-m4"
    assert TC.check_shape(c.payload, TC.PAYLOAD_SHAPE) == [] and TC.check_shape(d.payload, TC.PAYLOAD_SHAPE) == []
    assert c.provider.timeout == 300.0 and c.provider.api_version == "2026-10-21"


def test_request_sha_differs_from_m2_definition(tmp_path):
    _, plan = setup_base(tmp_path)
    d = E.build(plan, "D1-D")
    m2 = T.request_sha256(d.provider.name, d.provider.endpoint, d.body,
                          {**d.provider.request_settings, "request_kind": TC.REQUEST_KIND})
    assert m2 != d.sha                                                         # M2 승인과 섞이지 않는다


def test_ground_truth_and_local_only_not_in_requests(tmp_path):
    base, plan = setup_base(tmp_path)
    for lab in ("D1-C", "D1-D"):
        b = E.build(plan, lab)
        text = b.body.decode("utf-8")
        assert b.safety["passed"], b.safety
        for s in (GT_FIX, GT_SUMMARY, "acceptable_categories", "ground_truth", "fix_direction", "apply_done\"",
                  b.doc["base"]["sha256"], "defects/", "m3/"):
            assert s not in text
        assert not any(sn["file_sha256"] in text for sn in b.doc["code_context"]["snippets"])


def test_ground_truth_leak_blocks(tmp_path):
    base, plan = setup_base(tmp_path)
    d = json.loads((base / "d" / "D1.json").read_text(encoding="utf-8"))
    d["failures"][0]["events"][0]["message"] = "x " + GT_FIX                # 입력 데이터에 정답 문장이 섞인 경우
    (base / "d" / "D1.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    b = E.build(plan, "D1-C")
    assert not b.safety["passed"] and "ground_truth_leak:fix_direction" in b.safety["findings"]
    assert E.cmd_prepare(plan, ["D1-C"], out=lambda *_: None) == T.EXIT_BLOCKED


# ---------- prepare ----------

def test_prepare_writes_review_files_without_api(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "_urllib_transport", lambda *a: pytest.fail("no API in prepare"))
    _, plan = setup_base(tmp_path)
    lines = []
    assert E.cmd_prepare(plan, plan["call_order"], out=lines.append) == T.EXIT_OK
    for lab in plan["call_order"]:
        rd = E.out_path(plan, "requests", lab)
        body = (rd / "request_body.json").read_bytes()
        meta = read(rd / "review.json")
        assert meta["request_sha256"] == E.build(plan, lab).sha and meta["request_bytes"] == len(body)
        assert meta["model"] == "claude-sonnet-5-5" and meta["max_output_tokens"] == 8192
        assert meta["ground_truth_sent"] is False and meta["control_check"]["passed"]
        assert meta["condition_definition"].startswith("M4-" + lab[-1])
    assert len(lines) == 2 and all("external_send=no" in x for x in lines)
    with pytest.raises(T.TriageError):                                          # 기존 파일 덮어쓰기 금지
        E.cmd_prepare(plan, ["D1-C"], out=lambda *_: None)


# ---------- send ----------

def test_send_requires_frozen_rubric_and_matching_sha(tmp_path, fake_api):
    calls = fake_api()
    _, plan = setup_base(tmp_path)
    with pytest.raises(E.EvalError, match="rubric_not_frozen"):
        send(plan, "D1-C")
    E.cmd_rubric(plan, out=lambda *_: None)
    with pytest.raises(E.EvalError, match="approval_required"):
        E.cmd_send(plan, "D1-C", None, out=lambda *_: None)
    with pytest.raises(E.EvalError, match="approval_sha256_mismatch"):
        E.cmd_send(plan, "D1-C", E.build(plan, "D1-D").sha, out=lambda *_: None)
    assert calls == [] and not E.out_path(plan, "attempts").exists()


def test_send_order_single_attempt_and_no_retry(tmp_path, fake_api):
    calls = fake_api()
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    with pytest.raises(E.EvalError, match="out_of_order"):
        send(plan, "D1-D")
    rc, b = send(plan, "D1-C")
    assert rc == T.EXIT_OK and len(calls) == 1
    assert calls[0]["body"] == b.body and calls[0]["timeout"] == 300.0 and calls[0]["version"] == "2026-10-21"
    with pytest.raises(E.EvalError, match="already_attempted"):
        send(plan, "D1-C")
    assert len(calls) == 1
    att = read(E.out_path(plan, "attempts", "D1-C.json"))
    assert att["request_sha256"] == b.sha and FAKE_KEY not in json.dumps(att)
    res = read(E.out_path(plan, "results", "D1-C.json"))
    assert res["external_send"] == "sent" and res["usage"]["input_tokens"] == 1200
    assert res["timing"]["api_round_trip_ms"] is not None and res["timing"]["main_ms"] is not None
    assert FAKE_KEY not in E.out_path(plan, "results", "D1-C.json").read_text(encoding="utf-8")


def test_duplicate_request_sha_blocked(tmp_path, fake_api):
    fake_api()
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    send(plan, "D1-C")
    b = E.build(plan, "D1-D")
    adir = E.out_path(plan, "attempts")
    (adir / "other.json").write_text(json.dumps({"request_sha256": b.sha}), encoding="utf-8")
    with pytest.raises(E.EvalError, match="duplicate_request"):
        E.cmd_send(plan, "D1-D", b.sha, out=lambda *_: None)


def test_missing_key_checked_before_attempt_record(tmp_path, fake_api, monkeypatch):
    calls = fake_api()
    monkeypatch.delenv(P.ANTHROPIC_API_KEY_ENV)
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    with pytest.raises(E.EvalError, match="provider_not_configured"):
        send(plan, "D1-C")
    assert calls == [] and not E.out_path(plan, "attempts", "D1-C.json").exists()


def test_provider_error_recorded_without_retry(tmp_path, fake_api):
    calls = fake_api(error=P.ProviderError("timeout"))
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    rc, _ = send(plan, "D1-C")
    assert rc == T.EXIT_PROVIDER and len(calls) == 1
    res = read(E.out_path(plan, "results", "D1-C.json"))
    assert res["analysis_status"] == "provider_error" and res["error"]["kind"] == "timeout"
    with pytest.raises(E.EvalError, match="already_attempted"):
        send(plan, "D1-C")


def test_rejected_response_recorded(tmp_path, fake_api):
    fake_api(raw=messages_raw([analysis("F001", NODE_A)]))                      # F002 누락 → 구조 거부
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    rc, _ = send(plan, "D1-C")
    res = read(E.out_path(plan, "results", "D1-C.json"))
    assert rc == T.EXIT_RESPONSE and res["analysis_status"] == "rejected" and res["analyses"] == []


def test_c_condition_empty_code_not_error_and_validator_unchanged(tmp_path, fake_api):
    fake_api(raw=messages_raw([analysis("F001", NODE_A, confidence="high"), analysis("F002", NODE_B)]))
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    rc, _ = send(plan, "D1-C")
    res = read(E.out_path(plan, "results", "D1-C.json"))
    assert rc == T.EXIT_OK and res["analysis_status"] == "completed"
    v, c = res["validator"], res["condition_review"]
    assert v["needs_review"] and any(r.startswith("application_bug_without_code_evidence") for r in v["review_reasons"])
    assert c["needs_review"] is False and c["reasons"] == []                    # 코드가 없어서 생긴 사유만 따로 둔다
    assert set(c["excluded_due_to_no_code"]) == {r for r in v["review_reasons"]
                                                 if r.split(":")[0] in E.CODE_ABSENCE_REVIEW}


def test_c_condition_keeps_fabricated_code_ref_as_review(tmp_path, fake_api):
    a = analysis("F001", NODE_A, fix_proposals=[{"target": {"ref": "F001.code1", "line_start": 1, "line_end": 1},
                                                 "side": "application", "change_kind": "modify_value",
                                                 "description": "값을 고친다"}])
    fake_api(raw=messages_raw([a, analysis("F002", NODE_B)]))
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    send(plan, "D1-C")
    res = read(E.out_path(plan, "results", "D1-C.json"))
    assert any(r.startswith("fix_target_ref_not_in_failure") for r in res["condition_review"]["reasons"])


def test_condition_review_d_is_validator_as_is():
    rs = ["application_bug_without_code_evidence:F001", "evidence_unverified:F002"]
    assert E.condition_review("D", rs) == {"needs_review": True, "reasons": rs, "excluded_due_to_no_code": []}
    assert E.condition_review("C", rs)["reasons"] == ["evidence_unverified:F002"]


# ---------- 평가 기준·채점 ----------

def test_rubric_frozen_with_ground_truth_and_template(tmp_path):
    _, plan = setup_base(tmp_path)
    lines = []
    assert E.cmd_rubric(plan, out=lines.append) == T.EXIT_OK
    raw = E.out_path(plan, "eval", "rubric.json").read_bytes()
    r = json.loads(raw)
    gt = r["ground_truth"]["D1"]
    assert gt["failures"] == {"F001": NODE_A, "F002": NODE_B} and gt["fix_side"] == "application"
    assert gt["location"]["line_start"] == ln(MAIN, 'item["done"] = done')
    assert [i["id"] for i in r["items"]] == ["category", "location", "cause", "fix_direction", "fix_side"]
    tpl = read(E.out_path(plan, "eval", "grades-template.json"))
    assert tpl["rubric_sha256"] == hashlib.sha256(raw).hexdigest() and tpl["rubric_sha256"] in lines[0]
    assert set(tpl["grades"]) == {"D1-C", "D1-D"} and tpl["grades"]["D1-C"]["F001"]["scores"]["cause"] is None
    with pytest.raises(T.TriageError):                                          # 다시 고정(덮어쓰기) 불가
        E.cmd_rubric(plan, out=lambda *_: None)


def _rubric(plan):
    E.cmd_rubric(plan, out=lambda *_: None)
    return json.loads(E.out_path(plan, "eval", "rubric.json").read_bytes())


def test_score_denominators_missing_and_invalid(tmp_path):
    _, plan = setup_base(tmp_path)
    rubric = _rubric(plan)
    order = plan["call_order"]
    ok = {"analysis_status": "completed", "analyses": [analysis("F001", NODE_A), analysis("F002", NODE_B, category="unknown")]}
    s = E.score(order, rubric, {"D1-C": ok}, None)
    rows = s["per_label"]["D1-C"]
    assert rows["F001"]["scores"]["category"] == 1 and rows["F002"]["scores"]["category"] == 0
    assert rows["F001"]["scores"]["cause"] is None                              # 미평가
    assert s["per_label"]["D1-D"]["F001"]["status"] == "not_available"           # 미전송 = 0 이 아니라 미산출
    c = s["conditions"]["C"]["failure_level"]
    assert c == {"points": 1, "graded_items": 2, "max_points": 10, "ungraded_items": 8, "complete": False}
    s2 = E.score(order, rubric, {"D1-D": {"analysis_status": "rejected", "analyses": []}}, None)
    d = s2["conditions"]["D"]["failure_level"]
    assert d["points"] == 0 and d["graded_items"] == 10 and d["complete"]        # 무효 응답 = 모든 항목 0(채점 완료)


def test_human_grades_and_defect_average(tmp_path):
    _, plan = setup_base(tmp_path)
    rubric = _rubric(plan)
    ok = {"analysis_status": "completed", "analyses": [analysis("F001", NODE_A), analysis("F002", NODE_B)]}
    human = ("location", "cause", "fix_direction", "fix_side")
    g = {"grades": {"D1-C": {"F001": {"scores": {k: 1 for k in human}, "basis": {k: "근거" for k in human}},
                             "F002": {"scores": {k: 0 for k in human}, "basis": {k: "근거" for k in human}}}}}
    s = E.score(plan["call_order"], rubric, {"D1-C": ok}, g)
    c = s["conditions"]["C"]
    assert c["failure_level"]["points"] == 6 and c["failure_level"]["complete"]
    assert c["defect_level"]["points"] == 3.0 and c["defect_level"]["max_points"] == 5
    bad = copy.deepcopy(g)
    bad["grades"]["D1-C"]["F001"]["basis"]["cause"] = " "                        # 근거 없는 점수는 미평가
    bad["grades"]["D1-C"]["F002"]["scores"]["location"] = True                   # bool 은 점수로 받지 않는다
    s2 = E.score(plan["call_order"], rubric, {"D1-C": ok}, bad)
    assert s2["per_label"]["D1-C"]["F001"]["scores"]["cause"] is None
    assert s2["per_label"]["D1-C"]["F002"]["scores"]["location"] is None
    assert s2["conditions"]["C"]["defect_level"]["points"] is None


def test_d_metrics_from_verified_items_only(tmp_path, fake_api):
    _, plan = setup_base(tmp_path)
    d = E.build(plan, "D1-D")
    gt_line = ln(MAIN, 'item["done"] = done')
    ref = next(r for r, m in d.code_refs["F001"].items() if m["path"] == "main.py" and gt_line in m["lines"])
    quote = d.code_refs["F001"][ref]["lines"][gt_line].strip()
    a1 = analysis("F001", NODE_A, evidence=[{"ref": ref, "line_start": gt_line, "line_end": gt_line, "quote": quote}],
                  fix_proposals=[{"target": {"ref": ref, "line_start": gt_line, "line_end": gt_line},
                                  "side": "application", "change_kind": "modify_value", "description": "값을 바꾼다"}])
    fake_api(raw=messages_raw([a1, analysis("F002", NODE_B)]))
    E.cmd_rubric(plan, out=lambda *_: None)
    send(plan, "D1-C")
    rc, _ = send(plan, "D1-D")
    assert rc == T.EXIT_OK
    res = read(E.out_path(plan, "results", "D1-D.json"))
    gt = json.loads(E.out_path(plan, "eval", "rubric.json").read_bytes())["ground_truth"]["D1"]
    m = E.d_metrics(res, gt)
    assert m["code_evidence"] == {"verified": 1, "total": 1, "ratio": 1.0}
    assert m["per_failure"]["F001"]["defect_line_identified"] and m["per_failure"]["F001"]["gt_fix_location_match"]
    assert not m["per_failure"]["F002"]["defect_line_identified"]
    assert m["retest_nodeids"]["verified"] == 2
    assert E.d_metrics({"analysis_status": "rejected"}, gt) is None


def test_compare_checks_rubric_sha_and_writes_outputs(tmp_path, fake_api, monkeypatch):
    calls = fake_api()
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    send(plan, "D1-C")
    n = len(calls)
    sha = hashlib.sha256(E.out_path(plan, "eval", "rubric.json").read_bytes()).hexdigest()
    with pytest.raises(E.EvalError, match="rubric_sha256_mismatch"):
        E.cmd_compare(plan, "0" * 64, None, {}, out=lambda *_: None)
    prices = {"input": 1.0, "output": 2.0, "cached_input": None, "cache_write": None, "source": "가정"}
    assert E.cmd_compare(plan, sha, None, prices, out=lambda *_: None) == T.EXIT_OK
    assert len(calls) == n                                                       # compare 는 API 를 부르지 않는다
    cmp = read(E.out_path(plan, "compare", "comparison.json"))
    eff = cmp["efficiency"]["D1-C"]
    assert eff["input_tokens"] == 1200 and eff["estimated_cost_usd"] == pytest.approx((1200 * 1 + 300 * 2) / 1e6)
    assert eff["cost_basis"] == "estimate_from_user_supplied_price" and cmp["efficiency"]["D1-D"] is None
    assert "가정 단가" in cmp["prices"]["basis"]
    md = E.out_path(plan, "compare", "comparison.md").read_text(encoding="utf-8")
    assert "공통 평가" in md and "D 전용 지표" in md and "미전송" in md


def test_compare_rejects_grades_for_other_rubric(tmp_path):
    _, plan = setup_base(tmp_path)
    E.cmd_rubric(plan, out=lambda *_: None)
    sha = hashlib.sha256(E.out_path(plan, "eval", "rubric.json").read_bytes()).hexdigest()
    gp = tmp_path / "grades.json"
    gp.write_text(json.dumps({"rubric_sha256": "1" * 64, "grades": {}}), encoding="utf-8")
    with pytest.raises(E.EvalError, match="grades_rubric_mismatch"):
        E.cmd_compare(plan, sha, str(gp), {}, out=lambda *_: None)


# ---------- 기존 경로 호환 ----------

def test_existing_prompts_and_m2_mock_unchanged():
    assert hashlib.sha256(TC.PROMPT_PATH.read_bytes()).hexdigest() == \
        "e79f3fd78f622e45ed01682cb878960d87300cc6d15737a3a34702f81641b1cd"
    assert TC.Limits().max_output_tokens == 4000 and TC.REQUEST_KIND == "triage-code"
    assert P.ANTHROPIC_VERSION == "2026-10-21"


def test_cli_errors_have_no_raw_values(tmp_path, capsys):
    base, _ = setup_base(tmp_path)
    rc = E.main(["send", "--plan", str(base / "nope.json"), "--label", "D1-C"])
    err = capsys.readouterr().err
    assert rc == T.EXIT_INPUT and "plan_unreadable" in err
