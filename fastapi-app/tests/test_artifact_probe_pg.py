"""(agentic-devops Phase 1) PostgreSQL 테스트 서버 로그 보관 확인용 프로브 — 일부러 실패한다.

- ARTIFACT_PROBE=1 과 PG_ARTIFACT_PROBE=1 이 모두 있을 때만 수집된다(conftest 의 collect_ignore).
- test_ui.py 와 같은 pg_harness.ui_server_session 을 쓴다: 대상 고정·서버 확인·R-19 게이트를 거친 todo_test 에서
  합성 계정(UiAccount)으로 로그인한 uvicorn 서버 1개. 할 일·템플릿은 임시 JSON(빈 목록). 종료 정리 절차도 그대로다.
- 서버 stdout·stderr 는 pg_harness._start_once 가 server_logs 에 등록한다(이름표 pg_probe0-try1-*).
- 기대 결과(ai/README.md): passed 1, failed 2, error 1, 종료 코드 1. 서버 로그는 실패 3개에만 남는다.
"""
import httpx
import pytest
from playwright.sync_api import Page, expect

from pg_harness import UiSession, ui_server_session


@pytest.fixture(scope="module")
def pg_probe(ui_data_file, ui_template_file, tmp_path_factory) -> UiSession:
    # test_ui.py 의 pg_ui 와 같은 방식 — TEST_DATABASE_URL 이 없으면 실패한다(skip 아님)
    with ui_server_session(tmp_path_factory.mktemp("pg_probe"), ui_data_file, ui_template_file) as session:
        yield session


@pytest.fixture(scope="module")
def base_url(pg_probe: UiSession) -> str:
    return pg_probe.base


@pytest.fixture(scope="module")
def browser_context_args(pg_probe: UiSession) -> dict:
    # test_ui.py 와 같다: 서버 주소·Asia/Seoul·로그인 쿠키
    return {"base_url": pg_probe.base, "timezone_id": "Asia/Seoul", "storage_state": pg_probe.storage_state()}


def test_probe_pg_pass_ui(page: Page, seed):
    # 통과 — 로그인 상태라 앱 영역이 보인다. 증빙·서버 로그가 남지 않아야 한다
    page.goto("/")
    expect(page.get_by_test_id("app-area")).to_be_visible()


def test_probe_pg_fail_ui(page: Page, seed):
    # 화면 실패 — 스크린샷·trace·서버 로그(GET / , /auth/me 200, 데이터 GET)가 남아야 한다
    page.goto("/")
    expect(page.get_by_test_id("app-area")).to_be_visible()
    expect(page.get_by_test_id("probe-missing-element")).to_be_visible(timeout=1000)


def test_probe_pg_fail_api(base_url):
    # API 실패 — 쿠키 없이 GET /todos 는 401 이다. 일부러 200 으로 단언한다(Playwright 증빙 없음, 서버 로그에 401)
    res = httpx.get(f"{base_url}/todos", headers={"Connection": "close"}, timeout=10)
    assert res.status_code == 200, "의도한 프로브 실패 (익명 GET /todos)"


@pytest.fixture
def probe_pg_broken_fixture(base_url):
    # 서버에 없는 경로 요청(404)을 남긴 뒤 setup 에서 실패한다
    httpx.get(f"{base_url}/probe-setup-marker", headers={"Connection": "close"}, timeout=10)
    raise RuntimeError("의도한 프로브 setup 실패 (PostgreSQL 서버)")


def test_probe_pg_setup_error(probe_pg_broken_fixture):
    pass
