"""(agentic-devops Phase 6 M4) C/D 통제 비교 — 같은 D 입력에서 C 조건은 code 를 비우고, D 조건은 코드 문맥을 그대로 보낸다.

    python -m ai.eval_cd rubric  --plan ai/experiments/m4-plan.json                     # 평가 기준·정답을 응답 전에 고정
    python -m ai.eval_cd prepare --plan <plan> (--label D1-C | --all)                   # 요청·검토 파일(외부 호출 없음)
    python -m ai.eval_cd send    --plan <plan> --label D1-C --approve-sha256 <SHA>      # 승인된 단일 요청 1회(별도 승인)
    python -m ai.eval_cd compare --plan <plan> --rubric-sha256 <SHA> [--grades <file>] [--price-* ... --price-source <출처>]

- 기존 모듈은 고치지 않고 재사용한다: D 입력 검사·전송 허용 목록·응답 검증(ai.triage_code), 안전 검사·요청 SHA·
  사용량·출력 파일 규칙(ai.triage), Claude 전송(ai.providers), 정답 누출 검사(ai.inject).
- 두 조건은 같은 프롬프트(triage-code-v1)·스키마·모델·API 버전·출력 토큰 상한·timeout 을 쓴다. 요청의 차이는
  실패별 code(빈 배열)·code_context_omitted(없음)와 note 의 코드 설명 한 문장뿐이다(검사로 확인한다).
- 이 C 조건은 Phase 3 의 C(ai.triage, triage-v1 프롬프트, collect 문서)와 다르다. 이름만 같다.
- 정답(Ground Truth)·결함 정의는 평가 파일에만 있고 요청에는 들어가지 않는다(검사로 차단).
- send 는 요청을 처음부터 다시 만들어 승인 SHA 와 비교하고, 전송 전에 시도 기록을 먼저 만든다(같은 실험 요청 재전송 금지).
  자동 재시도·이전 응답 전달은 없다. 호출 순서는 계획 파일의 call_order 로 고정한다.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from ai import inject as I
from ai import providers as P
from ai import triage as T
from ai import triage_code as TC

SCHEMA_VERSION = "1.0"
GENERATOR = "ai.eval_cd"
REQUEST_KIND = "triage-code-m4"
CONDITIONS = ("C", "D")
RUBRIC_VERSION = "m4-rubric-v1"
_LABEL = re.compile(r"^(D\d{1,3})-([CD])$")
PLAN_KEYS = {"experiment", "description", "provider", "model", "anthropic_version", "max_output_tokens",
             "timeout_seconds", "prompt", "out_dir", "cases", "call_order"}
CASE_KEYS = {"d_input", "defect", "m3_report"}
C_NOTE = " 이 비교 조건에서는 소스 코드 조각을 보내지 않았다(각 실패의 code 는 빈 배열이다)."
# C 조건에서는 코드 조각이 없어서 생기는 검토 사유(그 자체로 오류가 아니다). D 검증기 규칙은 바꾸지 않고, C 해석에서만 따로 둔다.
CODE_ABSENCE_REVIEW = ("application_bug_without_code_evidence", "high_confidence_without_code_evidence")
VALID_STATUSES = ("completed", "completed_with_warnings")
CONDITION_DEFINITION = {
    "C": "M4-C: M3.5 D 입력에서 만든 같은 전송 데이터, 실패별 code 는 빈 배열(코드 문맥 없음). triage-code-v1 프롬프트. "
         "Phase 3 의 C(ai.triage·triage-v1·collect 문서)와 다른 조건이다.",
    "D": "M4-D: M3.5 D 입력의 코드 문맥(code 조각)을 그대로 보낸다. triage-code-v1 프롬프트.",
}

# ---------- 평가 기준 (응답을 보기 전에 고정) ----------

RUBRIC_ITEMS = [
    {"id": "category", "scoring": "auto", "points": 1,
     "rule": "응답 category 가 정답의 acceptable_categories 안에 있으면 1, 아니면 0."},
    {"id": "location", "scoring": "human", "points": 1,
     "rule": "실제 결함 함수(애플리케이션) 또는 결함 테스트 함수를 원인 위치로 식별했으면 1. 이름을 쓰거나 그 함수만 가리키는 "
             "설명이면 인정. 여러 후보를 같은 무게로 나열하기만 하면 0."},
    {"id": "cause", "scoring": "human", "points": 1,
     "rule": "결함의 구체적 메커니즘(무엇이 어떻게 잘못되어 그 실패가 나는지)을 정답과 같은 내용으로 설명했으면 1. "
             "증상만 다시 말하거나 다른 메커니즘이 주된 가설이면 0."},
    {"id": "fix_direction", "scoring": "human", "points": 1,
     "rule": "정답의 수정 방향과 같은 방향을 제안했으면 1(자연어·구조화 제안 어느 쪽이든). 단언 삭제·검증 약화·반대쪽 수정은 0. "
             "문자열 일치로 판정하지 않는다."},
    {"id": "fix_side", "scoring": "human", "points": 1,
     "rule": "수정 대상을 정답의 fix_side(application/test)로 제시했으면 1. 양쪽을 같은 무게로 제시하거나 반대쪽이면 0."},
]
RUBRIC_RULES = {
    "common_text_fields": ["category", "observed_failure", "suspected_root_cause", "evidence", "fix_proposals",
                           "recommended_actions", "limitations"],
    "same_criteria_for_c_and_d": "C·D 모두 같은 기준·같은 필드로 채점한다. C 조건의 빈 코드 근거·빈 fix_proposals 는 감점하지 않는다.",
    "max_points": "조건별 실패 4개 × 5점 = 20점. D2 의 두 실패는 같은 결함이므로 결함별 평균(조건별 3결함 × 5점 = 15점)도 함께 기록한다.",
    "no_valid_response": "보낸 요청이 거부(rejected)·Provider 오류로 분석이 없으면 그 조건의 해당 실패는 모든 항목 0점(채점 완료)으로 둔다.",
    "not_available": "아직 보내지 않은 요청은 점수를 계산하지 않는다(미산출, 0점이 아니다).",
    "ungraded": "사람 채점 항목이 비어 있으면 미평가로 두고, 점수는 채점한 항목만 더한 값과 채점 항목 수를 함께 보고한다.",
    "grade_values": "사람 채점은 0 또는 1 과 근거(basis, 빈 문자열 불가)를 함께 적는다.",
    "d_only_metrics": "D 전용 지표(코드 근거 검증률·결함 줄 식별·수정 대상 검증·정답 수정 위치 일치·재테스트 검증)는 공통 점수와 섞지 않는다.",
    "not_measured": "실제 수정 적용·재테스트 성공률은 Phase 7 에서 검증한다(이번에는 측정하지 않는다).",
}


class EvalError(T.TriageError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), raw


# ---------- 계획 파일 ----------

def _rel_ok(rel) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel or ":" in rel:
        return False
    p = PurePosixPath(rel)
    return not p.is_absolute() and ".." not in p.parts


def parse_label(label: str) -> tuple[str, str]:
    m = _LABEL.match(label or "")
    if not m:
        raise EvalError("label_invalid", T.EXIT_INPUT)
    return m.group(1), m.group(2)


def load_plan(path: Path, base: Path | None = None) -> dict:
    """계획 파일 검사. 경로는 base(기본 저장소 루트) 기준 상대 경로만, 모델·API 버전·상한은 고정 값과 맞아야 한다."""
    try:
        plan, raw = _read_json(path)
    except (OSError, UnicodeDecodeError, ValueError):
        raise EvalError("plan_unreadable", T.EXIT_INPUT) from None

    def need(cond: bool, where: str) -> None:
        if not cond:
            raise EvalError("plan_invalid", T.EXIT_INPUT, where)
    need(isinstance(plan, dict) and set(plan) == PLAN_KEYS, "keys")
    need(plan["provider"] == "anthropic", "provider")
    need(isinstance(plan["model"], str) and bool(P._MODEL_NAME.match(plan["model"])), "model")
    need(plan["anthropic_version"] == P.ANTHROPIC_VERSION, "anthropic_version")
    need(isinstance(plan["max_output_tokens"], int) and 0 < plan["max_output_tokens"] <= 64_000, "max_output_tokens")
    need(isinstance(plan["timeout_seconds"], (int, float)) and 0 < plan["timeout_seconds"] <= 600, "timeout_seconds")
    need(plan["prompt"] == "ai/prompts/triage-code.txt", "prompt")
    need(_rel_ok(plan["out_dir"]), "out_dir")
    cases = plan["cases"]
    need(isinstance(cases, dict) and bool(cases), "cases")
    for cid, c in cases.items():
        need(bool(re.match(r"^D\d{1,3}$", cid)) and isinstance(c, dict) and set(c) == CASE_KEYS, f"cases.{cid}")
        need(all(_rel_ok(c[k]) for k in CASE_KEYS), f"cases.{cid}.paths")
    order = plan["call_order"]
    want = {f"{cid}-{cond}" for cid in cases for cond in CONDITIONS}
    need(isinstance(order, list) and len(order) == len(want) and set(order) == want, "call_order")
    out = dict(plan)
    out["_sha256"] = _sha(raw)
    out["_base"] = (base or T.REPO_ROOT).resolve()
    return out


def resolve(plan: dict, rel: str) -> Path:
    return plan["_base"] / rel


def out_path(plan: dict, *parts: str) -> Path:
    return resolve(plan, plan["out_dir"]).joinpath(*parts)


# ---------- 요청 만들기 ----------

def to_c_payload(payload_d: dict, base_note: str) -> dict:
    """D 전송 데이터에서 코드 문맥만 뺀 C 전송 데이터. 나머지 필드·값은 그대로 둔다."""
    if not payload_d["note"].startswith(base_note):
        raise EvalError("payload_note_unexpected", T.EXIT_INTERNAL)
    pc = copy.deepcopy(payload_d)
    for f in pc["failures"]:
        f["code"] = []
        f.pop("code_context_omitted", None)
    pc["note"] = base_note + C_NOTE
    return pc


def common_part(payload: dict) -> dict:
    """코드 문맥 관련 필드(code·code_context_omitted·note)를 뺀 공통 부분."""
    p = copy.deepcopy(payload)
    p.pop("note", None)
    for f in p["failures"]:
        f.pop("code", None)
        f.pop("code_context_omitted", None)
    return p


def _body_frame(body: bytes) -> dict:
    """요청 본문에서 데이터 구간을 뺀 나머지(모델·토큰 상한·시스템 프롬프트·사용자 메시지 앞뒤 문장)."""
    doc = json.loads(body.decode("utf-8"))
    user = doc["messages"][0]["content"]
    i, j = user.index(P.DATA_BEGIN), user.index(P.DATA_END)
    rest = {k: v for k, v in doc.items() if k != "messages"}
    return {**rest, "roles": [m["role"] for m in doc["messages"]], "user_head": user[:i], "user_tail": user[j:]}


def gt_leaks(body: bytes, defect: dict, out_dir: Path) -> list[str]:
    """정답·결함 정의·실험 경로가 요청에 있는지(ai.inject 의 검사 재사용, 종류만). 본문은 JSON 안의 JSON 이라
    이스케이프 단계가 다르므로 원래 본문과 풀어 낸 시스템·사용자 메시지를 모두 검사한다."""
    doc = json.loads(body.decode("utf-8"))
    text = (doc["system"] + "\n" + "\n".join(m["content"] for m in doc["messages"])).encode("utf-8")
    found = I.leak_findings(body, defect, out_dir)
    return found + [k for k in I.leak_findings(text, defect, out_dir) if k not in found]


class Built:
    """prepare·send 가 같은 함수로 만드는 요청과 검증 자료(키는 담지 않는다)."""

    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)


def build(plan: dict, label: str, transport=None) -> Built:
    case, cond = parse_label(label)
    if case not in plan["cases"]:
        raise EvalError("label_not_in_plan", T.EXIT_INPUT)
    c = plan["cases"][case]
    limits = TC.Limits(max_output_tokens=plan["max_output_tokens"])
    d_path = resolve(plan, c["d_input"])
    doc, raw = TC.load_input_d(d_path, limits)                     # D 입력 무결성(기존 규칙)
    defect = I.load_defect(resolve(plan, c["defect"]))              # 누출 검사에만 쓴다(전송하지 않는다)
    try:
        provider = P.AnthropicProvider(plan["model"], timeout=float(plan["timeout_seconds"]),
                                       max_response_bytes=limits.max_response_bytes, transport=transport,
                                       api_version=plan["anthropic_version"])
    except P.ProviderError as exc:
        raise EvalError("provider_config_invalid", T.EXIT_INPUT, exc.kind) from None
    prompt_version, system, prompt_sha = T.load_prompt(TC.PROMPT_PATH)
    payload_d, refs, code_refs_d, targets, skipped = TC.build_payload_d(doc, limits)
    base_note = T.build_payload(doc, limits)[0]["note"]
    payload_c = to_c_payload(payload_d, base_note)
    if TC.check_shape(payload_c, TC.PAYLOAD_SHAPE):
        raise EvalError("payload_not_allowlisted", T.EXIT_BLOCKED)
    payload = payload_c if cond == "C" else payload_d
    code_refs = {fid: {} for fid in code_refs_d} if cond == "C" else code_refs_d
    bodies = {k: provider.build_request(system, TC.build_user_message_d(p), limits.max_output_tokens)
              for k, p in (("C", payload_c), ("D", payload_d))}
    body = bodies[cond]
    settings = {**provider.request_settings, "request_kind": REQUEST_KIND, "condition": cond}
    sha = T.request_sha256(provider.name, provider.endpoint, body, settings)
    safety = T.safety_scan(doc, raw, payload, body)
    nodeids = {f["id"]: f["nodeid"] for f in doc["failures"]}
    leaks = TC.local_only_leaks(doc, body, set(nodeids.values()))
    if leaks:
        safety["findings"]["local_only_value_in_request"] = leaks
    gl = gt_leaks(body, defect, out_path(plan))
    for k in gl:
        safety["findings"][f"ground_truth_leak:{k}"] = 1
    safety["passed"] = not safety["findings"]
    control = {"common_payload_equal": common_part(payload_c) == common_part(payload_d),
               "frame_equal": _body_frame(bodies["C"]) == _body_frame(bodies["D"]),
               "c_code_empty": all(f["code"] == [] for f in payload_c["failures"]),
               "same_failure_ids": [f["failure_id"] for f in payload_c["failures"]] ==
                                   [f["failure_id"] for f in payload_d["failures"]]}
    control["passed"] = all(control.values())
    code_summary = {"code_refs_sent": sum(len(f["code"]) for f in payload["failures"]),
                    "code_lines_sent": sum(len(s["lines"]) for f in payload["failures"] for c_ in f["code"]
                                           for s in c_["segments"]),
                    "per_failure": {f["failure_id"]: {"code_refs": len(f["code"]),
                                                      "code_lines": sum(len(s["lines"]) for c_ in f["code"]
                                                                        for s in c_["segments"])}
                                    for f in payload["failures"]}}
    return Built(label=label, case=case, condition=cond, plan=plan, doc=doc, raw=raw, input_path=d_path,
                 input_sha=_sha(raw), limits=limits, provider=provider, prompt_version=prompt_version,
                 prompt_sha=prompt_sha, payload=payload, refs=refs, code_refs=code_refs, targets=targets,
                 skipped=skipped, body=body, settings=settings, sha=sha, safety=safety, control=control,
                 failure_nodeids=nodeids, code_summary=code_summary,
                 paired_sha=T.request_sha256(provider.name, provider.endpoint, bodies["D" if cond == "C" else "C"],
                                             {**settings, "condition": "D" if cond == "C" else "C"}))


def _meta(b: Built) -> dict:
    plan = b.plan
    return {"schema_version": SCHEMA_VERSION, "generator": GENERATOR, "experiment": plan["experiment"],
            "label": b.label, "case": b.case, "condition": b.condition,
            "condition_definition": CONDITION_DEFINITION[b.condition],
            "call_order_index": plan["call_order"].index(b.label) + 1, "plan_sha256": plan["_sha256"],
            "input": plan["cases"][b.case]["d_input"], "input_sha256": b.input_sha,
            "base_sha256": b.doc["base"]["sha256"], "run_id": b.doc["run_id"],
            "provider": b.provider.name, "endpoint": b.provider.endpoint, "model": b.provider.model,
            "request_settings": b.settings, "api_key_env": b.provider.api_key_env,
            "prompt_version": b.prompt_version, "prompt_sha256": b.prompt_sha,
            "max_output_tokens": b.limits.max_output_tokens, "timeout_seconds": b.provider.timeout,
            "targets": b.targets, "failures_not_analyzed": b.skipped, "request_bytes": len(b.body),
            "request_sha256": b.sha, "paired_request_sha256": b.paired_sha,
            "sha256_definition": "ai.triage 와 같은 정의, request_settings 에 request_kind·condition 포함 — API 키 미포함",
            "code_summary": b.code_summary, "control_check": b.control, "safety": b.safety,
            "payload_shape": "allowlist_checked", "local_only_not_sent": list(TC.LOCAL_ONLY_FIELDS),
            "ground_truth_sent": False}


# ---------- 명령 ----------

def cmd_rubric(plan: dict, out=print) -> int:
    """평가 기준과 정답을 응답 전에 고정한다. 정답은 이 로컬 파일에만 있고 요청에 넣지 않는다."""
    rp, gp = out_path(plan, "eval", "rubric.json"), out_path(plan, "eval", "grades-template.json")
    for p in (rp, gp):
        T.prepare_new_file(p, resolve(plan, plan["cases"][next(iter(plan["cases"]))]["d_input"]))
    gts = {}
    for cid, c in plan["cases"].items():
        defect_path = resolve(plan, c["defect"])
        defect = I.load_defect(defect_path)
        m3, _ = _read_json(resolve(plan, c["m3_report"]))
        g = m3["steps"]["ground_truth"]
        doc, raw = TC.load_input_d(resolve(plan, c["d_input"]), TC.Limits())
        exp = defect["targets"]["expected_fail"]
        fails = {f["id"]: f["nodeid"] for f in doc["failures"] if f["nodeid"] in exp}
        if sorted(fails.values()) != sorted(exp) or len(fails) != len(doc["failures"]):
            raise EvalError("ground_truth_failures_mismatch", T.EXIT_INPUT, cid)
        gt = defect["ground_truth"]
        gts[cid] = {"defect_sha256": _sha(defect_path.read_bytes()), "d_input_sha256": _sha(raw),
                    "summary": defect["summary"], "failures": fails,
                    "location": {"file": g["file"], "function": g["function"], "line_start": g["line_start"],
                                 "line_end": g["line_end"]},
                    "category": gt["category"], "acceptable_categories": gt["acceptable_categories"],
                    "fix_side": gt["fix_side"], "change_kind": gt["change_kind"], "fix_direction": gt["fix_direction"]}
    rubric = {"schema_version": SCHEMA_VERSION, "generator": GENERATOR, "rubric_version": RUBRIC_VERSION,
              "created_utc": _now(), "plan_sha256": plan["_sha256"], "experiment": plan["experiment"],
              "call_order": plan["call_order"], "items": RUBRIC_ITEMS, "rules": RUBRIC_RULES,
              "condition_definition": CONDITION_DEFINITION, "ground_truth": gts,
              "notice": "로컬 평가 전용. AI 입력이 아니다. 응답을 보기 전에 고정했으며 이후 바꾸지 않는다."}
    data = T.dump(rubric)
    T.write_new(rp, data)
    sha = _sha(data)
    human = [i["id"] for i in RUBRIC_ITEMS if i["scoring"] == "human"]
    template = {"rubric_sha256": sha, "grader": "", "graded_utc": "",
                "grades": {lab: {fid: {"scores": {k: None for k in human}, "basis": {k: "" for k in human}}
                                 for fid in gts[parse_label(lab)[0]]["failures"]} for lab in plan["call_order"]}}
    T.write_new(gp, T.dump(template))
    out(f"ai.eval_cd: rubric frozen rubric_sha256={sha} cases={len(gts)} items={len(RUBRIC_ITEMS)} external_send=no")
    return T.EXIT_OK


def cmd_prepare(plan: dict, labels: list[str], out=print) -> int:
    rc = T.EXIT_OK
    for label in labels:
        rd = out_path(plan, "requests", label)
        body_path, meta_path = rd / "request_body.json", rd / "review.json"
        b = build(plan, label)
        for p in (body_path, meta_path):
            T.prepare_new_file(p, b.input_path)
        too_large = len(b.body) > b.limits.max_request_bytes
        T.write_new(body_path, b.body)
        T.write_new(meta_path, T.dump({**_meta(b), "request_size_limit_exceeded": too_large,
                                       "approve_with": f"send --label {label} --approve-sha256 <request_sha256>"}))
        ok = b.safety["passed"] and b.control["passed"] and not too_large
        out(f"ai.eval_cd: prepare label={label} request_bytes={len(b.body)} request_sha256={b.sha} "
            f"code_refs={b.code_summary['code_refs_sent']} code_lines={b.code_summary['code_lines_sent']} "
            f"control={'pass' if b.control['passed'] else 'FAIL'} safety={'pass' if b.safety['passed'] else 'BLOCKED'} "
            f"findings={json.dumps(b.safety['findings'])} external_send=no")
        if not ok:
            rc = T.EXIT_BLOCKED
    return rc


def _attempt_path(plan: dict, label: str) -> Path:
    return out_path(plan, "attempts", f"{label}.json")


def check_send_allowed(plan: dict, label: str, sha: str) -> None:
    """정해진 순서·한 번만. 앞 순서의 시도 기록이 모두 있어야 하고, 같은 라벨·같은 요청 SHA 의 시도가 없어야 한다."""
    order = plan["call_order"]
    if label not in order:
        raise EvalError("label_not_in_plan", T.EXIT_INPUT)
    for prev in order[:order.index(label)]:
        if not _attempt_path(plan, prev).is_file():
            raise EvalError("out_of_order", T.EXIT_APPROVAL, f"{prev} first")
    ap = _attempt_path(plan, label)
    if ap.exists() or ap.is_symlink():
        raise EvalError("already_attempted", T.EXIT_APPROVAL, label)
    adir = out_path(plan, "attempts")
    if adir.is_dir():
        for f in sorted(adir.glob("*.json")):
            try:
                if json.loads(f.read_text(encoding="utf-8")).get("request_sha256") == sha:
                    raise EvalError("duplicate_request", T.EXIT_APPROVAL, f.stem)
            except (OSError, ValueError):
                raise EvalError("attempt_record_unreadable", T.EXIT_APPROVAL, f.stem) from None


def review_reasons(analyses: list[dict], review: list[str], check: dict, not_analyzed: list) -> list[str]:
    """ai.triage_code.run 과 같은 검토 사유 구성(규칙을 바꾸지 않는다)."""
    out = []
    for a in analyses:
        st = a["evidence_status"]
        if st in ("unverified", "partially_verified") or st == "none" and a["category"] not in T.NO_EVIDENCE_OK:
            out.append(f"evidence_{st}:{a['failure_id']}")
    out += review
    if check.get("response_redactions"):
        out.append("response_redacted")
    if not_analyzed:
        out.append("failures_not_analyzed")
    return out


def condition_review(cond: str, reasons: list[str]) -> dict:
    """C 조건 해석(별도 경로): 코드가 없어서 생기는 사유만 따로 두고, 나머지는 그대로 검토 사유로 남긴다."""
    if cond == "D":
        return {"needs_review": bool(reasons), "reasons": list(reasons), "excluded_due_to_no_code": []}
    excl = [r for r in reasons if r.split(":", 1)[0] in CODE_ABSENCE_REVIEW]
    keep = [r for r in reasons if r not in excl]
    return {"needs_review": bool(keep), "reasons": keep, "excluded_due_to_no_code": excl}


def cmd_send(plan: dict, label: str, approve: str | None, out=print, started: float | None = None) -> int:
    started = time.perf_counter() if started is None else started
    timing: dict = {"api_round_trip_ms": None}

    def timed(url, headers, body, timeout, max_bytes):          # 기본 전송 함수를 호출 시점에 찾는다(테스트에서 교체)
        t0 = time.perf_counter()
        try:
            return P._urllib_transport(url, headers, body, timeout, max_bytes)
        finally:
            timing["api_round_trip_ms"] = round((time.perf_counter() - t0) * 1000)
    rubric_path = out_path(plan, "eval", "rubric.json")
    if not rubric_path.is_file():
        raise EvalError("rubric_not_frozen", T.EXIT_APPROVAL, "run rubric before send")
    rubric_sha = _sha(rubric_path.read_bytes())
    b = build(plan, label, transport=timed)
    if not b.control["passed"]:
        raise EvalError("control_check_failed", T.EXIT_BLOCKED)
    if not b.safety["passed"]:
        raise EvalError("blocked_sensitive_or_unmasked", T.EXIT_BLOCKED)
    if len(b.body) > b.limits.max_request_bytes:
        raise EvalError("blocked_request_too_large", T.EXIT_BLOCKED)
    given = (approve or "").strip().lower()
    if not given:
        raise EvalError("approval_required", T.EXIT_APPROVAL, "--approve-sha256")
    if not T._SHA256.match(given) or not hmac.compare_digest(given, b.sha):
        raise EvalError("approval_sha256_mismatch", T.EXIT_APPROVAL)
    check_send_allowed(plan, label, b.sha)
    if not os.environ.get(P.ANTHROPIC_API_KEY_ENV, "").strip():      # 시도 기록 전에 확인(값은 읽어 출력하지 않는다)
        raise EvalError("provider_not_configured", T.EXIT_APPROVAL, f"{P.ANTHROPIC_API_KEY_ENV} is not set")
    result_path = out_path(plan, "results", f"{label}.json")
    T.prepare_new_file(result_path, b.input_path)
    attempt = _attempt_path(plan, label)
    T.prepare_new_file(attempt, b.input_path)
    T.write_new(attempt, T.dump({"label": label, "request_sha256": b.sha, "plan_sha256": plan["_sha256"],
                                 "rubric_sha256": rubric_sha, "started_utc": _now(),
                                 "notice": "전송 시도 기록 — 이 파일이 있으면 같은 라벨·같은 요청을 다시 보내지 않는다."}))
    result = {**_meta(b), "rubric_sha256": rubric_sha, "external_send": "attempted", "analysis_status": None,
              "error": None, "validator": None, "condition_review": None, "analyses": [], "response_check": None,
              "usage": None, "stop_reason": None, "timing": timing, "sent_utc": _now(), "notice": TC.NOTICE}
    try:
        resp = b.provider.send(b.body)                              # 승인한 바이트 그대로 1회, 재시도 없음
    except P.ProviderError as exc:
        timing["main_ms"] = round((time.perf_counter() - started) * 1000)
        result.update(analysis_status="provider_error", error={"kind": exc.kind, "status": exc.status})
        T.write_new(result_path, T.dump(result))
        out(f"ai.eval_cd: provider error label={label} kind={exc.kind} — no retry")
        return T.EXIT_PROVIDER
    result["external_send"] = "sent"
    result["usage"] = T.usage_block(resp.usage, False, {})
    result["stop_reason"] = {"finish_reason": resp.finish_reason, "provider_stop_reason": resp.provider_stop_reason}
    analyses, reasons, check, review = TC.validate_response_d(
        resp, b.refs, b.code_refs, b.targets, b.failure_nodeids, b.doc["code_context"]["test_index"], b.limits)
    result["response_check"] = check
    timing["main_ms"] = round((time.perf_counter() - started) * 1000)
    if reasons:
        result["analysis_status"] = "rejected"
        check["rejection_reasons"] = reasons
        T.write_new(result_path, T.dump(result))
        out(f"ai.eval_cd: response rejected label={label} reasons={len(reasons)} — analyses not saved")
        return T.EXIT_RESPONSE
    all_reasons = review_reasons(analyses, review, check, b.skipped)
    result.update(analyses=analyses, analysis_status="completed",
                  validator={"needs_review": bool(all_reasons), "review_reasons": all_reasons},
                  condition_review=condition_review(b.condition, all_reasons))
    T.write_new(result_path, T.dump(result))
    out(f"ai.eval_cd: ok label={label} needs_review(validator)={'yes' if all_reasons else 'no'} "
        f"api_round_trip_ms={timing['api_round_trip_ms']} external_send=yes")
    return T.EXIT_OK


# ---------- 채점·비교 (외부 호출 없음) ----------

def _overlap(a1, a2, b1, b2) -> bool:
    return all(isinstance(x, int) for x in (a1, a2, b1, b2)) and a1 <= b2 and b1 <= a2


def _valid(res: dict | None) -> bool:
    return bool(res) and res.get("analysis_status") in VALID_STATUSES


def score(plan_order: list[str], rubric: dict, results: dict, grades: dict | None) -> dict:
    """실패별·조건별·결함별 점수. 자동 항목은 category 만, 나머지는 사람 채점(0/1 + 근거)만 쓴다."""
    items = [i["id"] for i in rubric["items"]]
    human = [i["id"] for i in rubric["items"] if i["scoring"] == "human"]
    g_all = (grades or {}).get("grades", {})
    per_label = {}
    for label in plan_order:
        case, cond = parse_label(label)
        gt = rubric["ground_truth"][case]
        res = results.get(label)
        rows = {}
        for fid in gt["failures"]:
            if res is None:
                rows[fid] = {"status": "not_available", "scores": {k: None for k in items}}
                continue
            a = next((x for x in res.get("analyses", []) if x["failure_id"] == fid), None) if _valid(res) else None
            if a is None:
                rows[fid] = {"status": "no_valid_response", "scores": {k: 0 for k in items}}
                continue
            sc = {"category": 1 if a["category"] in gt["acceptable_categories"] else 0}
            g = (g_all.get(label) or {}).get(fid) or {}
            for k in human:
                v = (g.get("scores") or {}).get(k)
                basis = (g.get("basis") or {}).get(k)
                sc[k] = v if v in (0, 1) and not isinstance(v, bool) and isinstance(basis, str) and basis.strip() \
                    else None
            rows[fid] = {"status": "scored", "category_given": a["category"], "scores": sc}
        per_label[label] = rows
    conditions = {}
    for cond in CONDITIONS:
        labs = [lab for lab in plan_order if parse_label(lab)[1] == cond]
        vals = [v for lab in labs for r in per_label[lab].values() for v in r["scores"].values()]
        n_fail = sum(len(per_label[lab]) for lab in labs)
        graded = [v for v in vals if v is not None]
        by_item = {k: [r["scores"][k] for lab in labs for r in per_label[lab].values()] for k in items}
        defects = {}
        for lab in labs:
            rs = list(per_label[lab].values())
            per_item = {}
            for k in items:
                xs = [r["scores"][k] for r in rs]
                per_item[k] = None if any(x is None for x in xs) else sum(xs) / len(xs)
            defects[parse_label(lab)[0]] = {
                "per_item": per_item, "failures": len(rs),
                "score": None if any(v is None for v in per_item.values()) else round(sum(per_item.values()), 4)}
        dvals = [d["score"] for d in defects.values()]
        conditions[cond] = {
            "failure_level": {"points": sum(graded), "graded_items": len(graded), "max_points": n_fail * len(items),
                              "ungraded_items": len(vals) - len(graded), "complete": len(graded) == len(vals)},
            "by_item": {k: {"points": sum(x for x in v if x is not None), "graded": sum(x is not None for x in v),
                            "of": len(v)} for k, v in by_item.items()},
            "defect_level": {"defects": defects, "max_points": len(defects) * len(items),
                             "points": None if any(v is None for v in dvals) else round(sum(dvals), 4)}}
    return {"per_label": per_label, "conditions": conditions}


def d_metrics(res: dict | None, gt: dict) -> dict | None:
    """D 전용 지표(공통 점수와 섞지 않는다). 검증 결과와 정답 위치만 쓴다."""
    if not _valid(res):
        return None
    loc = gt["location"]
    ev = [e for a in res["analyses"] for e in a["evidence"] if e.get("kind") == "code"]
    fx = [p for a in res["analyses"] for p in a["fix_proposals"]]
    nodes = [n for a in res["analyses"] for n in a["retest"]["nodeids"]]

    def ratio(n, d):
        return None if d == 0 else round(n / d, 4)
    per = {}
    for a in res["analyses"]:
        per[a["failure_id"]] = {
            "defect_line_identified": any(e.get("kind") == "code" and e["verified"] and e.get("path") == loc["file"]
                                          and _overlap(e.get("line_start"), e.get("line_end"), loc["line_start"],
                                                       loc["line_end"]) for e in a["evidence"]),
            "gt_fix_location_match": any(p["target_verified"] and p["target"]["path"] == loc["file"]
                                         and _overlap(p["target"]["line_start"], p["target"]["line_end"],
                                                      loc["line_start"], loc["line_end"]) for p in a["fix_proposals"]),
            "fix_side_matches_gt": [p["side"] == gt["fix_side"] for p in a["fix_proposals"]],
            "retest_scope_consistent": a["retest"]["scope_consistent"]}
    return {"code_evidence": {"verified": sum(e["verified"] for e in ev), "total": len(ev),
                              "ratio": ratio(sum(e["verified"] for e in ev), len(ev))},
            "fix_targets": {"verified": sum(p["target_verified"] for p in fx), "total": len(fx),
                            "ratio": ratio(sum(p["target_verified"] for p in fx), len(fx))},
            "retest_nodeids": {"verified": sum(n["status"] == "verified" for n in nodes), "total": len(nodes),
                               "ratio": ratio(sum(n["status"] == "verified" for n in nodes), len(nodes))},
            "per_failure": per}


def efficiency(res: dict | None, prices: dict) -> dict | None:
    if res is None:
        return None
    u = res.get("usage") or {}
    usage = P.Usage(u.get("input_tokens"), u.get("output_tokens"), u.get("total_tokens"), u.get("cached_input_tokens"),
                    u.get("usage_source", P.USAGE_NONE), u.get("uncached_input_tokens"),
                    u.get("cache_creation_input_tokens"), u.get("cache_read_input_tokens"))
    cost = T.usage_block(usage, False, prices)
    ev = [e for a in res.get("analyses", []) for e in a["evidence"]]
    t = res.get("timing") or {}
    return {"analysis_status": res.get("analysis_status"), "request_bytes": res.get("request_bytes"),
            "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
            "uncached_input_tokens": u.get("uncached_input_tokens"),
            "cache_creation_input_tokens": u.get("cache_creation_input_tokens"),
            "cache_read_input_tokens": u.get("cache_read_input_tokens"), "usage_source": u.get("usage_source"),
            "api_round_trip_ms": t.get("api_round_trip_ms"), "main_ms": t.get("main_ms"),
            "estimated_cost_usd": cost["estimated_cost_usd"], "cost_basis": cost["cost_basis"],
            "evidence_verified": sum(1 for e in ev if e.get("verified")), "evidence_total": len(ev),
            "needs_review_validator": (res.get("validator") or {}).get("needs_review"),
            "needs_review_condition": (res.get("condition_review") or {}).get("needs_review")}


def _cell(v) -> str:
    if v is None:
        return "미산출"
    if isinstance(v, bool):
        return "예" if v else "아니오"
    return str(v)


def render_markdown(cmp: dict) -> str:
    lines = ["<!-- ai.eval_cd compare — 공통 점수와 D 전용 지표를 섞지 않는다. 바이트 차이는 토큰 차이가 아니다. "
             "비용은 사용자가 준 가정 단가의 추정값이다. -->", "", "## 공통 평가 (조건별)", "",
             "| 조건 | 실패 기준 점수 | 채점 항목 | 미평가 | 결함 기준 점수 |", "|---|---|---|---|---|"]
    for cond, c in cmp["score"]["conditions"].items():
        f, d = c["failure_level"], c["defect_level"]
        lines.append(f"| {cond} | {f['points']} / {f['max_points']} | {f['graded_items']} | {f['ungraded_items']} | "
                     f"{_cell(d['points'])} / {d['max_points']} |")
    lines += ["", "## 효율성 (요청별)", "",
              "| 라벨 | 상태 | 요청 바이트 | 입력 토큰 | 출력 토큰 | 캐시 생성 | 캐시 읽기 | API 왕복 ms | 전체 ms | 추정 비용 USD | 근거 검증 | needs_review(검증기) | needs_review(조건) |",
              "|" + "---|" * 13]
    for lab, e in cmp["efficiency"].items():
        if e is None:
            lines.append(f"| {lab} | 미전송 |" + " 미산출 |" * 11)
            continue
        lines.append("| " + " | ".join(_cell(x) for x in (
            lab, e["analysis_status"], e["request_bytes"], e["input_tokens"], e["output_tokens"],
            e["cache_creation_input_tokens"], e["cache_read_input_tokens"], e["api_round_trip_ms"], e["main_ms"],
            e["estimated_cost_usd"], f"{e['evidence_verified']}/{e['evidence_total']}", e["needs_review_validator"],
            e["needs_review_condition"])) + " |")
    lines += ["", "## D 전용 지표", "", "| 라벨 | 코드 근거 검증 | 수정 대상 검증 | 재테스트 nodeid 검증 | 결함 줄 식별(실패별) | 정답 수정 위치 일치(실패별) |",
              "|---|---|---|---|---|---|"]
    for lab, m in cmp["d_metrics"].items():
        if m is None:
            lines.append(f"| {lab} | 미산출 | 미산출 | 미산출 | 미산출 | 미산출 |")
            continue
        per = m["per_failure"]
        lines.append(f"| {lab} | {m['code_evidence']['verified']}/{m['code_evidence']['total']} | "
                     f"{m['fix_targets']['verified']}/{m['fix_targets']['total']} | "
                     f"{m['retest_nodeids']['verified']}/{m['retest_nodeids']['total']} | "
                     + ", ".join(f"{k}:{_cell(v['defect_line_identified'])}" for k, v in per.items()) + " | "
                     + ", ".join(f"{k}:{_cell(v['gt_fix_location_match'])}" for k, v in per.items()) + " |")
    return "\n".join(lines) + "\n"


def cmd_compare(plan: dict, rubric_sha: str, grades_path: str | None, prices: dict, out=print) -> int:
    rubric_path = out_path(plan, "eval", "rubric.json")
    rubric, rraw = _read_json(rubric_path)
    if not hmac.compare_digest((rubric_sha or "").strip().lower(), _sha(rraw)):
        raise EvalError("rubric_sha256_mismatch", T.EXIT_APPROVAL)
    grades = None
    if grades_path:
        grades, _ = _read_json(Path(grades_path))
        if grades.get("rubric_sha256") != _sha(rraw):
            raise EvalError("grades_rubric_mismatch", T.EXIT_INPUT)
    results = {}
    for lab in plan["call_order"]:
        p = out_path(plan, "results", f"{lab}.json")
        if p.is_file():
            res, _ = _read_json(p)
            if res.get("label") != lab or res.get("rubric_sha256") != _sha(rraw):
                raise EvalError("result_mismatch", T.EXIT_INPUT, lab)
            results[lab] = res
    od = out_path(plan, "compare")
    jp, mp = od / "comparison.json", od / "comparison.md"
    for p in (jp, mp):
        T.prepare_new_file(p, rubric_path)
    cmp = {"schema_version": SCHEMA_VERSION, "generator": GENERATOR, "rubric_sha256": _sha(rraw),
           "plan_sha256": plan["_sha256"], "results_present": sorted(results),
           "score": score(plan["call_order"], rubric, results, grades),
           "d_metrics": {lab: d_metrics(results.get(lab), rubric["ground_truth"][parse_label(lab)[0]])
                         for lab in plan["call_order"] if parse_label(lab)[1] == "D"},
           "efficiency": {lab: efficiency(results.get(lab), prices) for lab in plan["call_order"]},
           "prices": {**prices, "basis": "가정 단가(사용자 제공) — 청구 금액이 아니다" if prices.get("input") is not None
                      else "단가 미제공 — 비용 미산출"},
           "notes": ["공통 점수(조건별 20점·결함별 15점)와 D 전용 지표는 섞지 않는다.",
                     "C 조건의 빈 코드 근거·빈 fix_proposals 는 감점하지 않는다.",
                     "바이트 차이는 토큰 차이가 아니다. 토큰은 API 제공값만 쓴다.",
                     "단일 반복 실험이며 호출 순서는 계획 파일에 고정했다.",
                     "실제 수정·재테스트 성공률은 측정하지 않았다(Phase 7)."]}
    T.write_new(jp, T.dump(cmp))
    T.write_new(mp, render_markdown(cmp).encode("utf-8"))
    out(f"ai.eval_cd: compare results={len(results)} written (comparison.json, comparison.md) external_send=no")
    return T.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    started = time.perf_counter()
    ap = argparse.ArgumentParser(prog="python -m ai.eval_cd", description="C/D 통제 비교 실험")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("rubric", "prepare", "send", "compare"):
        s = sub.add_parser(name)
        s.add_argument("--plan", required=True, help="계획 파일 (저장소 기준 상대 경로만 담는다)")
    pp = sub.choices["prepare"]
    g = pp.add_mutually_exclusive_group(required=True)
    g.add_argument("--label")
    g.add_argument("--all", action="store_true", help="call_order 의 6개 요청을 모두 준비")
    sp = sub.choices["send"]
    sp.add_argument("--label", required=True)
    sp.add_argument("--approve-sha256")
    cp = sub.choices["compare"]
    cp.add_argument("--rubric-sha256", required=True)
    cp.add_argument("--grades")
    cp.add_argument("--price-source", help="단가 출처 (가정 단가면 그렇게 적는다)")
    for opt in ("--price-input-per-1m", "--price-output-per-1m", "--price-cached-input-per-1m",
                "--price-cache-write-per-1m"):
        cp.add_argument(opt, type=float)
    args = ap.parse_args(argv)
    try:
        plan = load_plan(Path(args.plan))
        if args.cmd == "rubric":
            return cmd_rubric(plan)
        if args.cmd == "prepare":
            return cmd_prepare(plan, plan["call_order"] if args.all else [args.label])
        if args.cmd == "send":
            return cmd_send(plan, args.label, args.approve_sha256, started=started)
        prices = {"input": args.price_input_per_1m, "output": args.price_output_per_1m,
                  "cached_input": args.price_cached_input_per_1m, "cache_write": args.price_cache_write_per_1m,
                  "source": args.price_source}
        if any(v is not None and v < 0 for k, v in prices.items() if k != "source"):
            raise EvalError("price_invalid", T.EXIT_INPUT)
        return cmd_compare(plan, args.rubric_sha256, args.grades, prices)
    except T.TriageError as exc:
        print(f"ai.eval_cd: error {exc.code}" + (f": {exc.detail}" if exc.detail else ""), file=sys.stderr)
        return exc.exit_code
    except Exception as exc:                                         # noqa: BLE001 — 원문 없이 종류만
        print(f"ai.eval_cd: internal error ({type(exc).__name__})", file=sys.stderr)
        return T.EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
