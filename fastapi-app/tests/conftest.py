import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import warnings
from pathlib import Path

import pytest

import server_logs                                     # (agentic-devops Phase 1) 실패한 테스트의 서버 로그 보관

APP_DIR = Path(__file__).resolve().parent.parent       # fastapi-app/
REAL_TODO_FILE = APP_DIR / "todo.json"
REAL_TEMPLATE_FILE = APP_DIR / "task_templates.json"


def file_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


REAL_TODO_HASH = file_hash(REAL_TODO_FILE)             # 테스트 시작 전 실제 데이터의 지문
REAL_TEMPLATE_HASH = file_hash(REAL_TEMPLATE_FILE)     # 없으면 None — 테스트가 만들어서도 안 된다


def pytest_configure(config):
    # (7.0.0) TEST_DATABASE_URL 이 테스트 DB(이름이 _test 로 끝남)가 아니면 테스트 세션을 시작하지 않는다
    raw = os.environ.get("TEST_DATABASE_URL")
    if not raw:
        return                                         # PostgreSQL 테스트는 건너뛴다 (test_db_postgres.py)
    import db                                          # PostgreSQL 테스트를 돌릴 때만 불러온다
    try:
        db.check_test_database_url(raw, os.environ.get("DATABASE_URL"))
    except db.DatabaseConfigError as e:
        raise pytest.UsageError(f"테스트 DB 보호: {e}") from None


@pytest.fixture(scope="session", autouse=True)
def protect_real_todo_file():
    # 어떤 테스트도 실제 todo.json 을 바꾸면 안 된다 (A22)
    yield
    assert file_hash(REAL_TODO_FILE) == REAL_TODO_HASH, "실제 todo.json 이 테스트 중에 바뀌었습니다"
    assert file_hash(REAL_TEMPLATE_FILE) == REAL_TEMPLATE_HASH, "실제 task_templates.json 이 테스트 중에 바뀌었습니다"


# (agentic-devops Phase 1) 실패 증빙 — 판정에는 관여하지 않는다
# 실패 검증용 프로브는 ARTIFACT_PROBE=1 일 때만 수집한다(평소 실행의 수집·결과 수에는 나타나지 않음).
# PostgreSQL 프로브는 PG_ARTIFACT_PROBE=1 도 함께 있어야 한다(DB 없는 프로브 실행에 섞이지 않게)
_PROBE = os.environ.get("ARTIFACT_PROBE") == "1"
_PG_PROBE = _PROBE and os.environ.get("PG_ARTIFACT_PROBE") == "1"
collect_ignore = [name for name, on in (("test_artifact_probe.py", _PROBE), ("test_artifact_probe_pg.py", _PG_PROBE))
                  if not on]
_PHASE_REPORTS = pytest.StashKey[dict]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    # 단계별(setup·call·teardown) 결과를 남겨 두고, 결과 자체는 바꾸지 않는다
    rep = yield
    item.stash.setdefault(_PHASE_REPORTS, {})[rep.when] = rep
    return rep


@pytest.fixture(scope="session", autouse=True)
def server_log_dir(pytestconfig) -> Path | None:
    dest = server_logs.output_dir(pytestconfig.invocation_params.dir)
    if dest is not None:
        server_logs.reset_dir(dest)                    # 이전 실행의 로그(이 모듈이 만든 폴더)만 지운다
    return dest


@pytest.fixture(autouse=True)
def keep_server_log_on_failure(request, server_log_dir):
    # 테스트 시작 때 로그 크기를 적어 두고, setup·call 이 실패하면 그 뒤 늘어난 서버 로그만 보관한다
    before = server_logs.snapshot()
    yield
    reports = request.node.stash.get(_PHASE_REPORTS, {})
    failed = [w for w in ("setup", "call") if w in reports and reports[w].failed]
    if not failed or server_log_dir is None:
        return
    try:
        server_logs.save_segments(server_log_dir, request.node.nodeid, failed, before)
    except OSError as exc:
        warnings.warn(f"서버 로그 보관 실패: {type(exc).__name__}", stacklevel=1)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    # 앱의 날짜 기준이 Asia/Seoul 이므로 브라우저도 맞춘다 — 테스트 기계의 시간대와 무관하게 같은 결과
    return {**browser_context_args, "timezone_id": "Asia/Seoul"}


@pytest.fixture(scope="session")
def ui_data_file(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("ui") / "todo.json"
    path.write_text("[]", encoding="utf-8")
    return path


@pytest.fixture(scope="session")
def ui_template_file(ui_data_file) -> Path:
    return ui_data_file.parent / "task_templates.json"


@pytest.fixture(scope="session")
def base_url(ui_data_file, ui_template_file, tmp_path_factory):
    # UI 테스트용 서버 — 임시 TODO_FILE 로 uvicorn 을 띄운다 (pytest-playwright 의 base_url 을 덮어쓴다)
    port = free_port()
    log_dir = tmp_path_factory.mktemp("ui_server")     # (agentic-devops Phase 1) 서버 출력은 버리지 않고 임시 폴더에 남긴다
    # (7.0.0 Phase 2-E) 시작 가드가 APP_ENV 를 요구한다 — 테스트 서버는 test 로 명시(공개 대체 키, DB 연결 없음)
    # (Phase 3-2) JSON 서버는 DB 에 붙지 않는다 — DB 접속 환경변수(DATABASE_URL·TEST_DATABASE_URL·PG*)는 넘기지 않는다
    env = {k: v for k, v in os.environ.items()
           if k not in ("DATABASE_URL", "TEST_DATABASE_URL") and not k.upper().startswith("PG")}
    env.update(TODO_FILE=str(ui_data_file), TEMPLATE_FILE=str(ui_template_file), APP_ENV="test")
    with open(log_dir / "stdout.log", "wb") as out, open(log_dir / "stderr.log", "wb") as err:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=APP_DIR, env=env, stdout=out, stderr=err,
        )
    server_logs.register(log_dir / "stdout.log", "json-ui-server-stdout")
    server_logs.register(log_dir / "stderr.log", "json-ui-server-stderr")
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"{url}/", timeout=1)   # (8.0.0) /todos 는 로그인 필수(401)라 화면 경로로 확인
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail(f"UI 테스트 서버가 뜨지 않았습니다 (로그: {log_dir})")
    yield url
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture
def seed(ui_data_file, ui_template_file):
    # 서버는 요청마다 파일을 읽으므로 파일을 직접 써서 데이터를 준비한다 (템플릿은 seed.templates)
    def write(todos: list[dict]) -> None:
        ui_data_file.write_text(json.dumps(todos, ensure_ascii=False), encoding="utf-8")

    def write_templates(templates: list[dict]) -> None:
        ui_template_file.write_text(json.dumps(templates, ensure_ascii=False), encoding="utf-8")

    write([])
    write_templates([])
    write.templates = write_templates
    return write
