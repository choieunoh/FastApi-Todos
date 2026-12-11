"""ai.providers — 외부 네트워크 없이 Mock·가짜 transport 로만 검증한다."""
import json

import pytest

from ai import providers as P

FAKE_KEY = "sk-test-SyntheticProviderKey000111222"
SECRET_BODY = "SyntheticResponseSecret987"


def chat(content, finish="stop", usage=None, refusal=None) -> bytes:
    doc = {"id": "x", "choices": [{"index": 0, "finish_reason": finish,
                                   "message": {"role": "assistant", "content": content, "refusal": refusal}}]}
    if usage is not None:
        doc["usage"] = usage
    return json.dumps(doc).encode()


def body_with(ids=("F001",)) -> bytes:
    data = {"failures": [{"failure_id": i, "events": [{"ref": f"{i}.event1", "message": "AssertionError: x"}]}
                         for i in ids]}
    user = f"head\n{P.DATA_BEGIN}\n{json.dumps(data)}\n{P.DATA_END}\n"
    return P.build_chat_body("mock-model", "sys", user, 100)


# ---------- 요청 본문 ----------

def test_chat_body_is_canonical_and_has_no_tools():
    a = P.build_chat_body("m-1", "시스템", "사용자", 123)
    assert a == P.build_chat_body("m-1", "시스템", "사용자", 123)
    doc = json.loads(a)
    assert doc["model"] == "m-1" and doc["max_completion_tokens"] == 123 and doc["store"] is False
    assert [m["role"] for m in doc["messages"]] == ["system", "user"]
    assert "tools" not in doc and "functions" not in doc and doc["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("model", ["", "bad model", "../x", "a" * 101, "m;rm"])
def test_invalid_model_name_rejected(model):
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider(model)
    assert ei.value.kind == "config"


# ---------- Mock ----------

def test_mock_ok_is_deterministic_synthetic_with_mock_usage(net_guard):
    mp = P.MockProvider()
    r1, r2 = mp.send(body_with(("F001", "F002"))), mp.send(body_with(("F001", "F002")))
    assert r1.text == r2.text and r1.finish_reason == "stop" and r1.refusal is None
    doc = json.loads(r1.text)
    assert [a["failure_id"] for a in doc["analyses"]] == ["F001", "F002"]
    assert all(P.MOCK_TAG in a["observed_failure"] for a in doc["analyses"])
    u = r1.usage
    assert (u.input_tokens, u.output_tokens, u.total_tokens, u.cached_input_tokens) == (1000, 100, 1100, None)
    assert u.usage_source == P.USAGE_MOCK and mp.calls == 2 and net_guard == []


@pytest.mark.parametrize("scenario, kind", [("timeout", "timeout"), ("auth_error", "auth"),
                                            ("rate_limit", "rate_limit"), ("server_error", "server")])
def test_mock_error_scenarios(scenario, kind):
    with pytest.raises(P.ProviderError) as ei:
        P.MockProvider(scenario=scenario).send(body_with())
    assert ei.value.kind == kind


def test_mock_invalid_json_and_unknown_scenario():
    assert P.MockProvider(scenario="invalid_json").send(body_with()).text.startswith('{"analyses": [')
    with pytest.raises(P.ProviderError):
        P.MockProvider(scenario="nope")


# ---------- OpenAI (가짜 transport) ----------

class Recorder:
    def __init__(self, status=200, raw=b"", exc=None):
        self.status, self.raw, self.exc, self.calls = status, raw, exc, []

    def __call__(self, url, headers, body, timeout, max_bytes):
        self.calls.append({"url": url, "auth": headers.get("Authorization"), "body": body, "timeout": timeout,
                           "max_bytes": max_bytes})
        if self.exc:
            raise self.exc
        return self.status, self.raw


def test_api_key_missing_blocks_before_transport(monkeypatch):
    monkeypatch.delenv(P.API_KEY_ENV, raising=False)
    rec = Recorder(raw=chat("{}"))
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider("m-1", transport=rec).send(b"{}")
    assert ei.value.kind == "config" and rec.calls == []


def test_success_maps_text_and_reported_usage(monkeypatch):
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)
    usage = {"prompt_tokens": 900, "completion_tokens": 120, "total_tokens": 1020,
             "prompt_tokens_details": {"cached_tokens": 256}}
    rec = Recorder(raw=chat('{"analyses": []}', usage=usage))
    prov = P.OpenAIProvider("m-1", timeout=12, max_response_bytes=5000, transport=rec)
    r = prov.send(b'{"x":1}')
    call = rec.calls[0]
    assert call["url"] == P.OPENAI_ENDPOINT and call["url"].startswith("https://api.openai.com/")
    assert call["body"] == b'{"x":1}' and call["timeout"] == 12 and call["max_bytes"] == 5000
    assert call["auth"] == "Bearer " + FAKE_KEY                       # 헤더로만 전달
    assert r.text == '{"analyses": []}' and r.usage.usage_source == P.USAGE_PROVIDER
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.total_tokens, r.usage.cached_input_tokens) == \
           (900, 120, 1020, 256)
    assert FAKE_KEY not in repr(prov) and FAKE_KEY not in json.dumps(vars(prov), default=str)


def test_missing_usage_is_not_invented(monkeypatch):
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)
    r = P.OpenAIProvider("m-1", transport=Recorder(raw=chat("{}"))).send(b"{}")
    assert r.usage.usage_source == P.USAGE_NONE and r.usage.input_tokens is None and r.usage.total_tokens is None


@pytest.mark.parametrize("status, kind", [(401, "auth"), (403, "permission"), (429, "rate_limit"), (408, "timeout"),
                                          (504, "timeout"), (500, "server"), (503, "server"), (400, "bad_request")])
def test_http_errors_are_classified_without_body_or_key(monkeypatch, status, kind):
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)
    rec = Recorder(status=status, raw=SECRET_BODY.encode())
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider("m-1", transport=rec).send(b"{}")
    msg = str(ei.value)
    assert ei.value.kind == kind and ei.value.status == status and len(rec.calls) == 1     # 재시도 없음
    assert FAKE_KEY not in msg and SECRET_BODY not in msg


def test_transport_timeout_and_malformed_and_too_large(monkeypatch):
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider("m-1", transport=Recorder(exc=P.ProviderError("timeout"))).send(b"{}")
    assert ei.value.kind == "timeout"
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider("m-1", transport=Recorder(raw=f'{{"oops": "{SECRET_BODY}"}}'.encode())).send(b"{}")
    assert ei.value.kind == "malformed_response" and SECRET_BODY not in str(ei.value)
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider("m-1", max_response_bytes=50, transport=Recorder(raw=chat("x" * 200))).send(b"{}")
    assert ei.value.kind == "response_too_large"


def test_refusal_and_finish_reason_are_passed_through(monkeypatch):
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)
    r = P.OpenAIProvider("m-1", transport=Recorder(raw=chat(None, refusal="거부"))).send(b"{}")
    assert r.text is None and r.refusal == "거부"
    r = P.OpenAIProvider("m-1", transport=Recorder(raw=chat("{", finish="length"))).send(b"{}")
    assert r.finish_reason == "length"


def test_default_transport_cannot_reach_network(monkeypatch, net_guard):
    """기본 urllib transport 로 보내도 conftest 가 소켓·DNS 를 막아 실제 호출이 일어나지 않는다."""
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)
    with pytest.raises(P.ProviderError) as ei:
        P.OpenAIProvider("m-1", timeout=2).send(b"{}")
    assert ei.value.kind in ("network", "timeout") and net_guard, "guard must have intercepted the attempt"
    assert FAKE_KEY not in str(ei.value)


def test_urllib_transport_refuses_non_https_and_redirects():
    with pytest.raises(P.ProviderError) as ei:
        P._urllib_transport("http://api.openai.com/v1/chat/completions", {}, b"", 1, 10)
    assert ei.value.kind == "config"
    assert P._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://elsewhere.invalid/") is None


# ---------- Anthropic Claude (주력 Provider) — 합성 응답·가짜 transport 만 ----------

CLAUDE_KEY = "sk-ant-test-SyntheticClaudeKey000777"


def claude(blocks=None, stop="end_turn", usage="default", details=None, **top) -> bytes:
    doc = {"id": "msg_synthetic", "type": "message", "role": "assistant", "model": "m-1",
           "content": [{"type": "text", "text": "{}"}] if blocks is None else blocks,
           "stop_reason": stop, "stop_sequence": None}
    if details is not None:
        doc["stop_details"] = details
    if usage == "default":
        doc["usage"] = {"input_tokens": 1200, "output_tokens": 300,
                        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    elif usage is not None:
        doc["usage"] = usage
    doc.update(top)
    return json.dumps(doc, ensure_ascii=False).encode()


class ClaudeRecorder(Recorder):
    def __call__(self, url, headers, body, timeout, max_bytes):
        self.calls.append({"url": url, "headers": dict(headers), "body": body})
        if self.exc:
            raise self.exc
        return self.status, self.raw


def test_claude_body_is_canonical_without_tools_or_openai_fields():
    a = P.build_messages_body("m-1", "시스템", "사용자", 123)
    assert a == P.AnthropicProvider("m-1").build_request("시스템", "사용자", 123)
    doc = json.loads(a)
    assert doc == {"model": "m-1", "max_tokens": 123, "system": "시스템",
                   "messages": [{"role": "user", "content": "사용자"}]}       # system 과 messages 분리
    for k in ("tools", "tool_choice", "store", "response_format", "max_completion_tokens",
              "temperature", "top_p", "top_k", "stream", "thinking"):
        assert k not in doc


def test_claude_headers_version_and_settings(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    rec = ClaudeRecorder(raw=claude())
    prov = P.AnthropicProvider("m-1", transport=rec)
    prov.send(b"{}")
    h = rec.calls[0]["headers"]
    assert rec.calls[0]["url"] == "https://api.anthropic.com/v1/messages" == prov.endpoint
    assert h["x-api-key"] == CLAUDE_KEY and h["anthropic-version"] == P.ANTHROPIC_VERSION
    assert "Authorization" not in h and h["content-type"] == "application/json"
    assert prov.request_settings == {"anthropic-version": P.ANTHROPIC_VERSION}
    assert CLAUDE_KEY not in repr(prov) and CLAUDE_KEY not in json.dumps(prov.request_settings)
    with pytest.raises(P.ProviderError) as ei:
        P.AnthropicProvider("m-1", api_version="latest")
    assert ei.value.kind == "config"


def test_claude_success_extracts_only_text_blocks(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    blocks = [{"type": "thinking", "thinking": "", "signature": "sig"},
              {"type": "text", "text": '{"analyses": '}, {"type": "text", "text": "[]}"}]
    r = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=claude(blocks))).send(b"{}")
    assert r.text == '{"analyses": []}' and r.finish_reason == "stop" and r.refusal is None
    assert r.provider_stop_reason == "end_turn"
    r = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=claude([]))).send(b"{}")
    assert r.text is None                                             # text 블록 없음 → 빈 응답(triage 가 거부)


def test_claude_usage_and_cache_tokens_not_double_counted(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    raw = claude(usage={"input_tokens": 100, "output_tokens": 50, "cache_creation_input_tokens": 1000,
                        "cache_read_input_tokens": 4000})
    u = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=raw)).send(b"{}").usage
    assert (u.uncached_input_tokens, u.cache_creation_input_tokens, u.cache_read_input_tokens) == (100, 1000, 4000)
    assert u.input_tokens == 5100 and u.cached_input_tokens == 4000 and u.output_tokens == 50
    assert u.total_tokens is None and u.usage_source == P.USAGE_PROVIDER     # API 가 주지 않는 합계는 채우지 않음
    raw = claude(usage={"input_tokens": 100, "output_tokens": 50})          # 캐시 필드 미보고
    u = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=raw)).send(b"{}").usage
    assert u.uncached_input_tokens == 100 and u.input_tokens is None and u.cache_read_input_tokens is None
    u = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=claude(usage=None))).send(b"{}").usage
    assert u.usage_source == P.USAGE_NONE and u.input_tokens is None and u.output_tokens is None


def test_claude_truncated_and_refusal(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    r = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=claude(stop="max_tokens"))).send(b"{}")
    assert r.finish_reason == "length" and r.provider_stop_reason == "max_tokens"
    raw = claude([], stop="refusal", details={"type": "refusal", "category": "cyber",
                                              "explanation": SECRET_BODY})
    r = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=raw)).send(b"{}")
    assert r.refusal == "refusal:cyber" and SECRET_BODY not in repr(r)
    r = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=claude(stop="refusal", details=None))).send(b"{}")
    assert r.refusal == "refusal"                                     # stop_details 없음도 거부
    for stop, finish in (("tool_use", "tool_use"), ("pause_turn", "pause_turn"), (None, "missing"),
                         ("Weird Value!", "unknown")):
        r = P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=claude(stop=stop))).send(b"{}")
        assert r.finish_reason == finish and r.finish_reason not in (None, "stop")


@pytest.mark.parametrize("raw", [
    b"not json", b"\xff\xfe", json.dumps([1]).encode(),
    claude(type="error"), claude(role="user"), claude(content="text"),
    claude([{"type": "text", "text": 5}]), claude([{"text": "x"}]), claude(stop=7),
    json.dumps({"type": "message", "role": "assistant", "secret": SECRET_BODY}).encode()])
def test_claude_malformed_structure(monkeypatch, raw):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    with pytest.raises(P.ProviderError) as ei:
        P.AnthropicProvider("m-1", transport=ClaudeRecorder(raw=raw)).send(b"{}")
    assert ei.value.kind == "malformed_response" and SECRET_BODY not in str(ei.value)


def test_claude_api_key_missing_blocks_before_transport(monkeypatch):
    monkeypatch.delenv(P.ANTHROPIC_API_KEY_ENV, raising=False)
    monkeypatch.setenv(P.API_KEY_ENV, FAKE_KEY)                       # OpenAI 키로 대신하지 않는다
    rec = ClaudeRecorder(raw=claude())
    with pytest.raises(P.ProviderError) as ei:
        P.AnthropicProvider("m-1", transport=rec).send(b"{}")
    assert ei.value.kind == "config" and rec.calls == [] and P.ANTHROPIC_API_KEY_ENV in str(ei.value)


@pytest.mark.parametrize("status, kind", [(401, "auth"), (403, "permission"), (429, "rate_limit"), (408, "timeout"),
                                          (504, "timeout"), (500, "server"), (529, "server"), (400, "bad_request"),
                                          (404, "bad_request"), (413, "bad_request")])
def test_claude_http_errors_without_body_or_key(monkeypatch, status, kind):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    rec = ClaudeRecorder(status=status, raw=SECRET_BODY.encode())
    with pytest.raises(P.ProviderError) as ei:
        P.AnthropicProvider("m-1", transport=rec).send(b"{}")
    assert ei.value.kind == kind and ei.value.status == status and len(rec.calls) == 1   # 재시도 없음
    assert CLAUDE_KEY not in str(ei.value) and SECRET_BODY not in str(ei.value)


def test_claude_timeout_network_and_too_large(monkeypatch):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    for exc in (P.ProviderError("timeout"), P.ProviderError("network", "OSError")):
        rec = ClaudeRecorder(exc=exc)
        with pytest.raises(P.ProviderError) as ei:
            P.AnthropicProvider("m-1", transport=rec).send(b"{}")
        assert ei.value.kind == exc.kind and len(rec.calls) == 1
    with pytest.raises(P.ProviderError) as ei:
        P.AnthropicProvider("m-1", max_response_bytes=50, transport=ClaudeRecorder(raw=claude())).send(b"{}")
    assert ei.value.kind == "response_too_large"


def test_claude_default_transport_cannot_reach_network(monkeypatch, net_guard):
    monkeypatch.setenv(P.ANTHROPIC_API_KEY_ENV, CLAUDE_KEY)
    with pytest.raises(P.ProviderError) as ei:
        P.AnthropicProvider("m-1", timeout=2).send(b"{}")
    assert ei.value.kind in ("network", "timeout") and net_guard, "guard must have intercepted the attempt"
    assert CLAUDE_KEY not in str(ei.value)


# ---------- (Phase 6 M2) D 방식 Mock ----------

def code_body() -> bytes:
    code = {"ref": "F001.code1", "path": "tests/t.py", "side": "test", "scope_range": [1, 3],
            "segments": [{"start": 1, "end": 3, "lines": ["def test_a():", "", "    assert 1 == 2"]}],
            "omitted_line_ranges": [], "focus_lines": [3]}
    data = {"failures": [{"failure_id": "F001", "nodeid": "tests/t.py::test_a",
                          "events": [{"ref": "F001.event1", "message": "assert 1 == 2"}], "code": [code]}]}
    user = f"head\n{P.DATA_BEGIN}\n{json.dumps(data)}\n{P.DATA_END}\n"
    return P.build_chat_body("mock-model", "sys", user, 100)


def test_mock_code_ok_is_deterministic_and_uses_focus_line(net_guard):
    mp = P.MockCodeProvider()
    r1, r2 = mp.send(code_body()), mp.send(code_body())
    assert r1.text == r2.text and mp.calls == 2 and net_guard == [] and r1.usage.usage_source == P.USAGE_MOCK
    a = json.loads(r1.text)["analyses"][0]
    assert a["evidence"][1] == {"ref": "F001.code1", "line_start": 3, "line_end": 3, "quote": "assert 1 == 2"}
    assert a["fix_proposals"][0]["side"] == "test" and a["retest"] == {
        "scope": "failed_only", "nodeids": ["tests/t.py::test_a"], "rationale": a["retest"]["rationale"]}
    assert P.MOCK_TAG in a["observed_failure"]


def test_mock_code_scenarios_are_separate_from_c():
    assert "forged_target" in P.MOCK_CODE_SCENARIOS and "forged_target" not in P.MOCK_SCENARIOS
    with pytest.raises(P.ProviderError):
        P.MockCodeProvider(scenario="bad_evidence")                 # C 전용 시나리오는 D Mock 에 없다
    with pytest.raises(P.ProviderError):
        P.MockCodeProvider(scenario="nope")


@pytest.mark.parametrize("scenario,kind", [("timeout", "timeout"), ("auth_error", "auth"),
                                           ("rate_limit", "rate_limit"), ("server_error", "server")])
def test_mock_code_error_scenarios(scenario, kind):
    with pytest.raises(P.ProviderError) as e:
        P.MockCodeProvider(scenario=scenario).send(code_body())
    assert e.value.kind == kind


def test_mock_code_unparseable_body_gives_empty_analyses():
    assert json.loads(P.MockCodeProvider().send(b"not json").text) == {"analyses": []}
