# Agentic DevOps — 테스트 결과·실패 증빙 (Phase 1)

브랜치 `feature/agentic-devops`. 이 단계는 이후 AI 분석의 **입력**이 될 테스트 결과와 실패 증빙을 로컬에 남기는 것까지만 한다.
AI API 호출·새 패키지·CI 변경은 없다. 앱 코드(`main.py`·`index.html`)와 테스트 판정은 바뀌지 않는다.

## 1. 무엇이 어디에 남는가

모든 경로는 **pytest 를 실행한 폴더** 기준이다(아래 명령은 `fastapi-app/`에서 실행 → `fastapi-app/test-results/`).
`test-results/`, `pytest_report/`, `htmlcov/`는 `.gitignore`에 있다.

```
test-results/
├── junit/results.xml          # --junitxml 을 준 실행만. 테스트 이름·결과·오류 메시지·스택·실행 시간
├── playwright/<테스트 id>/    # --output 으로 지정. 실패한 브라우저 테스트만: test-failed-1.png, trace.zip
└── logs/<테스트 id>/          # 실패한 테스트(setup·call)의 서버 로그 구간: <서버 이름표>.log
    └── .test-server-logs       # 이 폴더를 만든 표시 (다음 실행 시작 때 이 표시가 있는 폴더만 비운다)
```

| 증빙 | 만드는 것 | 언제 |
|---|---|---|
| JUnit XML | pytest 기본 기능 `--junitxml` (xunit2). `junit_logging` 은 기본값(`no`)이라 캡처된 stdout 은 넣지 않는다 | 명령에 옵션을 줄 때 |
| 스크린샷·trace | pytest-playwright 0.10.0 의 `--screenshot=only-on-failure`, `--tracing=retain-on-failure`, `--output` | 실패한 테스트만 남는다 |
| 서버 로그 | `tests/server_logs.py` + `tests/conftest.py` 자동 fixture | 항상(옵션 없음). 실패한 테스트만, 그 테스트 동안 늘어난 부분만 |
| HTML·커버리지 | 기존 그대로(`--html`, `--cov`) | 변경 없음 |

서버 로그 원본은 테스트가 pytest 임시 폴더에 띄운 uvicorn 의 stdout·stderr 이다:
- `json-ui-server-*`: conftest 의 JSON UI 서버(`test_ui_auth.py` 등, 전에는 DEVNULL 로 버렸다)
- `pg_ui0-try0-*` 같은 이름(`<임시 폴더>-try<재시도 번호, 0부터>-<stdout|stderr>`): `pg_harness.start_server` 로 띄운
  PostgreSQL 사용 FastAPI 테스트 서버(`test_ui.py`, `test_db_postgres.py`). PostgreSQL 엔진 자체의 로그는 수집하지 않는다.
  이 서버의 stdout 에는 요청마다 두 줄이 남는다 — 하네스 로그 형식(PID 포함) 줄과 앱이 직접 붙인 처리기의 원문 줄(기존 동작, `pg_harness.SERVER_LOG_CONFIG` 주석)

테스트 시작 때 각 파일 크기를 적고, 실패하면 그 뒤 늘어난 바이트만 저장한다(원본당 1 MiB 넘으면 끝부분만).
테스트 사이에 같은 서버를 공유해도 순차 실행이라 구간이 겹치지 않는다. 로그 줄에는 시각이 없으므로 이 바이트 구간이 테스트와의 대응 기준이다.
`TEST_SERVER_LOG_DIR` 로 위치를 바꾸거나 `off` 로 끈다.

## 2. 실행 명령 (PowerShell, `fastapi-app/` 에서)

> **주의 — `--output` 폴더 삭제.** pytest-playwright(0.10.0)는 세션 시작 때 `--output` 폴더(기본값 `test-results`)를 **통째로 지운다**.
> - 브라우저 테스트가 없는 실행(①)도 마찬가지다: 플러그인이 설치되어 있으면 이 삭제는 모든 테스트에 자동으로 적용된다.
>   그래서 아래 **모든** 명령에 `--output` 을 준다. 빠뜨리면 `test-results/` 전체(이전 JUnit·로그·증빙 포함)가 지워진다.
> - 이전 실행의 증빙을 남기려면 실행마다 경로를 나눈다. 예: `test-results/phase1/01-regression/` 아래에
>   `--junitxml=…/junit/results.xml --output=…/playwright` 와 `TEST_SERVER_LOG_DIR=…/logs`.
>   아래 예시처럼 같은 `test-results/playwright`·`logs` 를 쓰면 다음 실행이 앞 실행의 증빙을 지운다.
> - `--output` 이 없는 기존 명령도 같은 위험이 있다: README.md "7.0.0 테스트 실행 조건"의 묶음 1·3 명령(`fastapi-app/test-results/` 삭제),
>   `ci/Jenkinsfile.team3004` 의 pytest(워크스페이스의 `test-results/` 삭제, 지금은 그 폴더를 쓰지 않음).

**① DB 없는 회귀 + JUnit XML** (기존 묶음 1과 같은 범위)
```powershell
Remove-Item Env:DATABASE_URL, Env:TEST_DATABASE_URL -ErrorAction SilentlyContinue
python -m pytest -q --ignore=tests/test_ui.py --ignore=tests/test_ui_auth.py --ignore=tests/test_db_postgres.py `
  --junitxml=test-results/junit/results.xml --output=test-results/playwright
```

**② DB 없는 Playwright (`test_ui_auth.py`) + 실패 증빙**
```powershell
python -m pytest -q tests/test_ui_auth.py --junitxml=test-results/junit/results.xml `
  --tracing=retain-on-failure --screenshot=only-on-failure --output=test-results/playwright
```

**③ PostgreSQL Playwright (`test_ui.py`) + 실패 증빙** — README "7.0.0 테스트 실행 조건" 3번의 조건·**실행마다 승인**·사전·사후 R-19 점검을 그대로 따른다
```powershell
# TEST_DATABASE_URL 은 고정 대상(todo_test_user@127.0.0.1:5433/todo_test), DATABASE_URL 은 비운 상태
python -m pytest -q tests/test_ui.py --junitxml=test-results/junit/results.xml `
  --tracing=retain-on-failure --screenshot=only-on-failure --output=test-results/playwright
```

**④ 실패 증빙 확인용 프로브** — 일부러 실패한다. DB 없음, `ARTIFACT_PROBE=1` 일 때만 수집된다
```powershell
$env:ARTIFACT_PROBE = "1"
python -m pytest tests/test_artifact_probe.py --junitxml=test-results/junit/results.xml `
  --tracing=retain-on-failure --screenshot=only-on-failure --output=test-results/playwright
$LASTEXITCODE                      # 1 기대
Remove-Item Env:ARTIFACT_PROBE
```

**⑤ PostgreSQL 서버 로그 확인용 프로브** — 일부러 실패한다. `ARTIFACT_PROBE=1` **과** `PG_ARTIFACT_PROBE=1` 이 모두 있을 때만 수집된다.
`todo_test` 를 쓰므로 ③과 같은 조건(**실행마다 승인**, 사전·사후 R-19 점검, `DATABASE_URL` 비움)을 따른다.
`test_ui.py` 와 같은 `pg_harness.ui_server_session`(대상 고정·서버 확인·R-19 게이트·합성 계정·종료 정리)을 그대로 쓴다.
```powershell
$env:ARTIFACT_PROBE = "1"; $env:PG_ARTIFACT_PROBE = "1"
# TEST_DATABASE_URL 은 고정 대상, DATABASE_URL 은 비운 상태
python -m pytest tests/test_artifact_probe_pg.py --junitxml=test-results/junit/results.xml `
  --tracing=retain-on-failure --screenshot=only-on-failure --output=test-results/playwright
$LASTEXITCODE                      # 1 기대
Remove-Item Env:ARTIFACT_PROBE, Env:PG_ARTIFACT_PROBE
```

## 3. 확인·정리

- trace 보기(로컬, 네트워크 전송 없음): `python -m playwright show-trace test-results/playwright/<테스트 id>/trace.zip`
  - trace.playwright.dev 에 올리지 않는다(아래 보안).
- JUnit 요약: `<testsuite tests= failures= errors= skipped= time=>`, 실패는 `<testcase><failure message=…>스택</failure>`, setup 오류는 `<error>`.
- 정리: `Remove-Item -Recurse -Force test-results` (`fastapi-app/` 에서). 다음 실행이 `playwright/`·`logs/` 를 알아서 비우므로 평소에는 필요 없다.

## 4. 보안

- 증빙은 **합성 데이터**로만 만든다. 운영 서버·운영 DB 로그는 다루지 않는다.
- **trace.zip 에는 요청·응답 헤더(세션 쿠키, `X-CSRF-Token`), 화면의 합성 계정명·DOM 이 그대로 들어 있다.** 스크린샷도 화면 그대로다.
  원본 trace·스크린샷은 외부(AI 서비스, trace.playwright.dev, 이슈 첨부)로 보내지 않는다. 이후 단계에서 쓸 때는 요약·마스킹한 결과만 쓴다.
- 서버 로그 줄은 `IP - "METHOD PATH" 상태 시간`(query string 없음)과 인증 경고(`todo.auth`, 예외 종류·SQLSTATE 만)다.
  테스트 서버라 IP 는 127.0.0.1 이다. 그래도 이후 단계에서 외부로 보내기 전에는 마스킹을 거친다.
- JUnit XML 의 실패 메시지에는 단언에 쓰인 값(합성 데이터)이 들어간다.

## 5. 알려진 제한

- `browser.new_context()` 로 직접 컨텍스트를 만드는 테스트 4개(`test_ui.py` 3, `test_ui_auth.py` 1 — 시간대·375px 검사)는
  pytest-playwright 의 trace·스크린샷 대상이 아니다. 서버 로그와 JUnit 은 남는다.
- teardown 단계에서만 난 실패는 서버 로그를 보관하지 않는다(JUnit 에는 기록된다).
- module·session 범위 fixture(예: `test_ui.py` 의 `pg_ui` 서버 기동) 실패는 테스트별 구간에 들어가지 않는다 — 기존처럼 실패 메시지의 `로그: <폴더>` 를 본다.
- Jenkins(`ci/Jenkinsfile.team3004`)는 이 단계에서 바꾸지 않았다. CI 에서 쓰려면 이후 단계에서 pytest 옵션·`archiveArtifacts` 를 더한다.

후속 과제(Phase 1 에서 해결하지 않음):
- CI 이미지(Python 3.13·Playwright 1.65.0)와 로컬(Python 3.14.7·Playwright 1.63.0) 버전 차이 — CI 환경 검증 없음
- 직접 만든 browser context 의 trace 수집 한계(위 4개 테스트)
- teardown·module/session fixture 실패의 로그 수집 한계
- PostgreSQL 엔진 자체의 로그 수집
- `test_db_postgres.py` 를 이 옵션들로 실행한 검증
- Playwright·서버 로그 폴더 이름 매핑과 민감정보 마스킹(Phase 2)
- README.md 기존 실행 예시(`--output` 없음)의 `test-results/` 삭제 위험(§2 주의)

## 6. Phase 1 검증 결과 (2026-12-10, 로컬 Windows·Python 3.14.7·pytest 9.1.1·pytest-playwright 0.10.0·Playwright 1.63.0)

실행별 경로 `fastapi-app/test-results/phase1/0N-*/`(Git 제외). 각 실행 1회, 결과는 합산하지 않는다.

| 실행 | 결과 | 종료 코드 | pytest 시간 | 증빙 |
|---|---|---|---|---|
| 01-regression (DB 없는 회귀) | 1167 passed, 9 deselected (기존 1161 + `test_server_logs.py` 6) | 0 | 38.39s | XML 만 |
| 02-ui-auth (`test_ui_auth.py`) | 54 passed | 0 | 65.42s | XML 만 |
| 03-artifact-probe (DB 없는 프로브) | 1 passed, 2 failed, 1 error (예상과 같음) | 1 | 5.02s | png·trace 1, 서버 로그 2 |
| 04-ui-postgres (`test_ui.py`, todo_test) | 125 passed | 0 | 171.49s | XML 만 |
| 05-pg-probe (PostgreSQL 프로브, todo_test) | 1 passed, 2 failed, 1 error (예상과 같음) | 1 | 9.68s | png·trace 1, 서버 로그 3 |

- JUnit XML: 5개 모두 요약 속성 = testcase 수·콘솔 결과, 모든 testcase 에 `time`, `<failure>`·`<error>` 구분, 한국어 메시지 UTF-8.
- Playwright: 실패 UI 테스트에만 `test-failed-1.png`·`trace.zip`(zip 무결성 확인). 통과 테스트·02·04 에는 증빙 폴더가 생기지 않았다.
  Trace Viewer GUI 열람은 사용자가 직접 확인했다(타임라인·Actions·Locator·로그인 화면 스냅숏·실패 동작·Errors·Network 표시).
- 서버 로그: JSON 서버(03)와 PostgreSQL 사용 서버(05) 모두 실패 테스트에만, call·setup 단계가 헤더에 구분되어 남았다.
  05 의 세 구간(바이트 932..1380, 1380..1489, 1489..1624)이 이어져 있어 테스트 사이 혼입이 없다. 통과 테스트 구간(0..932)은 저장되지 않았다.
  stderr 는 테스트 중 늘지 않아 파일이 없다. 1 MiB 상한은 실제 로그가 작아 작동하지 않았고 단위 테스트로만 확인했다.
- 04·05 는 실행 전후 읽기 전용 R-19 점검(게이트 통과·리비전 0002·연결 수 1·다른 세션 0·객체 수 같음·사용자 데이터 7개 표 0행)이 같았고,
  실행 뒤 남은 uvicorn 은 0개였다.
- 정상 회귀(01·02·04) 통과 합계 **1346**(1167 + 54 + 125, 실행 조건이 달라 판정은 실행별로 한다). **예상하지 못한 실패 0.**
- 03·05 의 실패 2·오류 1은 프로브가 **일부러 낸 것**(없는 testid, 401 을 200 으로 단언, setup 예외)이며 애플리케이션 결함이 아니다.
  앱 코드에는 결함을 넣지 않았고, 프로브는 `ARTIFACT_PROBE`(·`PG_ARTIFACT_PROBE`) 없이는 수집되지 않는다.
- 01~05 아티팩트는 모두 보존했다(이후 실행에서 크기까지 그대로임을 확인).

## 7. Phase 2 설계 메모 (Phase 1 검증에서 확인한 사실, 2026-12-10)

- JUnit XML 은 UTF-8 로 저장된다. Windows 콘솔 출력(리다이렉트한 파일)은 cp949 일 수 있다 → 수집기의 기준 입력은 콘솔이 아니라 XML 이다.
- XML 에서 `<failure>`(단언 실패)와 `<error>`(setup 등 오류, message 가 `failed on setup with …`)를 구분할 수 있다.
- 테스트 id 디렉터리 이름 규칙이 다르다: Playwright 는 `slugify(nodeid)`(예: `tests-test-artifact-probe-py-test-probe-fail-ui-chromium`),
  서버 로그는 `server_logs.safe_name(nodeid)`(예: `tests-test_artifact_probe.py-test_probe_fail_ui-chromium`). XML 의 `classname`·`name` 에서
  nodeid 를 다시 만들어 두 규칙으로 각각 찾아야 한다.
- trace.zip·스크린샷에는 민감정보(쿠키·CSRF 헤더·계정명·DOM)가 들어갈 수 있다 → 원본을 AI 에 넘기지 않고, 필요한 정보(실패 메시지, 스택 요약,
  해당 테스트의 서버 로그 구간, trace 의 실패 지점 요약)만 골라 마스킹한 뒤 넘긴다.
