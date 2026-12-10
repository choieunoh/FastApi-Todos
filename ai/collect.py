"""(agentic-devops Phase 2) 테스트 실패 증빙 수집기 — Phase 1 실행 폴더를 AI 분석용 JSON 으로 바꾼다.

    python -m ai.collect --run-dir fastapi-app/test-results/phase1/03-artifact-probe \
                         --output  fastapi-app/test-results/phase2/03-json/failure_context.json

입력(실행 폴더, 읽기만 한다): junit/results.xml, logs/<safe_name>/*.log, playwright/<slug>/*
출력: UTF-8 JSON 하나(스키마는 ai/README.md "Phase 2"). 외부 입력에서 온 문자열은 모두 경로 정리 → 마스킹을 거친다.
종료 코드: 0 수집 성공(테스트 실패 여부와 무관) / 2 입력 오류 / 3 출력 경로 오류 / 4 출력 크기 초과 / 5 내부 오류.
외부 서비스 호출·새 패키지 없음. trace.zip·스크린샷은 열지 않고 존재·크기만 기록한다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import sysconfig
import tempfile
import xml.etree.ElementTree as ET
from xml.parsers import expat
from collections import Counter
from dataclasses import asdict, dataclass, fields
from pathlib import Path, PurePosixPath

from ai.redact import PathScrubber, RedactionError, RedactionStats, redact_obj, redact_text

SCHEMA_VERSION = "1.0"
EXIT_OK, EXIT_INPUT, EXIT_OUTPUT, EXIT_SIZE, EXIT_INTERNAL = 0, 2, 3, 4, 5
MAX_INVENTORY_FILES = 50_000                      # 실행 폴더 안 파일 수 상한 (넘으면 입력 오류)
REDACTION_FAILED = "[REDACTION_FAILED]"


@dataclass(frozen=True)
class Limits:
    max_xml_bytes: int = 10 * 1024 * 1024          # Phase 1 회귀 1167건 XML ≈ 136 KiB → 약 70배 여유
    max_message_chars: int = 2_000                 # 실패 메시지 앞부분
    max_trace_chars: int = 8_000                   # 스택: 앞 1/4 + 뒤 3/4 (마지막 위치 줄 보존)
    max_log_read_bytes: int = 2 * 1024 * 1024      # 로그 파일 하나 읽기 상한 (server_logs 보관 상한 1 MiB + 헤더)
    max_log_chars: int = 16_000                    # 테스트·원본별 로그 본문: 앞 1/4 + 뒤 3/4
    max_failures: int = 50                         # 상세를 담을 실패 testcase 수
    max_output_bytes: int = 1024 * 1024            # 최종 JSON


class CollectorError(Exception):
    def __init__(self, code: str, exit_code: int, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.exit_code, self.detail = code, exit_code, detail


# ---------- 이름 규칙 (Phase 1 구현과 같아야 한다 — ai/tests 가 실제 구현과 비교한다) ----------

def server_log_dir_name(nodeid: str) -> str:
    # fastapi-app/tests/server_logs.py safe_name
    return re.sub(r"[^A-Za-z0-9._-]+", "-", nodeid).strip("-.")[:150] or "test"


def playwright_dir_name(nodeid: str) -> str | None:
    # pytest-playwright 0.10.0: _truncate_file_name(slugify(nodeid)), python-slugify 9.1.3 기본값.
    # ASCII 가 아니거나 '&'(HTML 엔티티 해석)가 있으면 같은 결과를 보장할 수 없어 None
    if not nodeid.isascii() or "&" in nodeid:
        return None
    text = nodeid.replace("'", "-").lower()
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"[^-a-zA-Z0-9]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    if len(text) >= 256:
        text = f"{text[:100]}-{hashlib.sha256(text.encode()).hexdigest()[:7]}-{text[-100:]}"
    return text


def nodeid_candidates(classname: str, name: str) -> list[str]:
    # pytest junitxml 의 mangle_test_address 를 거꾸로: "tests.test_m.TestK" + "t[p]" → 모듈 경계 후보마다 nodeid 하나
    parts = [p for p in classname.split(".") if p]
    if not name:
        return []
    if not parts:
        return [name]
    out = []
    for i in range(len(parts), 0, -1):
        out.append("::".join(["/".join(parts[:i]) + ".py", *parts[i:], name]))
    return out


# ---------- 안전한 파일 접근 ----------

def _is_link(entry: os.DirEntry) -> bool:
    try:
        return entry.is_symlink() or bool(getattr(entry, "is_junction", lambda: False)())
    except OSError:
        return True


def inventory(root: Path) -> tuple[dict[str, int], int]:
    """실행 폴더 안의 일반 파일 {POSIX 상대 경로: 크기}. 링크·정션은 따라가지 않고 건너뛴 수를 센다."""
    files: dict[str, int] = {}
    skipped = 0
    stack = [(root, PurePosixPath())]
    while stack:
        folder, rel = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            skipped += 1
            continue
        for entry in entries:
            if _is_link(entry):
                skipped += 1
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((Path(entry.path), rel / entry.name))
                elif entry.is_file(follow_symlinks=False):
                    files[str(rel / entry.name)] = entry.stat(follow_symlinks=False).st_size
                    if len(files) > MAX_INVENTORY_FILES:
                        raise CollectorError("too_many_files", EXIT_INPUT, f"> {MAX_INVENTORY_FILES}")
            except OSError:
                skipped += 1
    return files, skipped


def read_inside(root: Path, rel: str, limit: int) -> bytes:
    """목록에 있던 상대 경로만, 실제 위치가 실행 폴더 안이고 링크가 아닐 때만 읽는다. limit+1 바이트까지."""
    path = root.joinpath(*PurePosixPath(rel).parts)
    if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root):
        raise CollectorError("path_outside_run_dir", EXIT_INPUT, rel)
    with open(path, "rb") as f:
        return f.read(limit + 1)


# ---------- 텍스트 정리 ----------

class Cleaner:
    """외부 입력 문자열 → 경로 정리 → 마스킹 → 길이 제한. 통계만 모은다."""

    def __init__(self, scrubber: PathScrubber) -> None:
        self.scrubber = scrubber
        self.redaction = RedactionStats()
        self.failed_fields = 0
        self.truncated_fields = 0
        self.chars_omitted = 0

    def text(self, raw: str, limit: int | None = None, *, head_only: bool = False) -> tuple[str, dict]:
        try:
            out = redact_text(self.scrubber.scrub(raw, self.redaction), self.redaction)
        except RedactionError:
            self.failed_fields += 1
            return REDACTION_FAILED, {"truncated": False, "original_chars": len(raw)}
        info = {"truncated": False, "original_chars": len(out)}
        if limit is not None and len(out) > limit:
            omitted = len(out) - limit
            if head_only:
                out = out[:limit] + f" ... [truncated {omitted} chars]"
            else:
                head = limit // 4
                out = out[:head] + f"\n... [truncated {omitted} chars] ...\n" + out[len(out) - (limit - head):]
            info["truncated"] = True
            self.truncated_fields += 1
            self.chars_omitted += omitted
        return out, info

    def short(self, raw: str) -> str:
        return self.text(raw)[0]


# ---------- JUnit XML ----------

_DTD = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.I)
_LOCATION = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:\r\n]*?\.py):(?P<line>\d+): (?P<exc>[A-Za-z_][\w.]*)\s*$")
_ERROR_PHASE = re.compile(r"^failed on (?P<phase>setup|teardown|call) with \"?(?P<exc>[A-Za-z_][\w.]*)?")
_EXC_TOKEN = re.compile(r"^\s*(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning|Failed|Failure))\b")


_UTF8_BOM = b"\xef\xbb\xbf"
_OTHER_BOMS = (b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00", b"\xfe\xff", b"\xff\xfe")   # UTF-32 BE/LE, UTF-16 BE/LE
_XML_DECL_ENCODING = re.compile(r"\A<\?xml\b[^>]*?\bencoding\s*=\s*[\"']([^\"']*)[\"']")


class _DeclRejected(Exception):
    """pyexpat 처리기에서 DOCTYPE·ENTITY 선언을 만나면 즉시 중단한다."""


def _reject_decl(*_args) -> None:
    raise _DeclRejected


def _validate_junit_bytes(data: bytes) -> bytes:
    """UTF-8(BOM 선택)만 허용하고, 파서 수준에서 DOCTYPE·ENTITY 를 거부한 뒤 BOM 을 뺀 바이트를 돌려준다.
    이 검증을 통과한 바이트만 ElementTree 로 다시 파싱한다. 오류 상세에는 위치·코드만 넣는다."""
    if data.startswith(_UTF8_BOM):
        data = data[len(_UTF8_BOM):]
    elif data.startswith(_OTHER_BOMS):
        raise CollectorError("junit_encoding_not_allowed", EXIT_INPUT, "only UTF-8 is allowed")
    if b"\x00" in data:                                    # BOM 없는 UTF-16/32 등
        raise CollectorError("junit_encoding_not_allowed", EXIT_INPUT, "NUL byte in input")
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise CollectorError("junit_encoding_invalid", EXIT_INPUT, f"invalid UTF-8 at byte {exc.start}") from None
    m = _XML_DECL_ENCODING.match(text)
    if m and m.group(1).strip().lower() not in ("utf-8", "utf8"):
        raise CollectorError("junit_encoding_not_allowed", EXIT_INPUT, "declared encoding is not UTF-8")
    if _DTD.search(data):                                  # 빠른 사전 검사 (UTF-8 확인 뒤라 유효)
        raise CollectorError("junit_dtd_not_allowed", EXIT_INPUT)
    p = expat.ParserCreate("UTF-8")                      # 선언과 무관하게 UTF-8 로 해석
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    p.StartDoctypeDeclHandler = _reject_decl
    p.EntityDeclHandler = _reject_decl
    p.UnparsedEntityDeclHandler = _reject_decl
    p.ExternalEntityRefHandler = _reject_decl              # 외부 엔티티는 읽지 않는다
    try:
        p.Parse(data, True)
    except _DeclRejected:
        raise CollectorError("junit_dtd_not_allowed", EXIT_INPUT) from None
    except expat.ExpatError as exc:
        raise CollectorError("junit_parse_error", EXIT_INPUT, f"line {exc.lineno}, column {exc.offset}") from None
    return data


def parse_junit(data: bytes) -> ET.Element:
    data = _validate_junit_bytes(data)
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        line, col = getattr(exc, "position", (0, 0))
        raise CollectorError("junit_parse_error", EXIT_INPUT, f"line {line}, column {col}") from None
    except ValueError:                                     # XML 디코딩 단계의 ValueError 만 (이 호출에 한정)
        raise CollectorError("junit_parse_error", EXIT_INPUT, "decode error") from None


def _float(value: str | None) -> float | None:
    try:
        return round(float(value), 3) if value not in (None, "") else None
    except ValueError:
        return None


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _phase(kind: str, message: str) -> tuple[str, str]:
    if kind == "failure":
        return "call", "junit_failure_element"           # pytest 는 call 단계 실패만 <failure> 로 쓴다
    m = _ERROR_PHASE.match(message)
    if m:
        return m["phase"], "junit_error_message"
    if message.startswith("collection failure"):
        return "collect", "junit_error_message"
    return "unknown", "none"


def _location(trace: str) -> dict | None:
    for line in reversed(trace.splitlines()):
        m = _LOCATION.match(line.strip())
        if m:
            return {"file": m["file"].replace("\\", "/"), "line": int(m["line"]), "exception": m["exc"]}
    return None


def _exception_type(kind: str, message: str, location: dict | None) -> str:
    if location:
        return location["exception"]
    if kind == "error":
        m = _ERROR_PHASE.match(message)
        if m and m["exc"]:
            return m["exc"]
    m = _EXC_TOKEN.match(message)
    return m["exc"] if m else "unknown"


# ---------- 로그 ----------

_ACCESS_PREFIXED = re.compile(r"^ACCESS pid=\d+ (?P<payload>.+)$")
_ACCESS_PAYLOAD = re.compile(r'^\S+ - "[A-Z]+ \S+ HTTP/\d\.\d" \d{3} \d+\.\d{3}s$')


def dedupe_access_lines(lines: list[str]) -> tuple[list[str], int]:
    """pg_harness 서버의 이중 기록만 줄인다: 'ACCESS pid=N <원문>' 바로 다음 줄이 정확히 같은 <원문>(접근 로그 형식)일 때
    다음 줄 하나만 뺀다. 실제로 반복된 요청은 쌍이 따로 있으므로 합쳐지지 않는다. 조건이 아니면 그대로 둔다."""
    out: list[str] = []
    removed = i = 0
    while i < len(lines):
        m = _ACCESS_PREFIXED.match(lines[i])
        if (m and i + 1 < len(lines) and lines[i + 1] == m["payload"]
                and _ACCESS_PAYLOAD.match(m["payload"])):
            out.append(lines[i])
            removed += 1
            i += 2
            continue
        out.append(lines[i])
        i += 1
    return out, removed


def split_log_header(text: str) -> tuple[dict[str, str], list[str]]:
    lines = text.splitlines()
    header: dict[str, str] = {}
    keys = {"# test: ": "test", "# failed phase: ": "phase", "# source: ": "source"}
    i = 0
    while i < min(len(lines), 3):
        for prefix, key in keys.items():
            if lines[i].startswith(prefix):
                header[key] = lines[i][len(prefix):]
                break
        else:
            break
        i += 1
    return header, lines[i:]


# ---------- 수집 ----------

@dataclass
class Testcase:
    index: int
    classname: str
    name: str
    time: float | None
    events: list[ET.Element]
    skipped: bool


class Collector:
    def __init__(self, run_dir: Path, junit_rel: str, limits: Limits) -> None:
        self.limits = limits
        if not run_dir.is_dir() or run_dir.is_symlink():
            raise CollectorError("run_dir_not_found", EXIT_INPUT)
        self.root = run_dir.resolve(strict=True)
        self.junit_rel = str(PurePosixPath(junit_rel.replace("\\", "/")))
        if self.junit_rel.startswith("/") or ".." in PurePosixPath(self.junit_rel).parts:
            raise CollectorError("junit_path_invalid", EXIT_INPUT)
        prefixes = [(str(self.root), "<run>"), (os.getcwd(), "<cwd>"), (str(Path.home()), "<home>"),
                    (tempfile.gettempdir(), "<tmp>"), (sys.prefix, "<python>"), (sys.base_prefix, "<python>"),
                    (sysconfig.get_paths().get("purelib", ""), "<site-packages>")]
        self.clean = Cleaner(PathScrubber(prefixes))
        self.warnings: list[dict] = []
        self.bytes_read = 0
        self.duplicates_removed = 0

    def warn(self, code: str, detail: str = "", failure_id: str | None = None) -> None:
        item = {"code": code}
        if failure_id:
            item["failure_id"] = failure_id
        if detail:
            item["detail"] = self.clean.short(detail)
        self.warnings.append(item)

    def read(self, rel: str, limit: int) -> bytes:
        data = read_inside(self.root, rel, limit)
        self.bytes_read += min(len(data), limit)
        return data

    # --- 단계 ---
    def run(self) -> dict:
        files, skipped_links = inventory(self.root)
        if skipped_links:
            self.warn("skipped_links_or_unreadable", f"{skipped_links} entries")
        if self.junit_rel not in files:
            raise CollectorError("junit_not_found", EXIT_INPUT, self.junit_rel)
        if files[self.junit_rel] > self.limits.max_xml_bytes:
            raise CollectorError("junit_too_large", EXIT_INPUT, f"> {self.limits.max_xml_bytes} bytes")
        data = self.read(self.junit_rel, self.limits.max_xml_bytes)
        if len(data) > self.limits.max_xml_bytes:
            raise CollectorError("junit_too_large", EXIT_INPUT, f"> {self.limits.max_xml_bytes} bytes")
        root_el = parse_junit(data)
        suites, cases = self._cases(root_el)
        summary = self._summary(suites, cases)
        failing = [c for c in cases if c.events]
        dup_keys = {k for k, n in Counter((c.classname, c.name) for c in failing).items() if n > 1}
        all_keys = Counter((c.classname, c.name) for c in cases)
        dup_keys |= {(c.classname, c.name) for c in failing if all_keys[(c.classname, c.name)] > 1}
        detailed, omitted = failing[: self.limits.max_failures], failing[self.limits.max_failures:]
        if omitted:
            self.warn("failures_omitted_by_limit", f"{len(omitted)} failing testcases not detailed")
        ids = {id(c): f"F{n:03d}" for n, c in enumerate(failing, 1)}
        log_map = self._map_logs(files, detailed, dup_keys, ids)
        pw_map = self._map_playwright(files, detailed, dup_keys, ids)
        records = [self._record(c, ids[id(c)], log_map[id(c)], pw_map[id(c)], files) for c in detailed]
        return self._document(files, suites, summary, records, omitted, log_map, pw_map)

    def _cases(self, root_el: ET.Element) -> tuple[list[ET.Element], list[Testcase]]:
        if root_el.tag == "testsuite":
            suites = [root_el]
        elif root_el.tag == "testsuites":
            suites = list(root_el.iter("testsuite"))
        else:
            raise CollectorError("junit_unknown_root", EXIT_INPUT)
        cases = []
        for suite in suites:
            for tc in suite.findall("testcase"):
                events = [ch for ch in tc if ch.tag in ("failure", "error")]
                cases.append(Testcase(len(cases), tc.get("classname") or "", tc.get("name") or "",
                                      _float(tc.get("time")), events, any(ch.tag == "skipped" for ch in tc)))
        return suites, cases

    def _summary(self, suites: list[ET.Element], cases: list[Testcase]) -> dict:
        failures = sum(1 for c in cases for e in c.events if e.tag == "failure")
        errors = sum(1 for c in cases for e in c.events if e.tag == "error")
        skipped = sum(1 for c in cases if c.skipped and not c.events)
        summary = {"tests": len(cases), "passed": sum(1 for c in cases if not c.events and not c.skipped),
                   "failures": failures, "errors": errors, "skipped": skipped,
                   "failing_testcases": sum(1 for c in cases if c.events),
                   "time_s": round(sum(_float(s.get("time")) or 0 for s in suites), 3)}
        attrs = {k: sum(_int(s.get(k)) or 0 for s in suites) for k in ("tests", "failures", "errors", "skipped")}
        missing = [k for k in attrs if any(s.get(k) is None for s in suites)]
        mismatch = {k: attrs[k] for k in attrs if k not in missing and attrs[k] != summary[k]}
        summary["junit_attributes"] = {"values": attrs, "missing": missing, "mismatch": mismatch}
        if mismatch:
            self.warn("junit_attribute_mismatch", ", ".join(f"{k}: attr {v} != counted {summary[k]}"
                                                           for k, v in mismatch.items()))
        return summary

    # --- 매핑 ---
    def _map_logs(self, files: dict[str, int], cases: list[Testcase], dups: set, ids: dict) -> dict:
        dirs: dict[str, list[str]] = {}
        for rel in files:
            parts = rel.split("/")
            if len(parts) == 3 and parts[0] == "logs" and parts[2].endswith(".log"):
                dirs.setdefault(parts[1], []).append(rel)
        headers: dict[str, list[dict]] = {}
        result: dict[int, dict] = {}
        used: set[str] = set()
        for c in cases:
            if (c.classname, c.name) in dups:
                result[id(c)] = {"status": "ambiguous", "reason": "duplicate_testcase", "files": []}
                continue
            matches = [(nid, server_log_dir_name(nid)) for nid in nodeid_candidates(c.classname, c.name)]
            matches = [(nid, d) for nid, d in matches if d in dirs]
            if not matches:
                result[id(c)] = {"status": "not_found", "files": []}
                continue
            verified = []
            for nid, d in matches:
                if d not in headers:
                    headers[d] = [self._log_file(rel) for rel in sorted(dirs[d])]
                if all(h["header"].get("test") == nid for h in headers[d]):
                    verified.append((nid, d))
            if len(verified) == 1:
                nid, d = verified[0]
                used.add(d)
                result[id(c)] = {"status": "mapped", "nodeid": nid, "dir": d, "files": headers[d]}
            elif not verified:
                result[id(c)] = {"status": "conflict", "reason": "header_test_mismatch", "files": []}
                self.warn("log_header_mismatch", "log folder name matched but header test id differs", ids[id(c)])
            else:
                result[id(c)] = {"status": "ambiguous", "reason": "multiple_candidates", "files": []}
                self.warn("log_mapping_ambiguous", f"{len(verified)} candidate folders", ids[id(c)])
        unmatched = set(dirs) - used
        if unmatched:
            self.warn("unmatched_log_dirs", f"{len(unmatched)} folders not linked to a detailed failure")
        result["_unmatched"] = len(unmatched)  # type: ignore[index]
        return result

    def _log_file(self, rel: str) -> dict:
        data = self.read(rel, self.limits.max_log_read_bytes)
        if len(data) > self.limits.max_log_read_bytes:
            self.warn("log_too_large_skipped", f"> {self.limits.max_log_read_bytes} bytes")
            return {"rel": rel, "header": {}, "body": None, "bytes": len(data)}
        header, body = split_log_header(data.decode("utf-8", errors="replace"))
        return {"rel": rel, "header": header, "body": body, "bytes": len(data)}

    def _map_playwright(self, files: dict[str, int], cases: list[Testcase], dups: set, ids: dict) -> dict:
        dirs: dict[str, list[str]] = {}
        for rel in files:
            parts = rel.split("/")
            if len(parts) >= 3 and parts[0] == "playwright":
                dirs.setdefault(parts[1], []).append(rel)
        wanted: dict[int, list[tuple[str, str]]] = {}
        unsupported: set[int] = set()
        claims: Counter[str] = Counter()
        for c in cases:
            pairs = []
            for nid in nodeid_candidates(c.classname, c.name):
                slug = playwright_dir_name(nid)
                if slug is None:
                    unsupported.add(id(c))
                elif slug in dirs:
                    pairs.append((nid, slug))
            wanted[id(c)] = pairs
            for slug in {s for _, s in pairs}:
                claims[slug] += 1
        result: dict[int, dict] = {}
        used: set[str] = set()
        for c in cases:
            pairs = wanted[id(c)]
            slugs = {s for _, s in pairs}
            retry = sorted(d for d in dirs for s in slugs if re.fullmatch(re.escape(s) + r"-retry\d+", d))
            if (c.classname, c.name) in dups and pairs:
                result[id(c)] = {"status": "ambiguous", "reason": "duplicate_testcase"}
            elif not pairs:
                result[id(c)] = {"status": "unsupported_name" if id(c) in unsupported else "not_found"}
            elif len(slugs) > 1 or any(claims[s] > 1 for s in slugs):
                result[id(c)] = {"status": "ambiguous", "reason": "name_collision"}
                self.warn("playwright_mapping_ambiguous", "folder name shared by several candidates", ids[id(c)])
            else:
                nid, slug = pairs[0]
                used.add(slug)
                used.update(retry)
                result[id(c)] = {"status": "mapped", "nodeid": nid, "dir": slug, "files": sorted(dirs[slug]),
                                 "retry_dirs": retry}
        unmatched = set(dirs) - used
        if unmatched:
            self.warn("unmatched_playwright_dirs", f"{len(unmatched)} folders not linked to a detailed failure")
        result["_unmatched"] = len(unmatched)  # type: ignore[index]
        return result

    # --- 기록 ---
    def _record(self, c: Testcase, fid: str, logm: dict, pwm: dict, files: dict[str, int]) -> dict:
        nodeid_raw = (logm.get("nodeid") or pwm.get("nodeid")
                      or (nodeid_candidates(c.classname, c.name) or [""])[0])
        before = self.clean.redaction.total
        nodeid = self.clean.short(nodeid_raw)
        hide_dirs = self.clean.redaction.total != before          # nodeid 에 민감정보 → 그것으로 만든 폴더 이름도 숨긴다
        events = []
        for el in c.events:
            message_raw, trace_raw = el.get("message") or "", el.text or ""
            phase, source = _phase(el.tag, message_raw)
            loc = _location(trace_raw)
            exc = _exception_type(el.tag, message_raw, loc)
            message, minfo = self.clean.text(message_raw, self.limits.max_message_chars, head_only=True)
            trace, tinfo = self.clean.text(trace_raw, self.limits.max_trace_chars)
            if loc:
                loc = {"file": self.clean.short(loc["file"]), "line": loc["line"],
                       "exception": self.clean.short(loc["exception"])}
            events.append({"kind": el.tag, "phase": phase, "phase_source": source,
                           "exception_type": self.clean.short(exc), "message": message,
                           "message_truncated": minfo["truncated"], "location": loc, "trace": trace,
                           "trace_truncated": tinfo["truncated"], "trace_chars": tinfo["original_chars"]})
        record = {"id": fid, "nodeid": nodeid, "nodeid_source": "artifact_header" if logm.get("status") == "mapped"
                  else "derived_from_junit", "classname": self.clean.short(c.classname),
                  "name": self.clean.short(c.name), "time_s": c.time,
                  "status": "error" if any(e.tag == "error" for e in c.events) else "failed", "events": events,
                  "artifacts": {"server_logs": self._log_view(logm, fid, hide_dirs, {e["phase"] for e in events}),
                                "playwright": self._pw_view(pwm, files, hide_dirs)}}
        return record

    def _safe_rel(self, rel: str, hide: bool) -> str:
        if hide:
            parts = rel.split("/")
            parts[1] = "[REDACTED_DIR]"
            rel = "/".join(parts)
        return self.clean.short(rel)

    def _log_view(self, m: dict, fid: str, hide: bool, phases: set[str]) -> dict:
        view = {"status": m["status"]}
        if m.get("reason"):
            view["reason"] = m["reason"]
        if m["status"] != "mapped":
            return view
        sources = []
        for f in m["files"]:
            entry = {"path": self._safe_rel(f["rel"], hide), "bytes": f["bytes"],
                     "header_phase": self.clean.short(f["header"].get("phase", "")) or None,
                     "header_source": self.clean.short(f["header"].get("source", "")) or None}
            if f["body"] is None:
                entry.update(content=None, skipped="too_large")
            else:
                lines, removed = dedupe_access_lines(f["body"])
                self.duplicates_removed += removed
                content, info = self.clean.text("\n".join(lines), self.limits.max_log_chars)
                entry.update(lines=len(lines), duplicate_lines_removed=removed, content=content,
                             truncated=info["truncated"])
            header_phases = {p.strip() for p in (f["header"].get("phase") or "").split(",") if p.strip()}
            if header_phases and phases - {"unknown"} and not (header_phases & phases):
                self.warn("phase_mismatch", "junit phase not in log header phase", fid)
            sources.append(entry)
        view["dir"] = self._safe_rel(f"logs/{m['dir']}/x", hide).rsplit("/", 1)[0]
        view["sources"] = sources
        return view

    def _pw_view(self, m: dict, files: dict[str, int], hide: bool) -> dict:
        view = {"status": m["status"]}
        if m.get("reason"):
            view["reason"] = m["reason"]
        if m["status"] != "mapped":
            return view
        shots, traces, videos, other = [], [], [], 0
        for rel in m["files"]:
            item = {"path": self._safe_rel(rel, hide), "bytes": files[rel]}
            low = rel.lower()
            if low.endswith(".png"):
                shots.append(item)
            elif low.rsplit("/", 1)[-1].startswith("trace") and low.endswith(".zip"):
                traces.append(item)
            elif low.endswith(".webm"):
                videos.append(item)
            else:
                other += 1
        view.update(dir=self._safe_rel(f"playwright/{m['dir']}/x", hide).rsplit("/", 1)[0],
                    screenshots=shots, traces=traces, videos=videos, other_files=other,
                    retry_dirs=[self._safe_rel(f"playwright/{d}/x", hide).rsplit("/", 1)[0] for d in m["retry_dirs"]])
        return view

    def _document(self, files, suites, summary, records, omitted, log_map, pw_map) -> dict:
        def tally(mapping: dict) -> dict:
            counts = Counter(v["status"] for k, v in mapping.items() if k != "_unmatched")
            return {**dict(sorted(counts.items())), "unmatched_dirs": mapping["_unmatched"]}
        doc = {
            "schema_version": SCHEMA_VERSION,
            "generator": "ai.collect",
            "run_id": self.clean.short(self.root.name),
            "source": {"junit": self.clean.short(self.junit_rel),
                       "suites": [{"name": self.clean.short(s.get("name") or ""),
                                   "timestamp": self.clean.short(s.get("timestamp") or "") or None,
                                   "time_s": _float(s.get("time"))} for s in suites]},
            "summary": summary,
            "failures": records,
            "failures_omitted": [{"classname": self.clean.short(c.classname), "name": self.clean.short(c.name)}
                                 for c in omitted],
            "artifact_mapping": {"server_logs": tally(log_map), "playwright": tally(pw_map)},
            "redaction": {},
            "size": {"artifact_files": len(files), "artifact_bytes_total": sum(files.values()),
                     "input_bytes_read": self.bytes_read, "duplicate_log_lines_removed": self.duplicates_removed,
                     "output_bytes": 0},
            "truncation": {"applied": False, "fields_truncated": self.clean.truncated_fields,
                           "chars_omitted": self.clean.chars_omitted, "failures_omitted": len(omitted),
                           "output_limit_applied": False, "failures_dropped_for_output_limit": 0},
            "limits": asdict(self.limits),
            "warnings": self.warnings,
        }
        final = RedactionStats()
        doc = redact_obj(doc, final)                              # 마지막 안전망 — 앞 단계에서 놓친 것을 다시 본다
        doc["redaction"] = {"total": self.clean.redaction.total + final.total,
                            "by_type": dict(sorted((self.clean.redaction.counts + final.counts).items())),
                            "final_pass_hits": final.total, "failed_fields": self.clean.failed_fields}
        return doc


def serialize(doc: dict, limits: Limits) -> bytes:
    """크기 제한 안에서 직렬화한다. 넘으면 뒤쪽 실패 상세부터 빼고(개수 기록), 그래도 넘으면 오류."""
    def dump() -> bytes:
        for _ in range(4):                                         # output_bytes 가 자기 길이를 담도록 맞춘다
            data = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
            if doc["size"]["output_bytes"] == len(data):
                break
            doc["size"]["output_bytes"] = len(data)
        return data

    t = doc["truncation"]
    t["applied"] = bool(t["fields_truncated"] or t["failures_omitted"])
    data = dump()
    while len(data) > limits.max_output_bytes and doc["failures"]:
        dropped = doc["failures"].pop()
        doc["failures_omitted"].append({"classname": dropped["classname"], "name": dropped["name"]})
        t["output_limit_applied"] = t["applied"] = True
        t["failures_dropped_for_output_limit"] += 1
        data = dump()
    if len(data) > limits.max_output_bytes:
        raise CollectorError("output_too_large", EXIT_SIZE, f"> {limits.max_output_bytes} bytes")
    return data


def write_output(path: Path, data: bytes, run_root: Path, overwrite: bool) -> None:
    target = path.resolve()
    if target == run_root or target.is_relative_to(run_root):
        raise CollectorError("output_inside_run_dir", EXIT_OUTPUT)
    if path.is_symlink() or (target.exists() and not target.is_file()):
        raise CollectorError("output_not_regular_file", EXIT_OUTPUT)
    if target.exists() and not overwrite:
        raise CollectorError("output_exists", EXIT_OUTPUT, "use --overwrite to replace")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite:
        with open(target, "xb") as f:                              # 동시에 생긴 파일도 덮어쓰지 않는다
            f.write(data)
        return
    fd, tmp = tempfile.mkstemp(prefix=".collect-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def collect(run_dir: Path, junit_rel: str = "junit/results.xml", limits: Limits | None = None) -> tuple[dict, bytes]:
    lim = limits or Limits()
    collector = Collector(run_dir, junit_rel, lim)
    doc = collector.run()
    return doc, serialize(doc, lim)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ai.collect", description="테스트 실패 증빙 → AI 분석용 JSON")
    parser.add_argument("--run-dir", required=True, help="Phase 1 실행 폴더 (junit/·logs/·playwright/ 를 담은 곳)")
    parser.add_argument("--output", required=True, help="출력 JSON 경로 (실행 폴더 밖)")
    parser.add_argument("--junit", default="junit/results.xml", help="실행 폴더 기준 JUnit XML 상대 경로")
    parser.add_argument("--overwrite", action="store_true", help="기존 출력 파일을 바꾼다")
    for f in fields(Limits):
        parser.add_argument("--" + f.name.replace("_", "-"), type=int, default=f.default, metavar="N")
    args = parser.parse_args(argv)
    limits = Limits(**{f.name: getattr(args, f.name) for f in fields(Limits)})
    if any(v <= 0 for v in asdict(limits).values()):
        print("ai.collect: error limit_invalid: limits must be positive", file=sys.stderr)
        return EXIT_INPUT
    try:
        run_dir = Path(args.run_dir)
        doc, data = collect(run_dir, args.junit, limits)
        write_output(Path(args.output), data, run_dir.resolve(), args.overwrite)
    except CollectorError as exc:
        detail = f": {exc.detail}" if exc.detail else ""
        print(f"ai.collect: error {exc.code}{detail}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:                                       # noqa: BLE001 — 원문 없이 종류만
        print(f"ai.collect: internal error ({type(exc).__name__})", file=sys.stderr)
        return EXIT_INTERNAL
    s = doc["summary"]
    print(f"ai.collect: ok run={doc['run_id']} tests={s['tests']} failures={s['failures']} errors={s['errors']} "
          f"detailed={len(doc['failures'])} output_bytes={len(data)} redactions={doc['redaction']['total']} "
          f"warnings={len(doc['warnings'])}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
