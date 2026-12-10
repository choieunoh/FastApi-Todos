"""(agentic-devops Phase 1) 실패 증빙 수집 확인용 프로브 — 일부러 실패한다.

- ARTIFACT_PROBE=1 일 때만 수집된다(conftest 의 collect_ignore). 평소 pytest 실행에는 나타나지 않는다.
- DB 없이 conftest 의 JSON UI 서버(임시 todo.json)만 쓴다. 데이터는 없다(seed 로 빈 목록).
- 기대 결과(ai/README.md "Phase 1 검증"): passed 1, failed 2, error 1, 종료 코드 1.
"""
import urllib.error
import urllib.request

import pytest
from playwright.sync_api import Page, expect


def signed_out(page: Page) -> None:
    # JSON 서버에는 DB 가 없으므로 test_ui_auth.py 처럼 /auth/me 만 브라우저 안에서 401 로 흉내 낸다(GET / 는 실제 서버로 간다)
    page.route("**/auth/me", lambda route: route.fulfill(status=401, json={"detail": "로그인이 필요합니다"}))


def test_probe_pass_ui(page: Page, base_url, seed):
    # 통과 — Playwright 증빙·서버 로그가 남지 않아야 한다
    signed_out(page)
    assert page.goto(base_url).status == 200
    expect(page.get_by_test_id("auth-panel")).to_be_attached()


def test_probe_fail_plain_assert():
    # 브라우저·서버 없는 실패 — JUnit <failure> 의 메시지·스택만 확인한다(서버 로그 없음)
    expected, actual = "probe-expected", "probe-actual"
    assert actual == expected, "의도한 프로브 실패 (일반 단언)"


def test_probe_fail_ui(page: Page, base_url, seed):
    # 화면 실패 — 스크린샷·trace·서버 로그(GET / 200)가 남아야 한다
    signed_out(page)
    page.goto(base_url)
    expect(page.get_by_test_id("probe-missing-element")).to_be_visible(timeout=1000)


@pytest.fixture
def probe_broken_fixture(base_url):
    # 서버에 요청 하나(없는 경로 404)를 남긴 뒤 setup 에서 실패한다 — JUnit <error>·setup 구간 로그 확인
    try:
        urllib.request.urlopen(f"{base_url}/probe-setup-marker", timeout=5)
    except urllib.error.HTTPError:
        pass
    raise RuntimeError("의도한 프로브 setup 실패")


def test_probe_setup_error(probe_broken_fixture):
    pass
