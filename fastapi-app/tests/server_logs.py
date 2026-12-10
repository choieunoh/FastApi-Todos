"""(agentic-devops Phase 1) 테스트용 서버 로그 — 실패한 테스트 구간만 파일로 보관한다.

- 테스트가 띄운 uvicorn 의 stdout·stderr 파일(conftest 의 JSON UI 서버, pg_harness 의 PostgreSQL 서버)을 등록해 두고,
  테스트 시작 때 파일 크기를 적어 둔 뒤, 그 테스트가 실패하면 그동안 늘어난 부분만 잘라 저장한다.
- 저장 위치: 환경변수 TEST_SERVER_LOG_DIR (상대 경로는 pytest 를 실행한 폴더 기준), 기본 test-results/logs, "off" 면 저장 안 함.
- 테스트 판정에는 관여하지 않는다. 저장 실패는 경고만 남긴다(conftest).
- 운영 서버 로그는 다루지 않는다 — 등록되는 파일은 테스트가 pytest 임시 폴더에 만든 것뿐이다.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

ENV_DIR = "TEST_SERVER_LOG_DIR"
DEFAULT_DIR = Path("test-results") / "logs"
MARKER = ".test-server-logs"                     # 이 모듈이 만든 폴더 표시 — 이 표시가 있는 폴더만 지운다
MAX_BYTES = 1024 * 1024                          # 원본 하나당 보관 상한 (넘으면 끝부분만)

_SOURCES: dict[Path, str] = {}                   # 등록된 로그 파일 → 이름표


def register(path: Path, label: str) -> None:
    # 서버를 띄운 곳에서 부른다. 세션 동안 유지된다(파일이 없어지면 건너뛴다)
    _SOURCES[Path(path).resolve()] = safe_name(label)


def snapshot(sources: dict[Path, str] | None = None) -> dict[Path, int]:
    sizes: dict[Path, int] = {}
    for path in (_SOURCES if sources is None else sources):
        try:
            sizes[path] = path.stat().st_size
        except OSError:
            pass
    return sizes


def output_dir(invocation_dir: Path) -> Path | None:
    raw = os.environ.get(ENV_DIR, "").strip()
    if raw.lower() == "off":
        return None
    base = Path(raw) if raw else DEFAULT_DIR
    return base if base.is_absolute() else Path(invocation_dir) / base


def reset_dir(dest: Path) -> None:
    # 이전 실행의 로그가 섞이지 않게 세션 시작 때 비운다. 표시 파일이 없는 폴더(다른 용도)는 건드리지 않는다
    if dest.is_dir() and (dest / MARKER).is_file():
        shutil.rmtree(dest)


def safe_name(text: str, limit: int = 150) -> str:
    # 테스트 id → 파일 이름 (Windows 금지 문자·경로 길이 대비)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.")[:limit] or "test"


def save_segments(dest: Path, nodeid: str, failed_phases: list[str], before: dict[Path, int],
                  sources: dict[Path, str] | None = None) -> list[Path]:
    """before 이후 늘어난 부분만 dest/<테스트 id>/<이름표>.log 로 쓴다. 늘어난 것이 없으면 아무것도 만들지 않는다."""
    written: list[Path] = []
    for path, label in list((_SOURCES if sources is None else sources).items()):
        start = before.get(path, 0)                                  # 테스트 중에 처음 생긴 파일은 처음부터
        try:
            with open(path, "rb") as f:
                end = f.seek(0, os.SEEK_END)
                if end < start:                                      # 파일이 새로 만들어진 경우
                    start = 0
                if end == start:
                    continue
                cut = max(start, end - MAX_BYTES)
                f.seek(cut)
                data = f.read(end - cut)
        except OSError:
            continue
        folder = dest / safe_name(nodeid)
        folder.mkdir(parents=True, exist_ok=True)
        (dest / MARKER).touch()
        header = (f"# test: {nodeid}\n# failed phase: {', '.join(failed_phases)}\n"
                  f"# source: {label} ({path.name}) bytes {cut}..{end}"
                  f"{' (앞부분 생략)' if cut > start else ''}\n")
        target = folder / f"{label}.log"
        target.write_bytes(header.encode("utf-8") + data)
        written.append(target)
    return written
