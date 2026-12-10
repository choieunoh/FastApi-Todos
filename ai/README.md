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

## 8. Phase 2 — AI 분석용 실패 정보 수집기 (`ai/collect.py`, `ai/redact.py`, 2026-12-11 구현·검증 — 결과는 §9)

> 상태: 구현·단위 테스트·실제 아티팩트 검증 완료(2026-12-11, §9). 커밋 전.
> 외부 AI API 호출, 새 패키지, Trace ZIP 내부 분석은 범위 밖이다(Phase 3 이후).

### 8.1 목적과 처리 흐름
Phase 1 실행 폴더(`junit/`, `logs/`, `playwright/`)에서 실패한 testcase만 골라, AI 에 넘겨도 되는 크기와 형태의 JSON 하나로 만든다.

1. 목록 작성: 실행 폴더를 `os.scandir` 로 훑는다. 심볼릭 링크·junction 은 따라가지 않고 개수만 센다. 모든 읽기는 `resolve()` 결과가 실행 폴더 안일 때만 한다.
2. JUnit XML 파싱: UTF-8(BOM 선택)만 허용하고 pyexpat 처리기로 DOCTYPE·ENTITY 선언을 거부한 뒤(§9.2), 같은 바이트를 표준 `xml.etree` 로 파싱한다. 파싱 오류는 줄·열만 보고하고 내용은 출력하지 않는다.
3. 실패 선별: `<failure>` → call 단계, `<error message="failed on setup|teardown ...">` → 해당 단계, 그 밖은 `unknown`. 한 testcase 의 여러 이벤트(예: call 실패 + teardown 오류)는 `events` 배열로 모은다.
4. 아티팩트 매핑(§8.4) → 로그 중복 제거·잘림(§8.5) → 경로 정리 → 마스킹(§8.3) → 길이 제한.
5. 마지막에 문서 전체에 `redact_obj` 를 한 번 더 적용(안전망)하고, 크기 제한을 맞춰 출력한다.

### 8.2 CLI (저장소 루트에서)
```powershell
python -m ai.collect --run-dir fastapi-app/test-results/phase1/03-artifact-probe `
  --output fastapi-app/test-results/phase2/03-artifact-probe/failure_context.json
```
- `--junit`(기본 `junit/results.xml`, 실행 폴더 기준), `--overwrite`(없으면 기존 출력 파일이 있을 때 거부),
  `--max-xml-bytes`, `--max-message-chars`, `--max-trace-chars`, `--max-log-read-bytes`, `--max-log-chars`, `--max-failures`, `--max-output-bytes`.
- 출력 경로가 실행 폴더 안이면 거부한다(원본 아티팩트 보호). 새 파일은 `xb` 모드, 덮어쓰기는 임시 파일 + `os.replace`.
- 종료 코드: 0 수집 성공(테스트 실패가 있어도 0), 2 입력 오류(XML 없음·잘못됨·DTD·크기 초과), 3 출력 오류(경로·기존 파일), 4 출력 크기 제한 초과, 5 내부 오류.
- stdout: `ai.collect: ok run=... tests= failures= errors= detailed= output_bytes= redactions= warnings=` 한 줄. stderr: `ai.collect: error <code>: <설명>` — 원문 내용·절대 경로는 넣지 않는다.

### 8.3 JSON 스키마 (`schema_version` "1.0")
최상위 키: `schema_version`, `generator`, `run_id`(실행 폴더 이름), `source{junit, suites[]}`, `summary{tests, passed, failures, errors, skipped, failing_testcases, time_s, junit_attributes{values, missing, mismatch}}`,
`failures[]`, `failures_omitted`, `artifact_mapping`, `redaction{total, by_type, final_pass_hits, failed_fields}`, `size{artifact_files, artifact_bytes_total, input_bytes_read, duplicate_log_lines_removed, output_bytes}`,
`truncation`, `limits`, `warnings[{code, failure_id?, detail?}]`.

`failures[]` 항목: `id`(F001…), `nodeid`, `nodeid_source`, `classname`, `name`, `time_s`, `status`(failed|error),
`events[{kind, phase, phase_source, exception_type, message, message_truncated, location{file, line, exception}, trace, trace_truncated, trace_chars}]`,
`artifacts.server_logs{status, reason?, dir, sources[{path, bytes, header_phase, header_source, lines, duplicate_lines_removed, content, truncated}]}`,
`artifacts.playwright{status, dir, screenshots, traces, videos, other_files, retry_dirs}` — 스크린샷·trace·동영상은 **상대 경로와 바이트 수만** 담고 내용은 읽지 않는다.

### 8.4 아티팩트 매핑 규칙
- XML 의 `classname`·`name` 에서 nodeid 후보를 만든다(모듈 경계를 긴 것부터 시도: `tests.test_x.TestC` → `tests/test_x.py::TestC::name`).
- 서버 로그: Phase 1 `server_logs.safe_name(nodeid)` 와 같은 규칙으로 폴더를 찾고, 로그 헤더 `# test: <nodeid>` 가 같을 때만 `mapped`. 헤더가 다르면 `conflict`, 후보가 여럿이면 `ambiguous`, 없으면 `not_found`.
- Playwright: pytest-playwright 의 `_truncate_file_name(slugify(nodeid))` 와 같은 규칙. 두 testcase 가 같은 폴더 이름이 되면 `ambiguous` 로 두고 연결하지 않는다. 비ASCII·`&` 가 든 nodeid 는 slugify 동작을 재현하지 않고 `unsupported_name`. `-retryN` 폴더는 `retry_dirs` 로 따로 적는다.
- 어느 testcase 에도 연결되지 않은 폴더는 `artifact_mapping.*.unmatched_dirs` 와 경고로 남긴다. **모호하거나 충돌하면 임의로 연결하지 않는다.**

### 8.5 중복 제거와 크기 제한
- 중복 제거: PostgreSQL 하네스 로그의 `ACCESS pid=N <원문>` 줄 **바로 다음 줄**이 같은 `<원문>`이고 접근 로그 형식(`IP - "METHOD PATH HTTP/x" status`)일 때만 두 번째 줄을 뺀다. 떨어져 있는 같은 줄, 실제 반복 요청은 지우지 않는다. 제거 수는 `duplicate_lines_removed` 에 적는다.
- 기본 제한(근거): XML 10 MiB(Phase 1 회귀 1167건 XML 약 136 KiB), 메시지 2,000자, 스택 8,000자(앞 1/4 + 뒤 3/4 — 마지막 위치 줄 보존), 로그 읽기 2 MiB(Phase 1 보관 상한 1 MiB + 헤더), 로그 본문 16,000자(앞 1/4 + 뒤 3/4), 상세 실패 50건, 출력 1 MiB. 모두 `--max-*` 로 바꾼다.
- 출력이 상한을 넘으면 뒤쪽 실패부터 빼고(`truncation.failures_dropped_for_output_limit`), 그래도 넘으면 종료 코드 4.
- `size` 는 **바이트·문자 수**만 측정한다. 이 값의 감소율은 토큰 절감률이 아니다(토큰 수는 측정하지 않았다).

### 8.6 마스킹 정책 (`ai/redact.py`)
- 대상: PEM 개인 키, `Authorization`(스킴은 남김), `Cookie`/`Set-Cookie` 값, Bearer 토큰, URL 의 비밀번호(사용자명은 `[USER]`), JWT, 알려진 키 접두사(`sk-`, `ghp_`, `github_pat_`, `AKIA`, `xox`, `AIza`), Argon2 해시,
  민감한 키 이름(password·secret·token·csrf·cookie·session·`*_key` 등)의 값 — `key=val`, `key: val`, `"key": "val"`, 이스케이프된 JSON, URL 인코딩 형태 포함. 홈 경로의 사용자명, 이메일(`[EMAIL]`), 루프백이 아닌 IPv4(`[IP]`).
- 보존: 상태 코드, 메서드·경로, 예외 형식, 파일·줄 번호, `max_tokens` 같은 일반 필드, 루프백 주소.
- 절대 경로: 저장소·실행 폴더·홈 경로를 자리표시자로 바꾼다(`local_path` 로 집계).
- 실패 처리: 마스킹 중 예외가 나면 그 필드는 `[REDACTION_FAILED]` 로 바꾸고 원문을 내보내지 않는다. 오류 메시지에도 원문을 넣지 않는다.
- 통계(`redaction.by_type`)에는 종류별 개수만 있고 값은 없다.
- **한계: 정규식 기반이라 모든 민감정보 제거를 보장하지 않는다.** 형식이 정해지지 않은 비밀값, 자연어 속 개인정보, 이미지·trace 안의 정보는 다루지 않는다. AI 에 넘기기 전 사람이 결과를 확인하는 단계를 둔다.

### 8.7 단위 테스트 (승인 후 실행)
```powershell
python -m pytest ai/tests -p no:playwright -p no:cacheprovider
```
- `ai/tests/test_redact.py`: 합성 값(`SyntheticS3cretValue123` 등)만 쓴다. 헤더·쿠키·CSRF·키 이름·인코딩 형태·알려진 토큰·DB URL·Argon2·PEM·홈·이메일·IP, 분석 정보 보존, 멱등성, 실패 시 원문 없음.
- `ai/tests/test_collect.py`: `tmp_path` 에 합성 실행 폴더를 만든다. 파싱, DTD 거부, 크기 제한, 이름 규칙을 Phase 1 `server_logs.safe_name`·pytest-playwright `_truncate_file_name` 과 직접 비교, 매핑 상태(mapped·conflict·ambiguous·not_found), 중복 제거, 잘림·출력 제한, symlink 무시, 출력 경로 규칙, 입력 불변, 합성 비밀값·절대 경로가 출력에 없음.
- PostgreSQL·브라우저·네트워크를 쓰지 않는다.

### 8.8 기존 아티팩트 검증 계획 (승인 후 실행, 원본 19개는 읽기만)
| 실행 폴더 | 기대 |
|---|---|
| 01-regression | 실패 0, `failures` 빈 배열 |
| 02-ui-auth | 실패 0 |
| 03-artifact-probe | 실패 2·오류 1, UI 실패에 Playwright 증빙 매핑, setup 오류에 서버 로그 매핑 |
| 04-ui-postgres | 실패 0 |
| 05-pg-probe | 실패 2·오류 1, UI 매핑, API 401 로그, setup 로그, ACCESS 중복 제거 수 > 0 |

출력은 `fastapi-app/test-results/phase2/<실행 폴더 이름>/failure_context.json`(Git 제외). 실패·오류 사례 합계 6건. 결과 JSON 의 내용은 보고에 그대로 붙이지 않고 수치·상태만 요약한다.

### 8.9 현재 구현의 한계
- 실제 아티팩트에는 가릴 민감정보가 없어, 실제 데이터에서 확인한 것은 "새어 나가지 않음"뿐이다. 가리는 동작은 합성 테스트로만 확인했다(§9).
- Trace ZIP·스크린샷 내용 분석 없음(경로·크기만). 실패 지점 요약은 후속 과제.
- slugify 재현은 ASCII nodeid 에 한정한다. pytest-playwright·python-slugify 버전이 바뀌면 이름 규칙 테스트로 다시 확인해야 한다.
- 크기 비교는 바이트·문자 기준이며 토큰 수는 측정하지 않는다.

## 9. Phase 2 검증 기록 (2026-12-11)

수치는 두 종류로 구분한다. **[실측]** = Phase 1 실제 아티팩트(01~05)에 대한 측정, **[합성]** = `tmp_path` 의 합성 실행 폴더로 한 단위·통합 테스트.
PostgreSQL·브라우저·외부 네트워크·AI API 는 쓰지 않았다. Trace ZIP·스크린샷은 열지 않았다(SHA-256 계산용 바이트 읽기만).

### 9.1 최초 pytest 수집 오류
- 1차 실행: 91 passed, 1 skipped, **1 error**, 종료 코드 1. XML 생성 도우미 `testcase()` 가 pytest 기본 수집 규칙(`test*`)에 걸려 테스트로 수집되고, 인자 `classname` 을 fixture 로 찾다가 실패했다. 수집기 결함은 아니었다.
- 조치: 도우미 이름을 `tc_xml` 로 바꿨다(정의 1곳 + 호출 21곳). XML 결과·검증 조건은 그대로. 2차 실행 91 passed, 1 skipped, 종료 코드 0.

### 9.2 UTF-16 DTD 우회 — 발견·원인·수정
- 발견: 실제 아티팩트 검증 중 메모리 안 합성 XML 로 인코딩별 동작을 점검했다. UTF-16(BOM 있음) 문서의 `<!DOCTYPE …><!ENTITY …>` 가 사전 검사를 통과했고 **내부 엔티티가 펼쳐졌다**. BOM 없는 UTF-16-LE 는 처리되지 않은 `ValueError` 로 종료 코드 5 가 됐다.
- 원인: DTD 사전 검사가 바이트 정규식 `rb"<!\s*(?:DOCTYPE|ENTITY)"` 라서 ASCII 호환 인코딩에서만 동작했고, 파서 수준의 거부가 없었다.
- 수정(`_validate_junit_bytes`, `parse_junit`):
  1. 크기 제한(기존 10 MiB)은 그대로 먼저 적용.
  2. UTF-8 BOM 은 벗기고, UTF-16/32 BOM 이면 거부(`junit_encoding_not_allowed`).
  3. NUL 바이트가 있으면 거부(BOM 없는 UTF-16/32 대응).
  4. 엄격한 UTF-8 디코딩(`errors="strict"`), 실패하면 `junit_encoding_invalid`(바이트 위치만 보고).
  5. XML 선언의 `encoding` 이 있으면 `utf-8`/`utf8` 만 허용.
  6. 기존 바이트 정규식 사전 검사(UTF-8 확인 뒤라 유효).
  7. pyexpat 파서(`ParserCreate("UTF-8")`, 매개변수 엔티티 해석 끔)로 한 번 파싱하며 `StartDoctypeDecl`·`EntityDecl`·`UnparsedEntityDecl`·`ExternalEntityRef` 처리기에서 즉시 거부(`junit_dtd_not_allowed`). 외부 리소스는 읽지 않는다.
  8. 이 검증을 통과한 **같은 바이트**만 ElementTree 로 파싱한다. `ParseError` 와 이 호출의 `ValueError` 만 입력 오류(종료 코드 2)로 바꾸고, 다른 내부 `ValueError` 는 종료 코드 5 그대로다.
- 인코딩 정책: **UTF-8 과 UTF-8 BOM 만 허용**. pytest junitxml 은 항상 UTF-8 로 쓰므로 정상 입력에는 영향이 없다(아래 9.5 에서 실측 결과 동일).

### 9.3 단위 테스트 결과 [합성]
| 실행 | 수집 | passed | failed | error | skipped | 종료 코드 |
|---|---|---|---|---|---|---|
| 1차(도우미 이름 문제) | 93 | 91 | 0 | 1 | 1 | 1 |
| 2차(이름 변경 후) | 92 | 91 | 0 | 0 | 1 | 0 |
| 3차(XML 수정 + 테스트 29개 추가) | 121 | 120 | 0 | 0 | 1 | 0 |

- skip 1건: `test_symlink_to_outside_is_not_read` — 관리자 권한 없는 Windows 에서 심볼릭 링크를 만들 수 없음(환경 제약). **심볼릭 링크 차단은 미검증.**
- XML 보안 회귀(추가 18개): 허용 3(UTF-8, UTF-8 BOM, 대문자 선언 — 모두 한국어 메시지 보존),
  거부 14(UTF-8 DOCTYPE, 내부 엔티티, 외부 엔티티, 매개변수 엔티티, UTF-16 LE/BE BOM+DTD, BOM 없는 UTF-16 LE/BE, UTF-32, NUL, 잘못된 UTF-8, ISO-8859-1 선언, UTF-8 문서의 UTF-16 선언, 잘못된 구조 — 모두 종료 코드 2, 출력 파일 없음, 오류 메시지에 XML·합성 비밀값 없음, **ElementTree 호출 0회**),
  사전 정규식을 무력화해도 파서 수준에서 DOCTYPE 거부 1, 관련 없는 내부 `ValueError` 는 종료 코드 5 로 남음 1. 외부 엔티티 테스트는 존재하지 않는 합성 URI 만 쓰며, 선언 단계에서 거부되므로 파일·네트워크에 접근하지 않는다. 엔티티 증폭 공격은 실행하지 않았다.
- 합성 아티팩트 통합(추가 10개): 실패 + setup 오류 XML, 합성 비밀번호·API 키·세션 쿠키·CSRF 토큰·홈 경로 사용자명, 401·404, AssertionError·RuntimeError, Playwright locator 메시지, ACCESS 중복 쌍 3개(그중 `GET /todos` 401 은 실제 2회 요청).
  - 최종 JSON·stdout·stderr 에 합성 비밀값과 앞·뒤 10자 조각이 없음, 마스킹 건수 > 0, 마스킹 실패 필드 0.
  - 길이 제한 경계 8가지(메시지·스택 20~140자, 로그 40~280자)에서도 비밀값과 조각이 없음 — 마스킹이 잘림보다 먼저 적용되기 때문이다.
  - 마스킹 함수가 실패하도록 바꿔도 원문이 나오지 않음(`[REDACTION_FAILED]`).
  - 401·404, `/todos`·`/probe-setup-marker`, 예외 종류, locator `get_by_test_id("todo-item")`, 줄 번호 36 보존.
  - 중복 기록 3줄만 제거되고 `GET /todos` 401 두 번은 모두 남음. 원본 합성 아티팩트 SHA-256 불변.

### 9.4 실제 아티팩트 5개 수집 결과 [실측]
| 실행 | 테스트 | 실패/오류 | 상세 | 서버 로그 매핑 | Playwright 매핑 | 제거한 중복 줄 | 마스킹 | 경고 | 종료 코드 |
|---|---|---|---|---|---|---|---|---|---|
| 01-regression | 1167 | 0/0 | 0 | – | – | 0 | 0 | 0 | 0 |
| 02-ui-auth | 54 | 0/0 | 0 | – | – | 0 | 0 | 0 | 0 |
| 03-artifact-probe | 4 | 2/1 | 3 | mapped 2, not_found 1 | mapped 1, not_found 2 | 0 | 0 | 0 | 0 |
| 04-ui-postgres | 125 | 0/0 | 0 | – | – | 0 | 0 | 0 | 0 |
| 05-pg-probe | 4 | 2/1 | 3 | mapped 3 | mapped 1, not_found 2 | 6 | 0 | 0 | 0 |

- 상세 6건: failure/call 4건, error/setup 2건. not_found 는 서버나 브라우저를 쓰지 않는 테스트라 증빙이 원래 없는 경우이고, 잘못된 연결·충돌·모호·연결 안 된 폴더는 0.
- 05 중복 제거 6줄은 원본 로그에서 따로 센 "ACCESS 줄 바로 뒤 같은 원문" 쌍 6개와 같다. 실제 아티팩트에는 같은 요청이 반복된 사례가 없어, 반복 요청 보존은 [합성] 테스트로만 확인했다.
- 마스킹 0건: 실패 사례의 원본 텍스트 입력에 민감한 패턴과 절대 경로가 없었다. 출력 JSON 5개에서 사용자명·드라이브 경로·이메일·쿠키·CSRF·Bearer·password 값·Argon2·base64 이미지/ZIP·`[REDACTION_FAILED]` 패턴은 0건이었다.
- XML 수정 뒤 재실행(`fastapi-app/test-results/phase2/security-recheck/`): 5개 모두 종료 코드 0, 출력 JSON 이 수정 전 결과와 **바이트 단위로 같음**(SHA-256 일치 — 출력에 시각 값이 없어 결정적이다).

### 9.5 크기 비교 [실측] — 바이트 기준이며 토큰 절감률이 아니다
분모: A = 실행 폴더 전체(console.txt·png·trace.zip 포함), B = 텍스트 입력(JUnit XML + 서버 로그) = 수집기가 실제로 읽은 바이트, D = 최종 JSON.

| 실행 | A (B) | B (B) | D (B) | D/A 감소율 | D/B 증감률 | 로그 본문 줄 전→후 | 시간 수정 전 | 시간 수정 후 |
|---|---|---|---|---|---|---|---|---|
| 01 | 139,423 | 139,423 | 1,544 | −98.9% | −98.9% | – | 269 ms | 271 ms |
| 02 | 6,492 | 6,492 | 1,531 | −76.4% | −76.4% | – | 259 ms | 250 ms |
| 03 | 187,801 | 5,532 | 10,072 | −94.6% | +82.1% | 2→2 | 276 ms | 270 ms |
| 04 | 13,332 | 13,137 | 1,542 | −88.4% | −88.3% | – | 263 ms | 277 ms |
| 05 | 280,908 | 11,029 | 15,214 | −94.6% | +37.9% | 12→6 | 279 ms | 302 ms |

- A 대비 감소의 대부분은 Trace ZIP·스크린샷을 넣지 않아 생긴 것이다. 실패가 있는 03·05 는 구조 정보 때문에 JSON 이 텍스트 입력보다 크다. 잘림은 5개 모두 적용되지 않았다.
- 시간은 Python 시작을 포함한 프로세스 전체 시간의 **단일 측정값**이다. 수정 전후 차이로 성능 개선·저하를 판단하지 않는다.
- 실제 AI 토큰 수는 Phase 3 에서 측정한다.

### 9.6 SHA-256 보존 검증 [실측]
- Phase 1 원본 19개(627,956 B): 상대 경로·크기·SHA-256 이 첫 단위 테스트 전, 첫 수집 후, XML 수정 뒤 재수집 후 모두 같다.
- 기존 Phase 2 출력 5개(29,903 B): 재수집 전후 SHA-256 같다(덮어쓰지 않음).

### 9.7 남은 미검증 항목·한계
- 심볼릭 링크·junction 차단(환경 제약으로 skip).
- 실제 데이터에서의 마스킹 동작(가릴 대상이 없었다)과 실제 반복 요청 보존(사례 없음) — 둘 다 합성 테스트로만 확인.
- 엔티티 증폭 공격 자체(선언 거부만 확인), expat 내장 방어는 확인하지 않음.
- 정규식 기반 마스킹은 **모든 민감정보 제거를 보장하지 않는다.** 형식이 없는 비밀값·자연어 개인정보·이미지/trace 내용은 다루지 않는다. AI 에 넘기기 전 사람이 확인하는 단계가 필요하다.
- Python 3.14.7 로컬에서만 실행했다(CI 이미지는 3.13).
