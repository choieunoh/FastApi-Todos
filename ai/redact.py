"""(agentic-devops Phase 2) 민감정보 마스킹 — 정규식 기반, 표준 라이브러리만 쓴다.

- redact_text(text, stats): 문자열 하나를 마스킹한다. 같은 입력에 다시 적용해도 결과가 같다(멱등).
- redact_obj(obj, stats): dict·list 안의 모든 문자열(키 포함)을 마스킹한다.
- PathScrubber: 알려진 절대 경로 접두어(실행 폴더·저장소·홈·Python·임시 폴더)를 <run> 같은 자리표시자로 바꾼다.
- 통계(RedactionStats)에는 유형별 건수만 남기고 원래 값은 남기지 않는다.
- 처리 중 예외는 RedactionError 로 바꾸어 던진다. 메시지·예외 연결에 원문을 담지 않는다(from None).

한계(ai/README.md "Phase 2 마스킹 정책"): 정규식이 아는 형태만 찾는다. 모든 민감정보 제거를 보장하지 않는다.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

MARK = "[REDACTED]"
USER_MARK = "[USER]"
EMAIL_MARK = "[EMAIL]"
IP_MARK = "[IP]"


class RedactionError(Exception):
    """마스킹 실패. 원문을 담지 않는다."""


class RedactionStats:
    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    def add(self, kind: str, n: int = 1) -> None:
        if n:
            self.counts[kind] += n

    def merge(self, other: "RedactionStats") -> None:
        self.counts.update(other.counts)

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def as_dict(self) -> dict[str, int]:
        return dict(sorted(self.counts.items()))


# ---------- 민감한 키 이름 ----------
_SUBSTR = ("password", "passwd", "passphrase", "secret", "token", "csrf", "xsrf", "credential", "apikey",
           "privatekey", "accesskey", "sessionid", "sessionkey", "sessid", "authkey", "signature", "cookie")
_KEY_QUALIFIERS = {"auth", "api", "access", "private", "secret", "failure", "signing", "encryption", "session",
                   "master", "client"}
_ALLOW = {"tokens", "max_tokens", "input_tokens", "output_tokens", "total_tokens", "token_count", "token_type"}
_HANDLED_ELSEWHERE = {"authorization", "proxy-authorization", "cookie", "set-cookie"}   # 아래 전용 규칙이 처리


def is_sensitive_key(key: str) -> bool:
    norm = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
    if not norm or norm in _ALLOW or norm.endswith("_tokens"):
        return False
    compact = norm.replace("_", "")
    segs = set(norm.split("_"))
    if any(word in compact for word in _SUBSTR):
        return True
    if segs & {"session", "pwd", "pass"}:
        return True
    return "key" in segs and bool(segs & _KEY_QUALIFIERS)


def _already(value: str) -> bool:
    v = value.strip("\"'\\ ")
    return v.startswith("[REDACTED") or v in (USER_MARK, EMAIL_MARK, IP_MARK)


# ---------- 규칙 ----------
_PEM = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----.*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)", re.S)
_AUTH = re.compile(r"(?i)(?<![\w-])(?P<name>(?:proxy-)?authorization)(?P<sep>[\"']?[ \t]*[:=][ \t]*[\"']?)"
                   r"(?:(?P<scheme>bearer|basic|token|digest|negotiate)[ \t]+)?(?P<val>[^\s\"',;]+)")
_COOKIE = re.compile(r"(?i)(?<![\w-])(?P<name>set-cookie|cookie)(?P<sep>[\"']?[ \t]*:[ \t]*[\"']?)(?P<val>[^\r\n\"']+)")
_BEARER = re.compile(r"(?i)\b(?P<scheme>bearer)[ \t]+(?P<val>[A-Za-z0-9\-._~+/]{8,}=*)")
_URL_CRED = re.compile(r"(?i)\b(?P<scheme>[a-z][a-z0-9+.\-]*://)(?P<user>[^\s/:@\"'<>]+):(?P<pw>[^\s@/\"'<>]*)@")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")
_PREFIXED_KEY = re.compile(r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                           r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})")
_ARGON2 = re.compile(r"\$argon2(?:id|i|d)\$[A-Za-z0-9+/=$,.\-]+")
_QKV = re.compile(r"(?P<q>[\"'])(?P<key>[A-Za-z0-9_.\- ]{1,64})(?P=q)(?P<sep>[ \t]*[:=][ \t]*)"
                  r"(?P<val>\"(?:[^\"\\\r\n]|\\.)*\"|'(?:[^'\\\r\n]|\\.)*'|[^\s,}\])]+)")
_ESC_QKV = re.compile(r"\\\"(?P<key>[A-Za-z0-9_.\-]{1,64})\\\"(?P<sep>[ \t]*:[ \t]*)\\\"(?P<val>(?:[^\\\r\n]|\\(?!\"))*)\\\"")
_ENC_QKV = re.compile(r"(?i)%22(?P<key>[A-Za-z0-9_.\-]{1,64})%22(?P<sep>(?:%20)*%3A(?:%20)*)%22(?P<val>(?:(?!%22)[^\s&])*)%22")
_KV = re.compile(r"(?<![\w%.\-/])(?P<key>[A-Za-z_][A-Za-z0-9_.\-]{0,63})(?P<sep>[ \t]*(?:=|%3[Dd])[ \t]*|:[ \t]+)"
                 r"(?P<val>\"[^\"\r\n]*\"|'[^'\r\n]*'|(?:(?!%26)[^\s&;,\"'<>)\]}])+)")
_WIN_HOME = re.compile(r"(?i)(?P<pre>\b[A-Z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/))(?P<user>[^\\/\s\"'<>|:*?]+)")
_NIX_HOME = re.compile(r"(?P<pre>(?<![\w.])/(?:home|Users)/)(?P<user>[^/\s\"'<>]+)")
_PYTEST_OF = re.compile(r"(?P<pre>pytest-of-)(?P<user>[^\\/\s\"'<>]+)")
_EMAIL = re.compile(r"(?<![\w.+%-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])")
_PUBLIC_HOME_NAMES = {"public", "default", "all users", "default user"}


def _rule_pem(text: str, st: RedactionStats) -> str:
    text, n = _PEM.subn("[REDACTED_PRIVATE_KEY]", text)
    st.add("private_key", n)
    return text


def _rule_auth(text: str, st: RedactionStats) -> str:
    def repl(m: re.Match) -> str:
        if _already(m["val"]):
            return m[0]
        st.add("authorization")
        scheme = f"{m['scheme']} " if m["scheme"] else ""
        return f"{m['name']}{m['sep']}{scheme}{MARK}"
    return _AUTH.sub(repl, text)


def _rule_cookie(text: str, st: RedactionStats) -> str:
    def repl(m: re.Match) -> str:
        if _already(m["val"]):
            return m[0]
        st.add("cookie")
        return f"{m['name']}{m['sep']}{MARK}"
    return _COOKIE.sub(repl, text)


def _rule_bearer(text: str, st: RedactionStats) -> str:
    def repl(m: re.Match) -> str:
        st.add("bearer_token")
        return f"{m['scheme']} {MARK}"
    return _BEARER.sub(repl, text)


def _rule_url_cred(text: str, st: RedactionStats) -> str:
    def repl(m: re.Match) -> str:
        if not m["pw"] or _already(m["pw"]):
            return m[0]
        st.add("url_credential")
        return f"{m['scheme']}{m['user']}:{MARK}@"
    return _URL_CRED.sub(repl, text)


def _simple(pattern: re.Pattern, kind: str, mark: str = MARK) -> Callable[[str, RedactionStats], str]:
    def rule(text: str, st: RedactionStats) -> str:
        text, n = pattern.subn(mark, text)
        st.add(kind, n)
        return text
    return rule


def _kv_rule(pattern: re.Pattern, kind: str) -> Callable[[str, RedactionStats], str]:
    # re.sub 대신 직접 훑는다: 민감하지 않은 키는 키·구분자만 지나가고 값은 다시 검사한다
    # (예: body=password%3D... 의 안쪽 password 를 놓치지 않게)
    def rule(text: str, st: RedactionStats) -> str:
        out: list[str] = []
        pos = 0
        while True:
            m = pattern.search(text, pos)
            if m is None:
                out.append(text[pos:])
                return "".join(out)
            key, val = m["key"], m["val"]
            core = val.strip("\"'\\")
            sensitive = key.strip().lower() not in _HANDLED_ELSEWHERE and is_sensitive_key(key)
            if not sensitive or not core or core.lower() in ("null", "none", "true", "false") or _already(val):
                skip_to = max(m.end("sep"), m.start() + 1)
                out.append(text[pos:skip_to])
                pos = skip_to
                continue
            st.add(kind)
            quote = val[0] if val[:1] in ("\"", "'") and val[-1:] == val[:1] and len(val) >= 2 else ""
            out.append(text[pos:m.start("val")] + f"{quote}{MARK}{quote}")
            pos = m.end("val")
    return rule


def _home_rule(pattern: re.Pattern) -> Callable[[str, RedactionStats], str]:
    def rule(text: str, st: RedactionStats) -> str:
        def repl(m: re.Match) -> str:
            user = m["user"]
            if user == USER_MARK or user.lower() in _PUBLIC_HOME_NAMES:
                return m[0]
            st.add("home_path")
            return f"{m['pre']}{USER_MARK}"
        return pattern.sub(repl, text)
    return rule


def _rule_ip(text: str, st: RedactionStats) -> str:
    def repl(m: re.Match) -> str:
        ip = m[0]
        if ip.startswith("127.") or ip in ("0.0.0.0", "255.255.255.255"):
            return ip
        st.add("ip_address")
        return IP_MARK
    return _IPV4.sub(repl, text)


_RULES: tuple[Callable[[str, RedactionStats], str], ...] = (
    _rule_pem,
    _rule_auth,
    _rule_cookie,
    _rule_bearer,
    _rule_url_cred,
    _simple(_JWT, "jwt"),
    _simple(_PREFIXED_KEY, "api_key"),
    _simple(_ARGON2, "password_hash"),
    _kv_rule(_ESC_QKV, "secret_value"),
    _kv_rule(_ENC_QKV, "secret_value"),
    _kv_rule(_QKV, "secret_value"),
    _kv_rule(_KV, "secret_value"),
    _home_rule(_WIN_HOME),
    _home_rule(_NIX_HOME),
    _home_rule(_PYTEST_OF),
    _simple(_EMAIL, "email", EMAIL_MARK),
    _rule_ip,
)


def redact_text(text: str, stats: RedactionStats | None = None) -> str:
    if not isinstance(text, str):
        raise RedactionError("redaction input is not a string")
    st = stats if stats is not None else RedactionStats()
    try:
        for rule in _RULES:
            text = rule(text, st)
    except Exception as exc:                                     # noqa: BLE001 — 원문 없이 종류만 알린다
        raise RedactionError(f"redaction failed ({type(exc).__name__})") from None
    return text


def redact_obj(obj: Any, stats: RedactionStats | None = None) -> Any:
    st = stats if stats is not None else RedactionStats()
    if isinstance(obj, str):
        return redact_text(obj, st)
    if isinstance(obj, dict):
        return {(redact_text(k, st) if isinstance(k, str) else k): redact_obj(v, st) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, st) for v in obj]
    return obj


class PathScrubber:
    """알려진 절대 경로 접두어를 자리표시자로 바꾼다(긴 것부터, 슬래시·역슬래시·이중 역슬래시 표기 모두)."""

    def __init__(self, prefixes: Iterable[tuple[str, str]]) -> None:
        variants: dict[str, str] = {}
        for raw, label in prefixes:
            if not raw or len(raw) < 4:
                continue
            base = raw.rstrip("\\/")
            for form in (base, base.replace("\\", "/"), base.replace("/", "\\"), base.replace("\\", "\\\\"),
                         base.replace("/", "\\\\")):
                variants.setdefault(form, label)
        ordered = sorted(variants, key=len, reverse=True)
        self._labels = {v.lower(): variants[v] for v in ordered}
        self._pattern = re.compile("|".join(re.escape(v) for v in ordered), re.I) if ordered else None

    def scrub(self, text: str, stats: RedactionStats | None = None) -> str:
        if self._pattern is None:
            return text
        st = stats if stats is not None else RedactionStats()

        def repl(m: re.Match) -> str:
            st.add("local_path")
            return self._labels[m[0].lower()]
        try:
            return self._pattern.sub(repl, text)
        except Exception as exc:                                 # noqa: BLE001
            raise RedactionError(f"path scrub failed ({type(exc).__name__})") from None
