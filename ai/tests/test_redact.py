"""ai.redact 단위 테스트 — 합성 비밀값만 쓴다(실제 값 아님)."""
import pytest

from ai import redact as R
from ai.redact import MARK, PathScrubber, RedactionError, RedactionStats, redact_obj, redact_text

SECRET = "SyntheticS3cretValue123"


def red(text: str) -> tuple[str, RedactionStats]:
    st = RedactionStats()
    return redact_text(text, st), st


@pytest.mark.parametrize("text, expected", [
    (f"Authorization: Bearer {SECRET}", f"Authorization: Bearer {MARK}"),
    (f"authorization: bearer {SECRET}", f"authorization: bearer {MARK}"),
    (f"AUTHORIZATION: Basic {SECRET}", f"AUTHORIZATION: Basic {MARK}"),
    (f'{{"Authorization": "Bearer {SECRET}"}}', f'{{"Authorization": "Bearer {MARK}"}}'),
    (f"Proxy-Authorization: {SECRET}", f"Proxy-Authorization: {MARK}"),
    (f"sent with bearer {SECRET} header", f"sent with bearer {MARK} header"),
])
def test_authorization_and_bearer(text, expected):
    out, st = red(text)
    assert out == expected and SECRET not in out and st.total >= 1


@pytest.mark.parametrize("text", [
    f"Cookie: todo_session={SECRET}; theme=dark",
    f"set-cookie: todo_session={SECRET}; HttpOnly; Path=/",
    f"SET-COOKIE: a={SECRET}",
    f"{{'cookie': 'todo_session={SECRET}'}}",
    f"todo_session={SECRET}",
])
def test_cookie_and_session(text):
    out, st = red(text)
    assert SECRET not in out and MARK in out and st.total >= 1


@pytest.mark.parametrize("text", [
    f"X-CSRF-Token: {SECRET}",
    f"x-csrf-token: {SECRET}",
    f'{{"csrf_token": "{SECRET}"}}',
    f"csrf_token={SECRET}&next=/todos",
    f"X-XSRF-TOKEN={SECRET}",
])
def test_csrf(text):
    out, _ = red(text)
    assert SECRET not in out and MARK in out


@pytest.mark.parametrize("text", [
    f"password={SECRET}",
    f"PASSWORD = {SECRET}",
    f'{{"password": "{SECRET}", "username": "probe_user"}}',
    f"{{'new_password': '{SECRET}'}}",
    f'{{\\"password\\": \\"{SECRET}\\"}}',                             # 문자열 안에 이스케이프된 JSON
    f"/login?user=probe&password={SECRET}&next=%2Ftodos",
    f"body=password%3D{SECRET}%26user%3Dprobe",
    f"%22password%22%3A%22{SECRET}%22",
    f"DB_PASSWORD: {SECRET}",
    f"AUTH_FAILURE_KEY={SECRET}",
    f"api_key={SECRET}",
    f"X-Api-Key: {SECRET}",
    f'"client_secret": "{SECRET}"',
    f"token_hash={SECRET}",
])
def test_passwords_and_keys(text):
    out, _ = red(text)
    assert SECRET not in out and MARK in out


def test_password_query_keeps_other_params():
    out, _ = red(f"GET /login?password={SECRET}&next=/todos&page=2")
    assert out == f"GET /login?password={MARK}&next=/todos&page=2"


@pytest.mark.parametrize("token", ["sk-" + "a" * 32, "sk-ant-" + "b" * 30, "ghp_" + "c" * 36, "AKIA" + "D" * 16,
                                   "xoxb-" + "1" * 20, "eyJhbGciOi.eyJzdWIiOiIx.c2lnbmF0dXJl"])
def test_known_token_shapes(token):
    out, _ = red(f"value {token} here")
    assert token not in out and MARK in out


def test_database_url_password_only():
    out, st = red(f"postgresql+psycopg://todo_app:{SECRET}@db:5432/todo_jmeter")
    assert out == f"postgresql+psycopg://todo_app:{MARK}@db:5432/todo_jmeter" and st.counts["url_credential"] == 1
    plain = "postgresql://todo_test_user@127.0.0.1:5433/todo_test"
    assert red(plain)[0] == plain                                     # 비밀번호 없는 URL 은 그대로


def test_argon2_hash_and_private_key_multiline():
    text = ("hash=$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA\n-----BEGIN PRIVATE KEY-----\n"
            f"{SECRET}\nMIIEvQ\n-----END PRIVATE KEY-----\nafter")
    out, st = red(text)
    assert SECRET not in out and "aGFzaA" not in out and out.endswith("after")
    assert st.counts["private_key"] == 1


def test_home_paths_email_ip():
    text = (r"C:\Users\someone\AppData\Local\Temp\pytest-of-someone\x.py " "C:\\\\Users\\\\someone\\\\x "
            "/home/someone/app /Users/someone/app mail probe.user@example.com from 10.1.2.3 to 127.0.0.1")
    out, _ = red(text)
    assert "someone" not in out and "probe.user@example.com" not in out and "10.1.2.3" not in out
    assert "127.0.0.1" in out and R.USER_MARK in out and R.EMAIL_MARK in out and R.IP_MARK in out


@pytest.mark.parametrize("text", [
    '127.0.0.1 - "GET /todos HTTP/1.1" 401 0.003s',
    'ACCESS pid=1234 127.0.0.1 - "POST /auth/login HTTP/1.1" 429 0.010s',
    "AssertionError: assert 401 == 200",
    r"tests\test_artifact_probe.py:29: AssertionError",
    "의도한 프로브 실패 (익명 GET /todos)",
    "auth_failure_key_public_fallback app_env=test",
    "sessions=0 users=1 token_count=5 max_tokens=1000",
    "http://127.0.0.1:5001/auth/me",
    "Locator expected to be visible: get_by_test_id(\"probe-missing-element\")",
    "failed on setup with \"RuntimeError: boom\"",
    "Version 8.0.0 · timeout 1000ms",
])
def test_preserves_analysis_information(text):
    out, st = red(text)
    assert out == text and st.total == 0


def test_idempotent_and_stats_hold_no_values():
    text = (f"Authorization: Bearer {SECRET}\nCookie: s={SECRET}\npassword={SECRET}\n"
            f"postgresql://u:{SECRET}@h/db C:\\Users\\someone\\x")
    once, st1 = red(text)
    twice, st2 = red(once)
    assert once == twice and st2.total == 0 and st1.total >= 5
    assert SECRET not in repr(st1.as_dict()) and "someone" not in repr(st1.as_dict())


def test_redact_obj_nested_keys_and_values():
    obj = {"a": [f"password={SECRET}", {"k": f"Cookie: {SECRET}"}], f"token={SECRET}": 1, "n": 3}
    out = redact_obj(obj)
    assert SECRET not in repr(out) and out["n"] == 3


def test_failure_raises_without_content(monkeypatch):
    def boom(text, st):
        raise ValueError(text)                                         # 원문을 담은 예외
    monkeypatch.setattr(R, "_RULES", (boom,))
    with pytest.raises(RedactionError) as info:
        redact_text(f"password={SECRET}")
    assert SECRET not in str(info.value) and info.value.__cause__ is None and info.value.__suppress_context__


def test_non_string_rejected():
    with pytest.raises(RedactionError):
        redact_text(b"bytes")                                          # type: ignore[arg-type]


def test_path_scrubber_variants():
    sc = PathScrubber([(r"C:\Work\Repo\run", "<run>"), (r"C:\Work\Repo", "<cwd>")])
    text = r"C:\Work\Repo\run\logs\a.log C:/Work/Repo/x.py c:\\work\\repo\\y C:\Other"
    st = RedactionStats()
    out = sc.scrub(text, st)
    assert out == r"<run>\logs\a.log <cwd>/x.py <cwd>\\y C:\Other" and st.counts["local_path"] == 3
