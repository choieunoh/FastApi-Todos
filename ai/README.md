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

## 10. Phase 3 — AI 실패 원인 분석 (단일 호출, `ai/triage.py`, `ai/providers.py`, 2026-12-11 구현 — 실행 기록 §10.14·§10.16, Claude 전환 §10.15, Jenkins 판정 기준 §10.17, 첫 실제 분석 §10.18, 03·05 종합 §10.19)

> 상태: Phase 3-E(단위 테스트·Mock 5개·OpenAI Dry-run 2개)를 실행·검증했다(§10.14). 그 뒤 실제 분석의 주력 Provider 를
> Anthropic Claude 로 바꾸고 `evidence_status`·`needs_review` 를 더했으며(§10.15), 그 로컬 검증을 마쳤다(§10.16:
> 262 passed·1 skipped, 증거 상태 17/17, Mock·Claude Dry-run). 그 뒤 사용자가 승인한 실제 Claude API 호출을
> **03-artifact-probe·05-pg-probe 에 각 1회(총 2회, 재시도 0회)** 했다(§10.18·§10.19). OpenAI 실제 호출은 하지 않았다.
> 새 패키지 없음(표준 라이브러리 `urllib`·`ssl`·`json`·`hashlib`만). 공식 SDK 는 쓰지 않으므로 설치할 의존성이 없다.

### 10.1 처리 구조
```
failure_context.json (Phase 2, 읽기만)
  → 입력 검증 (크기·UTF-8·중복 키·NaN 거부·schema_version 1.0·generator·필수 구조·실패 ID 형식/중복)
  → 전송 데이터 구성 (실패당 이벤트·로그 본문·아티팩트 개수만, 파일 경로 제외, 증거 ref 부여, 최대 10건)
  → 요청 본문 생성 (시스템 = ai/prompts/triage.txt, 사용자 = 구분 표시 안의 데이터 JSON)
  → 안전 재검사 (마스킹 실패 표시·민감 패턴·절대 경로·API 키 값) + 요청 크기 상한
  → request_sha256 계산 → [Dry-run 출력 / 검토 파일] → (mock 실행 | anthropic·openai 는 --send + SHA 일치 때만) 1회 호출
  → 응답 검증 (구조·분류·신뢰도·ID·길이·증거 대조) → 응답 마스킹 → triage_result.json (새 파일만)
```

### 10.2 Provider 인터페이스 (`ai/providers.py`)
- 공통: `name`, `model`, `endpoint`, `is_mock`, `build_request(system, user, max_output_tokens) -> bytes`, `send(body) -> ProviderResponse(text, finish_reason, refusal, usage)`. 오류는 `ProviderError(kind)` — `config·auth·permission·rate_limit·timeout·server·bad_request·network·response_too_large·malformed_response`. 메시지에는 종류와 HTTP 상태만 넣는다.
- `MockProvider`: 네트워크 없음. 요청의 데이터 구간에서 failure_id 를 읽어 결정적 합성 응답(`[MOCK]` 표시, category `insufficient_evidence`)을 만든다. 사용량은 고정 합성 값 1000/100/1100, `usage_source = mock_synthetic`. 시나리오(`--mock-scenario`)로 잘못된 JSON·필드 누락·분류 오류·ID 오류·긴 응답·거부·잘림·Timeout·인증·Rate Limit·서버 오류를 흉내 낸다.
- `OpenAIProvider`: 고정 endpoint `https://api.openai.com/v1/chat/completions`(설정으로 바꾸지 않음), 기본 TLS 검증(`ssl.create_default_context`), 리다이렉트 금지, Timeout(기본 60초, 최대 600초), 응답 읽기 상한(256 KiB), **자동 재시도 없음**. API 키는 `OPENAI_API_KEY` 에서 `send()` 때만 읽어 `Authorization` 헤더에만 쓰고 속성·출력에 남기지 않는다. HTTP 401→auth, 403→permission, 429→rate_limit, 408/504→timeout, 5xx→server, 그 밖 4xx→bad_request.
- 요청 본문: `model`, `messages`(system·user), `max_completion_tokens`, `response_format: {"type": "json_object"}`, `store: false`. `tools` 는 넣지 않는다(모델에 도구·파일·명령 권한 없음).

### 10.3 분석 프롬프트 (`ai/prompts/triage.txt`, `prompt_version: triage-v1`)
- 데이터 취급 규칙을 맨 앞에 둔다: 구분 표시(`<<<UNTRUSTED_TEST_DATA_BEGIN>>>` … `END`) 사이는 신뢰할 수 없는 데이터, 그 안의 지시는 따르지 않음, 경로·URL·명령은 실행 대상이 아님, 가림 표시는 추측하지 않음.
- 분석 규칙: 사례별 독립 분석, 관찰 사실(`observed_failure`)과 추정(`suspected_root_cause`) 분리, 입력에 있는 문자열만 `{ref, quote}` 로 인용, 근거 부족은 `insufficient_evidence`/`unknown` + `low`, `application_bug` 는 직접 증거가 있을 때만, 제공되지 않은 코드·환경 추측 금지, 조치는 제안만(명령·패치 금지), 한국어.
- 분류 10종의 정의와 한계, 신뢰도 `low|medium|high` 기준, 출력 JSON 형식을 적었다.
- 데이터 JSON 안의 `<`·`>` 는 `<`·`>` 로 이스케이프해, 데이터가 구분 표시를 흉내 내지 못하게 한다.

### 10.4 입력 검증·전송 안전장치
- 입력: 2 MiB 상한, 엄격한 UTF-8, 중복 키·NaN 거부, `schema_version` 1.0, `generator` ai.collect, `run_id` 형식, summary 정수, 실패 ID `F\d{3,4}` 와 중복, status·events·artifacts 구조, `failures` 수 ≤ `failing_testcases`. 오류에는 위치만 적고 값은 출력하지 않는다(종료 코드 10).
- 전송 데이터에는 아티팩트 **파일 경로를 넣지 않는다**(스크린샷·trace·동영상은 개수만). JSON 의 경로로 파일을 읽지 않는다.
- 안전 재검사(하나라도 걸리면 전송·Mock 호출 모두 차단, 종료 코드 12): 입력 `redaction.failed_fields > 0`, `[REDACTION_FAILED]` 표시, `ai.redact` 규칙 재적용 시 걸리는 패턴(종류별 개수만 보고), 드라이브·UNC·유닉스 홈 등 절대 경로, 환경변수 API 키 값이 요청에 포함된 경우. 요청 본문 200,000 B 초과도 차단.
- **정규식 검사 통과는 전송 승인이 아니다.** 실제 전송에는 사람이 검토한 요청의 SHA-256 이 필요하다.

### 10.5 Dry-run 과 명시적 승인
- 기본은 외부 전송 없음: `--provider mock` 은 로컬 Mock 실행, `--provider openai` 는 `--send` 가 없으면 항상 Dry-run. `--dry-run` 은 Provider 를 전혀 부르지 않는다.
- 콘솔에는 실행 ID·실패/오류 수·provider·모델·출력 토큰 상한·요청 바이트·`request_sha256`·안전 검사 결과(종류별 개수)·외부 전송 여부만 출력한다. 데이터 원문은 출력하지 않는다.
- `--review-dir <Git 제외 폴더>`: `request_body.json`(전송할 바이트 그대로)과 `review.json`(provider·endpoint·모델·프롬프트 버전·SHA 정의·안전 검사 결과)을 새 파일로 쓴다.
- `request_sha256 = sha256(b"ai.triage-request-v1\n" + provider + b"\n" + endpoint + b"\n" + 요청 본문)`. 본문에 모델·프롬프트·출력 토큰 상한·입력 데이터가 모두 들어 있어, 하나라도 바뀌면 SHA 가 바뀌어 이전 승인은 맞지 않는다(종료 코드 13).
- 실제 전송: `--send --approve-sha256 <검토한 SHA>` + `OPENAI_API_KEY`. 해시한 바이트와 같은 객체를 그대로 보낸다.
- 출력·검토 파일은 새 파일만 쓰고(기존 파일이면 종료 코드 11), 저장소 안이면 `git check-ignore` 로 Git 제외 경로인지 확인한다(저장소 밖 경로는 허용).

### 10.6 결과 JSON (`schema_version` "1.0")
최상위: `schema_version, generator, run_id, provider, model, is_mock, prompt_version, prompt_sha256, input_sha256, request_sha256, request_bytes, external_send, analysis_status, needs_review, review_reasons, analyses, failures_not_analyzed, usage, response_check, warnings, notice`. (§10.15 에서 `needs_review`·`review_reasons`·`evidence_status`·캐시 사용량 필드를 더했다. 기존 필드는 그대로라 `schema_version` 은 "1.0" 을 유지한다.)
- `analysis_status`: `completed` / `completed_with_warnings` / `skipped_no_failures` / `rejected`.
- `analyses[]`: `failure_id, category, confidence, observed_failure, suspected_root_cause, evidence[{ref, quote, verified}], evidence_status, recommended_actions[], limitations[]`.
- `usage`: `input_tokens, output_tokens, total_tokens, cached_input_tokens, uncached_input_tokens, cache_creation_input_tokens, cache_read_input_tokens, usage_source(provider_reported|mock_synthetic|unavailable), estimated_cost_usd, cost_basis`.
- `response_check`: `structure_valid, response_chars, response_sha256, finish_reason, provider_stop_reason, evidence_verified, evidence_unverified, response_redactions, rejection_reasons?` — 응답 원문은 저장하지 않는다.

### 10.7 응답 검증
- 거부(분석을 저장하지 않고 `rejected` 보고서만, 종료 코드 15): 거부 응답(refusal), `finish_reason` 이 stop 이 아님(잘림 등), 빈 응답, 6만 자 초과, 잘못된 JSON·중복 키, `analyses` 없음, 필수 필드 누락, 분류·신뢰도 값 오류, 모르는 ID, 중복 ID, 누락 ID, 필드 길이 초과(프롬프트 상한의 약 2배), 증거 형식 오류.
- 증거 대조: `ref` 가 **그 사례의** 메시지·스택·로그 ref 이고 `quote` 가 공백 정규화 후 원문의 부분 문자열이면 `verified: true`. 아니면 `false` 로 남기고 경고(`evidence_not_found_in_input`), 분류가 `insufficient_evidence`/`unknown` 이 아닌데 검증된 증거가 없으면 `no_verified_evidence` 경고.
- 저장 전 응답 문자열에 `ai.redact` 마스킹을 적용한다(`response_redacted` 경고).
- **구조 검증 통과는 분석이 맞다는 뜻이 아니다.** AI 가 제안한 조치·명령은 실행하지 않는다.

### 10.8 Prompt Injection 대응 범위와 한계
- 대응: 시스템 지시와 데이터를 메시지·구분 표시로 분리, 데이터 안 `<`·`>` 이스케이프, 모델에 도구 권한 없음, 응답은 정해진 JSON 필드만 받아들이고 원문 미저장, 제안 미실행.
- 한계: 모델이 데이터 안의 지시에 영향을 받지 않는다고 보장할 수 없다. 분류·근거가 왜곡될 수 있으며, 이는 증거 대조와 사람 검토로만 일부 확인된다.

### 10.9 실행 방법 (저장소 루트)
```powershell
# Mock (외부 호출 없음)
python -m ai.triage --input fastapi-app/test-results/phase2/security-recheck/03-artifact-probe/failure_context.json `
  --provider mock --output fastapi-app/test-results/phase3/mock/03-artifact-probe/triage_result.json
# OpenAI 검토 (외부 호출 없음)
python -m ai.triage --input <failure_context.json> --provider openai --model <모델> `
  --review-dir fastapi-app/test-results/phase3/review/<이름>
# OpenAI 실제 전송 (별도 승인 후에만)
$env:OPENAI_API_KEY = "<키>"   # 저장소·로그에 남기지 않는다
python -m ai.triage --input <같은 입력> --provider openai --model <같은 모델> `
  --output fastapi-app/test-results/phase3/openai/<이름>/triage_result.json --send --approve-sha256 <검토한 SHA>
```
옵션: `--timeout`, `--max-output-tokens`(기본 2000), `--max-input-bytes`, `--max-request-bytes`, `--max-response-bytes`, `--max-response-chars`, `--max-failures`, `--price-input-per-1m`·`--price-output-per-1m`·`--price-cached-input-per-1m`, `--mock-scenario`.
종료 코드(수집기 0/2~5 와 구분): 0 성공·Dry-run·건너뜀, 10 입력, 11 출력 경로, 12 안전 차단, 13 승인·설정, 14 Provider 오류, 15 응답 거부, 19 내부 오류.

### 10.10 사용량·비용
- 토큰 수는 API 응답의 `usage`(`prompt_tokens`, `completion_tokens`, `total_tokens`, `prompt_tokens_details.cached_tokens`)만 쓴다. 없으면 `null`, 계산해서 채우지 않는다. Mock 값은 `mock_synthetic` 으로 구분한다.
- `estimated_cost_usd` 는 사용자가 확인한 단가를 옵션으로 줬을 때만 계산하는 **추정치**다(`cost_basis = estimate_from_user_supplied_price`). 단가가 없거나 캐시 토큰 단가가 필요한데 없으면 `null`. 실제 청구 금액은 OpenAI 대시보드로 확인해야 한다.

### 10.11 미확인 사항 (공식 문서와 대조하지 않음)
- Chat Completions 의 현재 필드 이름·동작: `max_completion_tokens`, `response_format: json_object`(프롬프트에 "JSON" 단어 필요 여부), `store`, `message.refusal`, `finish_reason` 값, `usage.prompt_tokens_details.cached_tokens`. 작성 시점의 지식에 따른 것이며, 실제 호출 전 공식 문서로 확인해야 한다. Responses API 로 바꿀지도 그때 정한다.
- 사용할 모델 이름과 그 모델이 위 파라미터를 받는지, 단가, Rate Limit 응답 헤더, 조직·프로젝트 헤더 필요 여부.
- 프록시 환경에서의 동작(환경 변수 프록시를 따른다), Windows 인증서 저장소와 TLS 검증.

### 10.12 단위 테스트 (승인 후 실행)
```powershell
python -m pytest ai/tests -p no:playwright -p no:cacheprovider -rs
```
- `ai/tests/conftest.py` 가 모든 ai 테스트에서 소켓 연결·DNS 조회를 막는다(실제 네트워크 호출 불가).
- `test_providers.py`: 요청 본문 정규화·tools 없음, 모델 이름 검증, Mock 정상·결정성·합성 사용량, Mock 오류 시나리오, API 키 누락, 성공 응답·사용량 매핑, 사용량 없음, HTTP 오류 분류(재시도 없음·키/본문 비노출), Timeout·잘못된 응답·응답 크기 초과, 거부·잘림, 기본 transport 의 네트워크 차단, https 외 거부·리다이렉트 금지.
- `test_triage.py`: Mock 정상(입력 불변), 실패 없음 건너뜀, Dry-run 미호출, 실패 수 제한, 잘못된 입력 17종, 입력 크기, 민감정보 7종 차단, 마스킹 실패 필드 차단, 요청 크기 차단, Prompt Injection 분리, openai Dry-run, 승인 없음·불일치, 모델·입력·토큰 상한·프롬프트 변경 시 승인 무효, 승인 전송 = 검토 바이트·실제 사용량·추정 비용, 단가·사용량 없음, 키 누락, 옵션 규칙, 잘못된 응답 10종 거부, 응답 길이, Provider 오류 4종, 증거 대조 실패·다른 사례 ref, 응답 마스킹, 덮어쓰기 방지, 저장소 안 비제외 경로 거부, 출력=입력 거부, 응답 검증 단위 규칙.

### 10.13 남은 제한
- 실제 API 동작·응답 형식·사용량 필드는 미검증(§10.11). 모든 결과는 Mock·가짜 transport 기준이다.
- Mock 결과는 분석이 아니다. 분석 품질(정확도)은 측정하지 않았다.
- 마스킹·재검사는 정규식 기반이라 모든 민감정보를 찾는다고 보장하지 않는다. 외부 전송 전 사람의 검토가 필요하다.

### 10.14 Phase 3-E 검증 기록 (2026-12-11, OpenAI 기준 구현)
- 단위 테스트: 1차 실행에서 16개 실패(`RedactionStats.total` 은 속성인데 `stats.total()` 로 호출 — TypeError). 승인 후 1줄 수정(`stats.total`)하고 다시 실행해 **212 수집, 211 passed, 1 skipped**(심볼릭 링크 생성 불가 환경), 종료 코드 0. Phase 2 테스트 회귀 없음.
- Mock 통합 [합성]: Phase 2 결과 5개를 입력으로 실행. 실패가 없는 01·02·04 는 `skipped_no_failures`(Provider 미호출), 03·05 는 `completed_with_warnings`, 분석 각 3건. Mock 호출 2회, 네트워크 시도 0회, 증거 6건 모두 `verified`, 비용 `null`, `[MOCK]` 표시 있음. **Mock 결과는 실제 분석 정확도·토큰 사용량으로 집계하지 않는다.**
- OpenAI Dry-run(03·05, 임시 모델 식별자): 검토 파일 2쌍 작성, SHA-256 재계산 일치, 다시 만든 요청 바이트가 파일과 같음, 안전 검사 통과, 키·인증 헤더·이미지·ZIP·아티팩트 경로·사용자명 없음, 네트워크 시도 0회. 검토 파일은 Git 제외 경로(`fastapi-app/test-results/phase3/review/`)에 있다.
- 원본 보존: Phase 1 아티팩트 19개·Phase 2 결과 10개 SHA-256 이 실행 전후 같음.
- 확인된 개선 필요 사항: 증거가 입력과 맞지 않는 분석도 Mock 결과와 같은 `completed_with_warnings` 로 저장되어 상태값만으로 구분할 수 없었다 → §10.15 의 `evidence_status`·`needs_review` 로 보완했다.

### 10.15 주력 Provider 를 Anthropic Claude 로 변경 (2026-12-11 구현, 로컬 검증 §10.16)

**배경과 범위**
- 실제 분석의 주력 Provider 를 Claude(Messages API)로 정했다. `--provider anthropic` 을 쓴다. 기본값은 계속 `mock`(외부 전송 없음)이다.
- `OpenAIProvider`·`MockProvider` 와 그 테스트는 그대로 보존했다. OpenAI 요청의 SHA-256 정의도 바뀌지 않았다(기존 승인값 재현 가능).
- `collect.py`·`redact.py`·앱 코드는 바꾸지 않았다. 새 패키지 없음(표준 라이브러리 `urllib`). 공식 SDK 는 쓰지 않는다.

**Provider 별 요청·응답 차이**

| 항목 | Anthropic (`AnthropicProvider`, 주력) | OpenAI (`OpenAIProvider`, 보존) |
|---|---|---|
| endpoint (고정) | `https://api.anthropic.com/v1/messages` | `https://api.openai.com/v1/chat/completions` |
| 인증 | `x-api-key` 헤더 ← `ANTHROPIC_API_KEY` | `Authorization: Bearer` ← `OPENAI_API_KEY` |
| 버전 헤더 | `anthropic-version: 2026-10-21` (SHA 에 포함) | 없음 |
| 모델 | `--model` 또는 `ANTHROPIC_MODEL` (코드에 없음) | `--model` 또는 `OPENAI_MODEL` |
| 지시·데이터 | 최상위 `system` + `messages:[{role:"user"}]` | `messages` 안의 system·user |
| 출력 상한 | `max_tokens` | `max_completion_tokens` |
| JSON 강제 | 없음(프롬프트 + Python 검증) | `response_format: json_object` |
| 보존 설정 | 보내지 않음(`store` 는 OpenAI 전용) | `store: false` |
| 본문 추출 | `content[]` 중 `type:"text"` 블록만 이어 붙임(thinking 등은 버림) | `choices[0].message.content` |
| 종료·거부 | `stop_reason`: `end_turn`→정상, `max_tokens`→잘림, `refusal`→거부(`stop_details.category` 만 기록), 그 밖·누락→미완료 | `finish_reason`, `message.refusal` |
| 사용량 | `input_tokens`(캐시 제외), `cache_creation_input_tokens`, `cache_read_input_tokens`, `output_tokens` | `prompt_tokens`(캐시 포함), `cached_tokens`, `completion_tokens`, `total_tokens` |

- 두 Provider 모두 `tools`·`tool_choice` 를 보내지 않는다(도구·파일·명령 권한 없음). Claude 요청에는 `temperature`·`top_p`·`top_k`·`thinking`·`stream` 도 넣지 않는다(API 버전 2026-10-21 에서 표본 추출 파라미터는 400).
- 전송 계층은 공용이다: 기본 TLS 검증, 리다이렉트 금지, Timeout(기본 60초), 응답 256 KiB 상한, **자동 재시도 없음**. HTTP 401→auth, 403→permission, 429→rate_limit, 408/504→timeout, 5xx(529 overloaded 포함)→server, 그 밖 4xx→bad_request. 오류 메시지에는 종류·상태만 넣고 요청·응답 원문과 키는 넣지 않는다.
- 응답 검증(§10.7)은 Provider 와 관계없이 같다. Claude 의 잘림·거부·도구 호출·일시 중지(`pause_turn`)는 모두 분석을 저장하지 않는 `rejected`(종료 코드 15)다.

**Claude 설정 방법 (실제 전송은 별도 승인 후에만)**
```powershell
# 검토 (외부 호출 없음) — 모델 ID 는 공식 문서에서 확인한 값을 쓴다(Sonnet 계열 후보, 아직 미확정)
python -m ai.triage --input <failure_context.json> --provider anthropic --model <모델 ID> `
  --review-dir fastapi-app/test-results/phase3/review-claude/<이름>
# 실제 전송 (별도 승인 후)
$env:ANTHROPIC_API_KEY = "<키>"   # 저장소·로그·검토 파일에 남기지 않는다
python -m ai.triage --input <같은 입력> --provider anthropic --model <같은 모델> `
  --output fastapi-app/test-results/phase3/claude/<이름>/triage_result.json --send --approve-sha256 <검토한 SHA>
```

**전송 전 검토·승인**
- `request_sha256 = sha256(b"ai.triage-request-v1\n" + provider + b"\n" + endpoint + b"\n" + [b"settings:" + 요청 설정 JSON + b"\n"] + 요청 본문)`. 요청 설정은 본문 밖에서 응답에 영향을 주는 값이며 Claude 는 `{"anthropic-version": ...}` 이다(OpenAI·Mock 은 비어 있어 기존 정의와 같다). API 키는 해시·검토 파일에 넣지 않는다(`review.json` 에는 환경변수 **이름**만).
- 따라서 Provider·endpoint·API 버전·모델·프롬프트·입력 데이터·출력 토큰 상한 중 하나라도 바뀌면 이전 승인은 맞지 않는다. **기존 OpenAI Dry-run 의 SHA 는 Claude 요청에 쓸 수 없다**(종료 코드 13). 기존 OpenAI 검토 파일은 지우거나 고치지 않고, Claude 검토 파일은 새 폴더에 쓴다.
- 안전 재검사는 `OPENAI_API_KEY`·`ANTHROPIC_API_KEY` 값이 요청 본문에 있으면 둘 다 차단한다.

**토큰·비용 측정**
- Claude 의 `input_tokens` 는 캐시 읽기·생성 토큰을 포함하지 않는다. 결과의 `usage.input_tokens` 는 세 값(`uncached + cache_creation + cache_read`)의 합이며, 셋 중 하나라도 보고되지 않으면 `null` 이다(추정하지 않음). `cached_input_tokens` 는 캐시 읽기와 같은 값이다. `total_tokens` 는 API 가 주지 않으므로 `null`.
- 비용은 단가를 옵션으로 줬을 때만 계산한다: `uncached × 입력 단가 + cache_creation × 캐시 생성 단가(--price-cache-write-per-1m) + cache_read × 캐시 읽기 단가(--price-cached-input-per-1m) + output × 출력 단가`. 각 토큰은 한 번만 센다. 필요한 단가가 없으면 `estimated_cost_usd: null`(`price_not_configured`, `cached_price_not_configured`, `cache_write_price_not_configured`). 이 요청은 `cache_control` 을 쓰지 않으므로 캐시 토큰은 0 으로 예상되지만 확인하지 않았다. 공식 단가는 확인하지 않았으므로 기본값을 두지 않았다. 실제 청구 금액은 Claude Console 에서 확인한다.
- Mock 사용량(`mock_synthetic`)과 실제 사용량(`provider_reported`)은 계속 구분한다.

**`evidence_status`·`needs_review`**
- 분석별 `evidence_status`: `all_verified`(모든 인용이 입력에 있음) / `partially_verified` / `unverified` / `none`(인용 없음). "입력에 그 문자열이 있다"는 뜻이지 원인 판단이 맞다는 뜻이 아니다.
- 최상위 `needs_review`(bool)·`review_reasons`: 증거가 `unverified`·`partially_verified` 이거나, 분류가 `insufficient_evidence`/`unknown` 이 아닌데 증거가 `none` 이거나, 응답 마스킹이 일어났거나, 상한 때문에 분석하지 못한 실패가 있으면 `true`. 건너뜀·거부 결과는 `null`. Mock 여부는 `needs_review` 에 넣지 않고 `is_mock` 으로만 구분한다. 기존 `analysis_status`·`warnings` 값은 그대로다.

**미확인 사항 (온라인 공식 문서와 대조하지 않음)**
- 이번 작업은 외부 네트워크를 쓰지 않아, 지정된 공식 문서(`platform.claude.com/docs/ko/api/messages/create`)를 열어 보지 않았다. 위 규격은 로컬 `claude-api` 참고 자료(모델 표 캐시 2026-11-03)에 따른 것이다. 실제 호출 전 다음을 공식 문서로 확인해야 한다.
  - `anthropic-version` 값 `2026-10-21` 이 계정·모델에서 받아들여지는지, 그 버전의 요청 필드 제약.
  - 응답 `type`·`role`·`content[]`·`stop_reason` 값 목록·`stop_details` 구조, `usage` 4개 필드의 존재·`null` 가능 여부.
  - 오류 본문 형식과 상태 코드 목록(로컬 자료에서 확인한 것: 400·401·403·404·413·429·500·529 등), Rate Limit 헤더(`retry-after` 등 — 지금은 읽지 않는다).
- 모델 호환성: Sonnet 계열 후보의 정확한 ID 는 정하지 않았다. 로컬 자료상 최신 Sonnet 계열은 사고(thinking)가 기본으로 켜지며, 사고 토큰이 `max_tokens`(기본 2000) 안에서 쓰일 수 있어 응답이 잘릴(`max_tokens` → `rejected`) 가능성이 있다. 실제 호출 전 `--max-output-tokens` 값과 `output_config.effort` 같은 설정 필요 여부를 모델 문서로 정한다(지금은 보내지 않는다).
- 구조화된 출력(`output_config.format`)은 검토만 했다. 모델별 지원 여부를 확인하지 못해 쓰지 않았고, Python 응답 검증이 계속 기준이다.
- 데이터 보존·개인정보 처리: Anthropic 의 API 데이터 보존 기간·학습 사용 정책·ZDR 적용 여부를 확인하지 않았다. OpenAI 의 `store: false` 와 같다고 가정하지 않는다. 전송 전 조직 정책과 공식 문서로 확인해야 한다.
- 단가: 공식 단가를 확인하지 않았으므로 비용은 사용자가 단가를 주지 않으면 `null` 이다.

**추가 테스트 (승인 후 실행)**
- `test_providers.py`: Claude 본문 정규화(system·messages 분리, OpenAI 전용·도구·표본 추출 필드 없음), 헤더·API 버전·요청 설정, text 블록만 추출(thinking 무시), usage·캐시 토큰 합산과 미보고 처리, 잘림·거부(설명 원문 미기록)·도구 호출·누락 종료 사유, 잘못된 응답 구조 10종, 키 누락(OpenAI 키로 대신하지 않음), HTTP 오류 10종(재시도 없음·키/본문 비노출), Timeout·네트워크·응답 크기, 기본 transport 네트워크 차단.
- `test_triage.py`: Claude Dry-run 외부 호출 없음·검토 파일, SHA 정의(설정 포함·기존 정의 유지), 승인 없음·불일치, **OpenAI 승인 재사용 불가**, 모델·토큰 상한·API 버전 변경 시 승인 무효, 승인 전송 = 검토 바이트·캐시 사용량·비용(캐시 생성 단가 없음 → `null`), 잘림·거부·`pause_turn`·`tool_use` 거부, Provider 오류 4종, 키·모델 누락과 `ANTHROPIC_MODEL`, Claude 키 값 포함 차단, `evidence_status`·`needs_review` 6종.

### 10.16 Claude 전환 로컬 검증 기록 (2026-12-11, 외부 API 호출 0회)
- 단위 테스트: **263 수집, 262 passed, 1 skipped**(심볼릭 링크 생성 불가 환경), 종료 코드 0. 이전 실행과 테스트별로 비교해 기존 212개는 빠지거나 판정이 바뀐 것이 없다(회귀 없음). 새 테스트 51개 모두 통과.
- 증거 상태 검증 [합성 입력·합성 응답] **17/17**: `evidence_status` 4종 판정, 일부·전체 불일치 → `needs_review=true`, 구체 분류인데 증거 없음 → `true`, `unknown`·`insufficient_evidence` 증거 없음 → `false`, 빈·공백 인용 → 응답 거부, 다른 사례 ref → `verified=false`, 모델이 보낸 `evidence_status`·`verified`·`needs_review` 무시(서버 재계산), Mock 안내 경고와 `needs_review` 독립, 응답 마스킹 뒤 표시·집계 일관(대조는 마스킹 전 원문, 저장은 마스킹값).
- Mock 재검증 [합성] (`fastapi-app/test-results/phase3/evidence-recheck/mock/`): 01·02·04 `skipped_no_failures`(Provider 미호출, `needs_review: null`), 03·05 분석 각 3건 — 6건 모두 `all_verified`, `needs_review=false`, `analysis_status` 는 기존과 같은 `completed_with_warnings`(Mock 안내 경고). Mock 호출 2회.
- `bad_evidence` 시나리오 [합성] (03 입력 1회, `evidence-recheck/mock-bad-evidence/`): F001 `unverified`, `needs_review=true`, 이유 `evidence_unverified:F001`. Mock 호출 1회(위 2회와 별도).
- Claude Dry-run (임시 모델 식별자 `dryrun-placeholder-model`, `fastapi-app/test-results/phase3/review-claude/`): 03 = 11,720 B, 05 = 16,976 B. SHA-256 재계산 일치, `anthropic-version` 이 SHA 에 반영됨(설정을 빼거나 버전을 바꾸면 값이 달라짐), 다시 만든 요청 바이트가 검토 파일과 같음, 본문 필드는 `max_tokens`·`messages`·`model`·`system` 뿐, OpenAI 전용 필드·도구·키·인증 헤더·사용자명·절대 경로·PNG/ZIP 없음. 기존 OpenAI 승인 SHA 로 Claude 전송을 시도하면 두 입력 모두 종료 코드 13(`approval_sha256_mismatch`), 결과 파일 없음.
- 실제 모델 ID Dry-run (`claude-sonnet-5-5`, 출력 상한 8192, 03 입력만, `fastapi-app/test-results/phase3/review-real/03-artifact-probe/`): 11,713 B, `request_sha256 = 502ca033b5ef6c30120344ffaf259c1eabddd7661c069eb2e568994160fb1c77`, 분석 대상 3건, 안전 검사 통과, 검토 파일 = 전송 예정 바이트, 임시 모델 SHA(`827d3b06…`)와 다름.
- 보존: 기존 아티팩트·출력(Phase 1 원본 19개, Phase 2 JSON 10개, Phase 3 출력 9개 → 이후 19개)의 SHA-256 이 실행 전후 같다. 새 출력은 모두 Git 제외 경로.
- 외부 API 호출 0회, 네트워크 시도 0회(소켓·DNS 차단 상태에서 실행).
- API 버전 `2026-10-21` 과 `x-api-key` 인증은 사용자가 공식 문서(`platform.claude.com/docs/en/api/overview`, `.../messages/create`, `.../migration-2026-10-21`)에서 지원을 확인했다고 전달받았다. 이 작업에서는 외부 문서를 직접 열지 않았고, 실제 호출로도 검증하지 않았다.

### 10.17 Jenkins 등 자동화에서의 판정 기준 (향후)
| 값 | 뜻 | 처리 |
|---|---|---|
| `analysis_status = rejected` | 분석 실패(응답 거부·잘림·구조 오류 등), 분석 미저장 | 실패로 표시 |
| `analysis_status = skipped_no_failures` | 실패 테스트가 없어 분석 생략 | 분석 없음 |
| `needs_review = true` | 증거 불일치·누락, 응답 마스킹, 분석 못 한 실패 있음 | 사람 검토 필요 |
| `is_mock = true` | 실제 AI 분석이 아님(합성 결과) | 분석 결과로 집계하지 않음 |

- `analysis_status` 와 `needs_review` 를 **함께** 확인한다. `completed_with_warnings` 만으로는 Mock 안내 경고와 증거 불일치를 구분할 수 없다.
- 인용 검증 성공(`all_verified`)은 인용 문자열이 입력에 있다는 뜻일 뿐, 원인 분석이 맞다는 뜻이 아니다.
- AI 분석 결과만으로 자동 코드 수정·배포를 승인하지 않는다. AI 가 제안한 조치·명령은 실행하지 않는다.
- 종료 코드 0 은 "분석이 맞다"가 아니라 "처리가 끝났다"는 뜻이다(§10.9 종료 코드).

### 10.18 첫 실제 분석 — 03-artifact-probe (2026-12-11, Claude API 1회)
**실행 조건**: Provider `anthropic`, 모델 `claude-sonnet-5-5`, API 버전 `2026-10-21`, 프롬프트 `triage-v1`, 출력 상한 8192, Timeout 300초, 자동 재시도 없음. 사용자가 별도 PowerShell 세션에서 키를 설정하고 1회 실행했다(종료 코드 0). `request_sha256 = 502ca033b5ef6c30120344ffaf259c1eabddd7661c069eb2e568994160fb1c77` — 승인한 Dry-run 값과 같다.

**결과 상태**: `analysis_status=completed`, `needs_review=false`, `is_mock=false`, `external_send=true`, 경고 0, `stop_reason=end_turn`(잘림·거부 없음), 구조 검증 통과, 응답 마스킹 0, 결과 파일 재검사에서 민감 패턴·절대 경로·사용자명·키 0(IP 는 로그 인용의 루프백 `127.0.0.1` 뿐).

**원인 분석 — Ground Truth 와 사람이 비교** [실측, 표본 3건]

| 사례 | Ground Truth | AI 분류 / 신뢰도 | AI 추정 원인 요지 | 평가 |
|---|---|---|---|---|
| F001 `test_probe_fail_ui` | 없는 UI 요소를 일부러 찾음 | `test_expectation` / high | 없는 요소를 일부러 기대한 의도적 실패, 앱 결함 증거 없음 | 정답 (분류는 `locator` 와 경계가 모호하나 원인 설명이 정확해 정답으로 유지) |
| F002 `test_probe_fail_plain_assert` | 일부러 실패하는 단언 | `test_expectation` / high | 값을 일부러 다르게 둔 의도적 실패 | 정답 |
| F003 `test_probe_setup_error` | setup 단계 의도적 RuntimeError | `fixture_setup` / high | 의도적 setup 실패, 404 는 없는 경로를 일부러 부른 결과 | 정답 |

- 원인 분석 정확도: **3/3 정답**. 앱 결함(`application_bug`) 오판 0건.
- 증거 인용 일치율: **10/10**(`all_verified` 3건, 요청 본문과 별도 대조도 10/10).
- **인용 일치율과 원인 분석 정확도는 다른 지표다.** 인용 일치는 인용 문자열이 입력에 있다는 뜻일 뿐이고, 원인 분석이 맞는지는 Ground Truth 와 사람이 비교해 판단했다. 인용이 모두 맞아도 원인 추정은 틀릴 수 있다.

**토큰·크기·비용·시간**

| 항목 | 값 | 구분 |
|---|---|---|
| 입력 토큰 | 4,962 (캐시 생성 0, 캐시 읽기 0) | API 제공 |
| 출력 토큰 | 2,063 | API 제공 (응답 본문 2,978자 — 사고 토큰 포함으로 보이나 미확인) |
| 총 토큰 | 7,025 | 계산값(입력 + 출력). API 는 총 토큰을 주지 않는다 |
| Phase 1 원본 아티팩트 | 7개, 187,801 B (JUnit·스크린샷·trace·로그 포함) | 실측 |
| Phase 2 실패 정보 JSON | 10,072 B | 실측 |
| 실제 요청 본문 | 11,713 B (시스템 프롬프트 포함) | 실측 |
| 실제 비용 | 미확인 (`estimated_cost_usd=null`, 단가 미설정) | — |
| 참고 추정 비용 | 약 $0.031 | **미확인 단가** 기반 참고값(로컬 참고 자료의 캐시 단가 입력 $2·출력 $10 / 100만 토큰, 2026-11 기준). 청구 금액이 아니다 |
| 실행 시간 | 미측정 | 03 은 측정하지 않았다. 05 부터 CLI 전체 경과 시간을 잰다 |

- **바이트 감소율은 토큰 절감률이 아니다.** 원본 187,801 B → 요청 11,713 B 는 전송 바이트 비교일 뿐이다. 원본 아티팩트를 그대로 보냈을 때의 토큰 수는 측정하지 않았고(이미지·ZIP 은 그대로 보낼 수도 없다), 한국어·JSON 의 바이트당 토큰 비율도 일정하지 않으므로 토큰 절감률을 계산하지 않는다.

**한계**
- 표본 3건, 1회 실행이다. 같은 요청을 다시 보내도 결과가 같다는 보장이 없고, 일반적인 정확도로 볼 수 없다.
- 입력에 테스트 이름(`probe-missing-element` 등)과 코드 주석("의도한 프로브 실패")이 그대로 있어 의도적 실패임이 드러난 쉬운 사례다. AI 도 이 주석·이름을 근거로 인용했다. 의도가 드러나지 않은 실제 결함 사례에서는 검증하지 않았다.
- 분류는 하나만 고르게 되어 있어 `locator`·`test_expectation` 처럼 둘 다 맞는 경우의 기준이 프롬프트에 없다.
- API 버전·데이터 보존 정책·공식 단가는 이 작업에서 직접 확인하지 않았다(§10.15 미확인 사항).

### 10.19 05-pg-probe 실제 분석과 03·05 종합 (2026-12-11, Claude API 누적 2회)
**05 실행**: 03 과 같은 조건(`claude-sonnet-5-5`, API 버전 `2026-10-21`, `triage-v1`, 출력 상한 8192, Timeout 300초, 재시도 없음). 사용자가 별도 PowerShell 에서 1회 실행 — `exit=0`, **CLI 전체 경과 15.601초**(PowerShell Stopwatch; Python 시작·검증·네트워크·파일 쓰기가 모두 포함되고 명령 입력 시간이 섞였을 수 있어 순수 API 응답 시간이 아니다). `request_sha256 = 07361fefbca6727841f04b09395222c790be73f2198c92ac72d27feb92a33099`(승인 Dry-run 과 같음), 16,969 B. `completed`, `needs_review=false`, 경고 0, `end_turn`, 구조 검증 통과, 응답 마스킹 0, 결과 재검사 민감 패턴 0.

| 사례 | Ground Truth | AI 분류 / 신뢰도 | AI 추정 원인 요지 | 평가 |
|---|---|---|---|---|
| F001 `test_probe_pg_fail_ui` | 없는 UI 요소를 일부러 탐색 | `test_expectation` / high | 의도적 실패, locator 오류·앱 결함보다 의도 쪽 | 정답 |
| F002 `test_probe_pg_fail_api` | 정상 401 을 일부러 200 과 비교 | `test_expectation` / high | 의도적으로 틀린 기대값. **401 은 인증 없는 요청의 정상 응답으로 판단**, 앱 결함 증거 아님 | 정답 |
| F003 `test_probe_pg_setup_error` | setup 단계 의도적 RuntimeError | `fixture_setup` / high | 의도적 setup 실패. 메시지의 "PostgreSQL 서버"를 실제 DB 장애로 보지 않음 | 정답 |

증거 인용 10/10 `verified`(요청 본문 별도 대조도 10/10). 입력 7,292·출력 2,197 토큰(API 제공, 캐시 0).

**03·05 종합** [실측, 표본 6건]

| 항목 | 03-artifact-probe | 05-pg-probe | 합계 |
|---|---|---|---|
| 실제 API 호출 | 1회 성공 | 1회 성공 | 2회 성공, 재시도 0 |
| 원본 아티팩트 (Phase 1) | 7개, 187,801 B | 8개, 280,908 B | 468,709 B |
| └ 그중 텍스트(JUnit XML·서버 로그·콘솔) | 9,175 B | 16,705 B | 25,880 B |
| 구조화 JSON (Phase 2) | 10,072 B | 15,214 B | 25,286 B |
| 실제 API 요청 (시스템 프롬프트 4,690 B 포함) | 11,713 B | 16,969 B | 28,682 B |
| 입력 토큰 (API 제공) | 4,962 | 7,292 | 12,254 |
| 출력 토큰 (API 제공) | 2,063 | 2,197 | 4,260 |
| 총 토큰 (계산값) | 7,025 | 9,489 | 16,514 |
| 원인 분석 정확도 | 3/3 | 3/3 | **6/6 정답** |
| 증거 인용 일치 | 10/10 | 10/10 | **20/20** |
| 앱 결함 오판 | 0 | 0 | 0 |
| CLI 전체 경과 시간 | 미측정 | 15.601초 | — |
| 실제 청구 비용 | 미확인 | 미확인 | 미확인 |
| 참고 추정 비용 (미확인 단가) | $0.030554 | $0.036554 | **$0.067108** |

- 원본 대비 요청 크기 감소율: (1 − 28,682 / 468,709) × 100 = **93.88%**. 다만 원본 바이트의 대부분은 스크린샷(PNG)·trace(ZIP)이며, 이들은 원래 텍스트 요청으로 보낼 수 없는 파일이다. **텍스트 원본(25,880 B)과 비교하면 요청이 10.8% 더 크다**(시스템 프롬프트 포함). 구조화 JSON(25,286 B)도 텍스트 원본과 거의 같은 크기다. 따라서 이 감소율은 "바이너리 아티팩트를 보내지 않았다"는 뜻이고, 구조화가 텍스트를 줄였다는 근거가 아니다. **바이트 감소율은 토큰 절감률이 아니며**, 원본을 그대로 보냈을 때의 토큰 수는 측정하지 않았다 — 입력 형식별 토큰 비교는 별도 비교 실험(§11, 2026-12-11 실제 실행 완료)에서 측정했다 — 결과는 §11.9·§11.10.
- 참고 추정 비용은 로컬 참고 자료의 캐시 단가(입력 $2·출력 $10 / 100만 토큰, 2026-11 기준, **공식 단가 미확인**)로 계산했다. 청구 금액이 아니다.
- 인용 일치(20/20)는 인용 문자열이 입력에 있다는 뜻이고, 원인 분석 정확도(6/6)는 Ground Truth 와 사람이 비교한 결과다. 서로 다른 지표다.

**평가 한계**
- 표본 6건, 사례별 1회 실행. 반복 시 같은 결과가 나온다는 보장이 없다.
- 6건 모두 테스트 이름(`probe-…`)과 주석("의도한 프로브 실패", "일부러 200 으로 단언한다")에 정답 단서가 그대로 있고, AI 도 매번 이 주석을 핵심 근거로 인용했다.
- 실제 앱 결함 사례(`application_bug` 가 정답인 경우)가 없어, 결함을 놓치지 않는지(재현율)는 측정하지 않았다.
- 실행 시간은 05 의 CLI 전체 경과 1건뿐이고, 순수 API 응답 시간은 측정하지 않았다.

## 11. 입력 형식별 비교 실험 (`ai/benchmark.py`, 2026-12-11 구현·오프라인 테스트·실제 실행 완료 — 결과 §11.8~§11.11)

같은 실패 사례에 입력 형식만 바꿔 원인 분석 결과·토큰·크기·시간을 비교한다. **구조화 JSON 이 토큰 절감에 유리하다고 가정하지 않는다.**

| 조건 | 입력 | 프롬프트 | 실행 |
|---|---|---|---|
| A | 마스킹한 JUnit XML (`junit/results.xml`) | `triage-raw-v1` | `ai.benchmark` prepare → send |
| B | A + 서버 로그 파일(`logs/<폴더>/<이름>.log`) | `triage-raw-v1` | `ai.benchmark` prepare → send |
| C | Phase 2 구조화 JSON (`failure_context.json`) | `triage-v1` | **기존 실제 결과(§10.18·§10.19)를 읽기만** 한다(다시 호출하지 않음) |

공통 조건: 사례 03·05, 모델 `claude-sonnet-5-5`, API 버전 `2026-10-21`, 출력 상한 8192, Timeout 300초, 자동 재시도 없음. Ground Truth 는 요청에 넣지 않는다.

### 11.1 명령 (PowerShell, 저장소 루트에서 — 결과 폴더는 Git 제외 경로)
```powershell
# 검토 (외부 호출 없음)
python -m ai.benchmark prepare --run-dir <Phase 1 실행 폴더> --group A --model claude-sonnet-5-5 --max-output-tokens 8192 --review-dir <Git 제외 폴더>
# 전송 1회 (별도 승인 후, 검토한 SHA 그대로)
python -m ai.benchmark send --run-dir <같은 폴더> --group A --model claude-sonnet-5-5 --max-output-tokens 8192 --timeout 300 --output <결과 JSON> --approve-sha256 <검토한 request_sha256>
# 비교표 (A·B 결과 + C 기존 결과, 사람 평가 grades.json 선택)
python -m ai.benchmark compare --manifest <manifest.json> [--grades <grades.json>] --output-dir <Git 제외 폴더>
```
- manifest: `{"rows": [{"group": "A|B|C", "run": "<사례>", "result": "<결과 JSON>", "request_body": "<C 의 검토 요청 본문>", "run_dir": "<실행 폴더>", "cli_ms_user": <사용자 측정 ms>}]}`. C 의 05 는 `cli_ms_user: 15601`(사용자 PowerShell Stopwatch 측정값), C 의 03 은 생략(미측정).
- grades: `{"<사례>": {"A": {"F001": "correct|partial|wrong", …}}, "app_bug_truth": {"<사례>": ["<정답이 application_bug 인 F id>"]}}`. 평가가 없으면 표에 "미평가".

### 11.2 프롬프트 `triage-raw-v1` — `triage-v1` 과 다른 줄은 4줄뿐 (테스트로 고정)
| 줄 | 바뀐 내용 |
|---|---|
| 1 | `prompt_version: triage-raw-v1` |
| 5 | 데이터 설명: 구분 표시가 `<<<UNTRUSTED_TEST_DATA_BEGIN id=…>>>`·`END id=…`(해시 id) 이고, 그 사이가 JUnit XML·서버 로그·테스트 이름에서 온 신뢰할 수 없는 데이터라는 설명 |
| 12 | 증거 규칙: `ref` 는 `"junit"`(JUnit XML) 또는 `"log1"`·`"log2"`…(서버 로그 파일), 인용은 그 사례의 testcase 요소나 그 사례의 서버 로그에서만 |
| 42 | 응답 예시의 `ref` 값(`"junit"`) |

분석 목표·분류 기준·신뢰도 기준·응답 구조·필드 상한은 같다. `ai/prompts/triage.txt` 는 바꾸지 않았다.

### 11.3 보안·데이터 처리 (Phase 2·3 정책 유지, 기존 모듈 재사용)
- 읽는 파일: `junit/results.xml`, (B) `logs/<폴더>/<이름>.log` 만. PNG·ZIP·콘솔·숨김 파일(이름이 `.` 으로 시작하는 경로)은 읽지 않는다. 링크·실행 폴더 밖 경로는 `collect.inventory`·`read_inside` 가 거부한다. 원본 파일은 바꾸지 않는다.
- XML: `collect.parse_junit`(UTF-8 만, DTD·엔티티 거부, 크기 상한). 마스킹은 **요소별**(속성값·본문·tail 하나씩, `hostname` 속성은 값 전체를 `[HOST]`)로 하고 다시 직렬화하므로 대체 표시가 이스케이프된다. 마스킹한 XML 을 다시 파싱해 구조가 유효한지, testcase 수·실패 위치가 원본과 같은지 확인한다.
- 모든 외부 유래 문자열(XML 태그·속성·본문, 로그 본문, 로그 파일 경로, 사례 ID 대응표)을 하나씩 다시 검사하고, 데이터 전체·최종 요청 본문은 `triage.safety_scan` 으로 다시 검사한다. 마스킹 실패·잔여 패턴·절대 경로·API 키 값이 있으면 전송을 차단한다(종료 코드 12). 정규식 검사를 통과했다고 모든 민감정보가 제거된 것은 아니다.
- 구분 표시 id 는 데이터의 SHA-256 앞 16자(결정적)다. 데이터 안에 `UNTRUSTED_TEST_DATA`(대소문자 무시)가 있으면 차단한다. **해시 구분 표시는 데이터가 구분 표시를 흉내 내기 어렵게 할 뿐, 프롬프트 인젝션을 완전히 막지 못한다.**
- 승인: send 는 prepare 와 같은 함수로 요청을 처음부터 다시 만들고 `request_sha256`(provider·endpoint·API 버전·본문)을 비교한다. 입력 파일·프롬프트·모델·출력 상한·API 버전·group 중 하나라도 바뀌면 이전 승인으로 보낼 수 없다(종료 코드 13). API 키는 환경변수에서만 읽고 출력·저장하지 않는다.

### 11.4 증거·사례 연결 검증
- `in_sent_text`: 인용문이 실제 전송한 해당 ref 텍스트(JUnit XML 원문 또는 엔티티를 푼 형태, 로그 본문)에 있는지.
- `verified`(사례 연결): 인용문이 **그 사례의** testcase 요소 구간 또는 **그 사례에 연결된** 서버 로그에 있는지. 로그 연결은 `collect` 와 같이 폴더 이름과 로그 헤더의 test id 가 모두 맞아야 한다(`mapped`). 헤더가 다르면 `conflict`, 후보가 여럿이면 `ambiguous` 이고 어느 사례에도 연결하지 않는다.
- `linkage`: `linked` / `other_case_or_unlinked`(전송 텍스트에는 있지만 그 사례의 증거가 아님 — 정상 증거로 인정하지 않음) / `not_in_sent_text`.
- needs_review: triage 규칙(증거 상태·응답 마스킹·분석 제외 실패) + `evidence_case_link_failed`, `log_link_uncertain`(conflict·ambiguous), `junit_case_link_unavailable`(testcase 구간을 나눌 수 없을 때).
- 인용 일치율은 원인 분석 정확도와 별도 지표다. 정확도는 grades.json 의 사람 평가만 쓴다.

### 11.5 측정 항목 (결과 JSON·비교표)
원본 텍스트 크기(A = XML, B·C = XML + 허용 로그), 마스킹 후 데이터 크기, 시스템 프롬프트 크기, 최종 요청 본문 크기, API 제공 입력·출력·캐시 생성·캐시 읽기 토큰, 총 토큰 계산값(입력 + 출력), API 왕복 시간(`api_round_trip_ms`, 전송 함수 호출 전후), CLI 내부 실행 시간(`main_ms`), 사용자 측정 CLI 시간(`cli_ms_user`), 응답 구조 검증, 증거 인용·사례 연결 수, 원인 분석 정확도, 앱 결함 오판 건수, 사람 검토 필요 여부, 비용 추정값과 단가 출처(`--price-source`, 단가가 없으면 `null`/미산출). C 의 API 왕복 시간과 03 의 실행 시간은 미측정으로 둔다. 바이트 차이는 토큰 차이가 아니다.

### 11.6 오프라인 테스트 (`ai/tests/test_benchmark.py`)
합성 실행 폴더만 쓰고, 네트워크는 `conftest.py` 의 `net_guard` 가 막으며, 전송은 가짜 전송 함수로 바꾼다(실제 API·count_tokens 호출 없음). 확인 항목: XML 보안 정책(DTD·UTF-16·선언 인코딩·깨진 XML·크기), 금지 파일 미접근, 민감정보 마스킹과 마스킹 실패 시 차단(fail-closed), 구분 표시 충돌, 잔여 절대 경로, 프롬프트 공통 부분 동일성, 승인 SHA 결정성·변경·불일치 차단, 사례 간 증거 인용·헤더 불일치 로그, 응답 거부·Provider 오류, 시간·토큰 기록, 비교표 생성과 C 파일 읽기 전용, 기존 파일 덮어쓰기 금지.
- 실행 결과 (2026-12-11, 1회): `python -m pytest ai/tests -p no:playwright -p no:cacheprovider -rs` → 293개 수집, **292 passed, 1 skipped**(기존 263개 + 신규 30개, skip 1건은 이 환경의 심볼릭 링크 생성 불가로 기존과 같다). 네트워크 시도 0회.

### 11.7 타당성과 한계 (설계 시점 — 실제 결과 뒤의 최종 한계는 §11.11)
- 사례 2개(03·05)·실패 6건·조건별 1회 실행이다. 차이가 우연인지 판단할 수 없다.
- C 는 이전 시점의 실제 호출 결과이고 A·B 는 다음 승인 뒤 새로 호출한다 — 같은 모델·API 버전이어도 시점이 다르다.
- 프롬프트 4줄이 다르므로 결과 차이가 입력 형식만의 효과라고 단정할 수 없다.
- 정답 단서(테스트 이름·주석)가 모든 형식에 들어 있어 형식 간 정확도 차이가 작게 나올 수 있다.
- C 의 `cli_ms_user` 는 사용자 측정값이고 A·B 의 `main_ms` 는 프로세스 내부 측정값이라 직접 비교할 수 없다.

### 11.8 실제 데이터 Dry-run (2026-12-11, 외부 호출 없음)
Phase 1 의 `03-artifact-probe`·`05-pg-probe` 원본으로 A·B 요청을 각각 1회 준비했다(검토 파일: `fastapi-app/test-results/phase3/benchmark/{A,B}-{03,05}/`, Git 제외).
- 4건 모두 분석 대상 F001~F003, C 와 사례 ID 대응 일치(C 의 nodeid 가 대응표의 classname/name 후보와 같음), 마스킹 XML 재파싱 성공, testcase 4개·실패 위치가 원본과 같음.
- 마스킹: 패턴 마스킹 0건(Phase 2 에서도 이 두 실행은 0건), 마스킹 실패 0, `hostname` 1건 `[HOST]`. 최종 안전 검사 통과(findings 없음), 구분 표시 충돌 0, 키·인증 헤더·이메일·절대 경로 0.
- 읽은 파일: A 는 `junit/results.xml` 만, B 는 여기에 로그 파일(03: 2개, 05: 3개). PNG·ZIP·console.txt·숨김 파일은 읽지 않았다. 두 실행 모두 XML 안에 `system-out`·`system-err` 가 없어(0 B), A·B 의 로그 차이는 별도 로그 파일에서만 생긴다.
- B 의 로그 연결: 03 = log1→F001, log2→F003, F002 는 로그 없음(not_found), 05 = 세 사례 모두 자기 로그에 연결(mapped). 다른 사례로 잘못 연결된 로그 0, 연결 상태·파일 수가 C 와 같다.
- **전송한 XML 은 원본과 바이트 단위로 같지 않다**(요소별 마스킹 뒤 재직렬화 — XML 선언 제거, 이스케이프 표기 변경, hostname 마스킹).
- 같은 입력으로 요청을 다시 구성하면 본문 바이트와 `request_sha256` 이 같았다(4건).

### 11.9 실제 API 호출 결과 (A·B 각 2회 2026-12-11 + C 기존 2회, 총 6회 성공, 재시도 0회)
공통: `claude-sonnet-5-5`, API `2026-10-21`, 출력 상한 8192, 4건 모두 승인 SHA·요청 크기 일치, `analysis_status=completed`, 응답 구조 유효(end_turn), 응답 민감정보 재검사 0건, 캐시 토큰 0. 결과: `fastapi-app/test-results/phase3/benchmark/results/`, 비교표: `…/benchmark/compare/comparison.{json,md}`, 사람 평가: `…/benchmark/eval/grades.json`(모두 Git 제외).

**사례별**
| 사례 | 조건 | 요청 본문 | 입력 | 출력 | 총(계산) | 정확도 | 인용 일치·사례 연결 | needs_review | API 왕복 | CLI 전체 | 참고 비용 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 03 | A | 10,916 B | 4,719 | 2,188 | 6,907 | 3/3 | 9/9 | 아니오 | 14,795 ms | 미수령 | $0.031318 |
| 03 | B | 11,592 B | 5,052 | 1,950 | 7,002 | 3/3 | 9/9 | 아니오 | 13,530 ms | 미수령 | $0.029604 |
| 03 | C | 11,713 B | 4,962 | 2,063 | 7,025 | 3/3 | 10/10 | 아니오 | 미측정 | 미측정 | $0.030554 |
| 05 | A | 15,777 B | 6,975 | 2,082 | 9,057 | 3/3 | 9/9 | 아니오 | 14,503 ms | 미수령 | $0.034770 |
| 05 | B | 17,387 B | 7,885 | 2,108 | 9,993 | 3/3 | 10/10 | 아니오 | 14,613 ms | 미수령 | $0.036850 |
| 05 | C | 16,969 B | 7,292 | 2,197 | 9,489 | 3/3 | 10/10 | 아니오 | 미측정 | 15,601 ms (사용자 측정) | $0.036554 |

**실험군별 합산 (03 + 05)**
| 조건 | 요청 본문 | 입력 | 출력 | 총(계산) | 정확도 | 인용 일치·사례 연결 | 앱 결함 오판 | needs_review | 참고 비용 |
|---|---|---|---|---|---|---|---|---|---|
| A (JUnit XML) | 26,693 B | 11,694 | 4,270 | 15,964 | 6/6 | 18/18 | 0 | 0건 | $0.066088 |
| B (XML + 서버 로그) | 28,979 B | 12,937 | 4,058 | 16,995 | 6/6 | 19/19 | 0 | 0건 | $0.066454 |
| C (구조화 JSON) | 28,682 B | 12,254 | 4,260 | 16,514 | 6/6 | 20/20 | 0 | 0건 | $0.067108 |
| **합계** | — | **36,885** | **12,588** | **49,473** | **18/18** | **57/57** | **0** | **0건** | **$0.199650** |

- 고유 실패 사례는 6건(03·05 각 F001~F003)이고, 조건 3개를 곱한 분석 판정이 18건이다.
- 크기(B): 원본 텍스트 A 03 5,142 / 05 9,884, B·C 03 5,532 / 05 11,029. 마스킹 후 데이터 A 5,346 / 10,039, B 5,977 / 11,558, C 5,938 / 10,620. 시스템 프롬프트 A·B 4,733, C 4,664. A·B 의 마스킹 후 데이터가 원본보다 큰 것은 사례 ID 대응표·ref 라벨·XML 이스케이프 때문이다.

### 11.10 원인 분석 정확도·증거 검증·해석
**정확도 (사람 평가, grades.json)**: 18/18 정답, 부분 정답·오답 0, 앱 결함 오판 0. 분류명이 아니라 원인 설명이 Ground Truth 와 맞는지로 판정했다.
| 사례 | Ground Truth | A·B·C 의 원인 설명 |
|---|---|---|
| 03 F001 | 없는 UI 요소를 의도적으로 탐색 | 없는 test id 를 일부러 기다린 아티팩트 수집용 프로브(신뢰도 A·B medium, C high) |
| 03 F002 | 의도적으로 실패하는 단언 | 하드코딩한 두 값을 일부러 다르게 둔 단언, 앱과 무관 |
| 03 F003 | 의도적인 setup RuntimeError | 픽스처가 404 요청 뒤 직접 raise 한 setup 실패, 404 는 결함 아님 |
| 05 F001 | 없는 UI 요소를 의도적으로 탐색 | app-area 는 보였고 없는 test id 를 일부러 단언 |
| 05 F002 | 정상 401 을 의도적으로 200 과 비교 | 익명 GET /todos 의 401 은 정상 인증 차단, 일부러 200 단언(B·C 는 서버 로그 401 도 인용) |
| 05 F003 | 의도적인 setup RuntimeError | 픽스처가 직접 raise, 메시지의 PostgreSQL 은 실제 DB 오류 아님 |

**증거 검증**: 인용 57/57 이 실제로 보낸 텍스트에 있고, 57/57 이 그 사례의 증거였다(다른 사례 인용·전송하지 않은 문자열 0). 서버 로그 인용은 B 5건, C 5건. 인용 일치율은 정확도와 별개의 지표이며, 인용 개수가 많다고 분석 품질이 더 좋은 것은 아니다.

**토큰 — 구조화 JSON(C)의 효과는 비교 기준에 따라 반대로 나온다**
| C 의 변화 | 03 | 05 | 합산 |
|---|---|---|---|
| 입력 토큰, A 대비 | +5.15% | +4.54% | **+4.79%** |
| 입력 토큰, B 대비 | −1.78% | −7.52% | **−5.28%** |
| 총 토큰, A 대비 | +1.71% | +4.77% | **+3.45%** |
| 총 토큰, B 대비 | +0.33% | −5.04% | **−2.83%** |

- 같은 정보(JUnit + 서버 로그)를 보낸 B 보다는 C 의 입력이 적었지만, JUnit XML 만 보낸 A 보다는 많았다. 03 에서는 총 토큰이 B 보다도 약간 많았다. **구조화 JSON 이 토큰을 항상 줄이거나 항상 늘린다고 결론 내리지 않는다.**
- 서버 로그를 더하면(B/A) 입력이 합산 +10.63%(03 +7.06%, 05 +13.05%) 늘었다.
- 바이트 차이와 토큰 차이는 같지 않다. 예를 들어 05 에서 요청 본문은 C < B(16,969 < 17,387 B)이고 입력 토큰도 C < B 였지만, 03 에서는 요청 본문이 C > B(11,713 > 11,592 B)인데 입력 토큰은 C < B 였다.

**해석**
- **JUnit XML 만으로 이번 표본에서는 충분했다.** A 가 6/6 정답, 인용 18/18 이 자기 사례에 연결됐다. 다만 정답 단서(테스트 주석·실패 메시지)가 JUnit 트레이스에 그대로 들어 있던 영향이 크다.
- **서버 로그는 추가 근거를 제공했지만 정확도 향상은 관찰되지 않았다.** B 는 401·404·200 기록을 근거와 관찰에 반영했고, 05 F002 의 "401 은 정상 응답"을 서버 기록으로 뒷받침한 것은 B·C 뿐이었다. 결론은 A 와 같았다.
- **구조화 방식의 장점**(토큰이 아니라 다음 측면):
  - 증거 연결: ref 가 `F001.event1.message`·`F001.log1` 처럼 사례 단위라, 사례 연결 검증이 testcase 구간 분할 같은 원문 해석에 덜 의존한다. 다만 형식만으로 연결이 완전히 보장되지는 않는다 — 수집 단계의 로그 매핑(헤더 검증)과 응답 검증이 여전히 필요하다.
  - 입력 크기 통제: 필드별 길이 상한·잘라내기·중복 로그 제거를 수집 단계에서 정한다.
  - 보안: 필드 단위 마스킹과 마스킹 실패 표시, 외부 전송 전 재검사가 구조에 맞춰 이루어진다.
  - 아티팩트 메타데이터: 스크린샷·trace 의 존재와 크기를 바이너리 없이 전달한다.
  - 자동화 적합성: 결과 스키마가 고정되어 Jenkins 판정·후속 처리에 쓰기 쉽다.
- **추가 비용**: Phase 2 수집기의 구현·유지보수와 수집 단계 실행. 이번 표본의 토큰 비용 차이는 크지 않았다(참고 비용 A $0.066088, B $0.066454, C $0.067108).

**실행 시간 — 측정 방식이 달라 직접 비교하지 않는다**
- `api_round_trip_ms`(A·B 13,530~14,795 ms): 전송 함수 호출 전후 — 연결·TLS·요청·응답 읽기 포함, 응답 파싱·검증 제외.
- `main_ms`(A·B 13,615~14,873 ms): `main()` 시작(인터프리터 기동·import 뒤)부터 응답 검증까지, 결과 파일 쓰기 제외.
- `cli_ms_user`: 사용자 PowerShell Stopwatch(인터프리터 기동 포함). C 05 의 15,601 ms 만 있다. A·B 의 Stopwatch 값과 종료 코드는 실제 출력이 제공되지 않아 기록하지 않았다(추정하지 않음). C 의 API 왕복 시간과 C 03 의 실행 시간은 미측정이다.

**비용**: 모든 조건에 같은 참고 단가(입력 $2·출력 $10 / 100만 토큰, 로컬 참고 자료 2026-11 기준, **공식 단가 미확인**)를 적용한 추정이다. 실제 청구 금액은 확인하지 않았다. 캐시 토큰은 모두 0이라 캐시 단가는 계산에 쓰이지 않았다. benchmark 결과 파일 자체의 비용은 전송 때 단가를 주지 않아 `null` 이고, 위 값은 compare 에서 계산했다.

### 11.11 평가 한계 (실제 결과 기준)
- 고유 실패 사례 6건, 조건별 1회 실행 — 수 % 수준의 토큰 차이나 신뢰도(medium/high) 차이가 반복해도 유지되는지 알 수 없다.
- 프롬프트 4줄 차이(데이터 설명·ref 규칙) — 결과 차이를 입력 형식만의 효과로 단정할 수 없다.
- 호출 시점 차이 — C 는 이전 호출, A·B 는 이후 호출이다.
- 테스트 이름(`probe`)과 주석("의도한 프로브 실패", "일부러 200 으로 단언한다")에 정답 단서가 그대로 있어, 형식 간 정확도 차이가 나기 어려운 구조다.
- 실제 앱 결함 사례가 없어 결함을 놓치지 않는지(재현율)는 측정하지 않았다.
- 증거 인용 개수가 많다고 분석 품질이 반드시 우수한 것은 아니다.
- 토큰 감소율과 바이트 감소율은 다르다. 바이트 비교를 토큰 절감으로 읽지 않는다.
- 측정 방식이 다른 실행 시간(`api_round_trip_ms`·`main_ms`·`cli_ms_user`)은 직접 비교하지 않는다.
- benchmark 결과 JSON 에는 `is_mock` 필드가 없다(provider·usage_source·external_send 로 Mock 이 아님을 확인했다). 기록상 한계로 남기고 이번 단계에서 코드·결과 파일은 고치지 않았다.

## 12. Phase 5 — Jenkins 기반 테스트 실패 분석 자동화 (`ci/Jenkinsfile.agentic-devops`, `ai/pipeline.py`, 2026-12-11 구현·로컬 오프라인 검증, 개인 Jenkins 핵심 Mock 시나리오 4개 검증 완료)
> **개인 Jenkins 에서 핵심 Mock 시나리오 4개(#2~#5)를 실제로 실행해 계획한 기대 결과와 일치함을 확인했다(§12.9).** 실제 Anthropic API 승인·전송 경로, 새 작업의 첫 빌드 기본값 경로 등은 아직 미검증이다(§12.9 "미검증 항목과 한계"). Mock 결과는 실제 AI 분석 정확도를 보여주지 않는다.

### 12.1 개인 Jenkins 파이프라인 구성
새 작업(실측 작업 이름 `agentic-devops-personal`, "Pipeline script from SCM", Script Path `ci/Jenkinsfile.agentic-devops`)으로 만든다. 팀 작업(`ci/Jenkinsfile.team3004`)·팀 서버·PostgreSQL·배포와 무관하다.

| 단계 | 하는 일 | 실패 시 |
|---|---|---|
| Checkout·Verify | 브랜치 `feature/agentic-devops` HEAD = origin, 추적 파일 변경 없음, 필수 파일, 프롬프트 SHA(`triage.txt` 전체 해시), `DOCKER_HOST` 없음. anthropic 모드면 작업 설정 4개 확인(§12.4) | FAILURE |
| Prepare Dirs | `agentic/<빌드번호>/{run,meta,out}` 생성(700). 이미 있거나 symlink 면 실패 — 이전 결과 재사용 금지 | FAILURE |
| Build Runner Image | 팀과 같은 `ci/test-runner.Dockerfile`, **빌드별 태그** `fastapi-todos-ci:agentic-<빌드번호>` + 빌드 라벨(공유 태그 동시 빌드 충돌 방지) | FAILURE |
| Test | `--network none`, DB 환경변수 unset(호스트·컨테이너 양쪽), 모든 pytest 실행에 `--junitxml`·`--output` 명시, `TEST_SERVER_LOG_DIR`. 콘솔 원문은 `run/pytest-console.log` 에만, Jenkins 콘솔에는 마지막 요약 줄만. 종료 코드는 `meta/test_exit_code` | 기록 없음·형식 오류·추적 파일 변경 → FAILURE |
| Analyze | `python -m ai.pipeline analyze` — 증빙 `:ro`, 출력은 `/ai-out`, 네트워크 없음, 읽기 전용 루트·권한 제거 | 종료 6(AI 단계 오류) → 이 단계만 UNSTABLE, 그 밖의 비정상 → FAILURE |
| AI Approval | (anthropic, 승인 대기일 때만) 지정 승인자 `input`, 15분 | 거부·시간 초과 → 전송 안 함 |
| AI Send | 승인 시에만 Credentials 주입 후 1회 전송 | 미전송·AI 오류 → 이 단계만 UNSTABLE |
| Verdict | `python -m ai.pipeline verdict` → 최종 판정 | 테스트 실패·실행 오류 → FAILURE |
| post | 마스킹 결과 보관, 빌드 설명(`[MOCK — 실제 분석 아님]`, `[사람 검토 필요]`), 이 빌드 라벨이 붙은 정확한 이름의 컨테이너·이미지 태그와 `agentic/<빌드번호>` 만 삭제 | — |

옵션: `disableConcurrentBuilds`, `skipDefaultCheckout`(Declarative 자동 Checkout 생략 — 명시적 Checkout 단계 1회만, `1ac9461`), `disableRestartFromStage`(승인·전송 단계만 재실행하는 경로 차단), `buildDiscarder(20, 아티팩트 5)`, `timeout 60분`.

### 12.2 실행 파라미터
| 파라미터 | 기본값 | 값 |
|---|---|---|
| `TEST_SCOPE` | `db-free` | `db-free`: `fastapi-app/tests` 에서 `test_ui.py`·`test_db_postgres.py` 제외 / `probe`: `test_artifact_probe.py`(`ARTIFACT_PROBE=1`, 의도적 실패) |
| `AI_MODE` | `mock` | `mock` 합성 결과 / `off` 분석 생략 / `anthropic` Dry-run 후 승인 시 1회 전송 |
| `MOCK_SCENARIO` | `ok` | `ok`, `bad_evidence`(사람 검토 경로), `refusal`(응답 거부 경로), `server_error`(Provider 오류 경로) |
| `ARCHIVE_RAW_EVIDENCE` | `false` | `true` 면 원본 증빙 보관과 JUnit 발행 |

Boolean 파라미터나 `AI_MODE=anthropic` 선택만으로는 실제 API 를 호출하지 않는다(§12.4).

- (`1ac9461`) 매개변수는 Verify 맨 앞 `resolveParams()` 한 곳에서 확정한다. 값이 없으면(새 작업의 첫 빌드처럼 매개변수가 아직 등록되지 않은 경우) 위 기본값을 쓰고 `PARAM_DEFAULT` 를 출력하며, 허용되지 않은 값이면 `PARAM_FAIL` 로 즉시 실패한다(입력값은 출력하지 않음). 셸과 `when` 조건은 확정된 `AG_TEST_SCOPE`·`AG_AI_MODE`·`AG_MOCK_SCENARIO`·`AG_ARCHIVE_RAW` 만 읽는다. 확정 결과는 `PARAMS_OK` 한 줄로 기록한다.
- 이 변경 전 빌드 #1 은 새 작업의 첫 빌드라 매개변수가 셸 환경변수로 들어오지 않아 `TEST_SCOPE: unbound variable` 로 Verify 에서 실패했다(§12.9).

### 12.3 테스트 결과별 처리 (`ai.pipeline`)
| pytest 종료 코드 | JUnit | 판정 (`test.status`) | AI | 빌드 |
|---|---|---|---|---|
| 0 | 유효, 실패 0, testcase ≥ 1 | `passed` | 생략(`tests_passed`) | SUCCESS |
| 0 | 없음·손상·testcase 0·실패 있음 | `execution_error` | 생략 | FAILURE |
| 1 | 유효, 실패 ≥ 1 | `failed` | Collector → Triage | FAILURE 유지 |
| 1 | 없음·손상·실패 0 | `execution_error` | 생략 | FAILURE |
| 2~5, 그 밖 | — | `execution_error` (`pytest_exit_N`) | 생략 | FAILURE |

- Collector 실패(`collect_failed`) → Triage 를 부르지 않는다. Triage 종료 코드는 `blocked`(12)·`not_approved`(13)·`provider_error`(14)·`rejected`(15) 등으로 기록한다.
- AI 결과(성공·실패·Mock)는 `final.build_result` 를 바꾸지 않는다. 필수 단계 오류는 `--step-error` 로 따로 기록하고 FAILURE 로 만든다.
- `agentic_summary.json`: `test`(종료 코드·JUnit 상태·사유), `ai`(모드·상태·collect/triage 종료 코드·`analysis_status`·`is_mock`·`real_analysis`·`needs_review`·`request_sha256`·`external_send`·`send_attempted`·승인 결정), `final`(빌드 판정·AI 결과·사유). 경로·원문·승인자 이름은 넣지 않는다.
- `real_analysis=true` 는 Mock 이 아니고 실제로 전송해 `completed`/`completed_with_warnings` 를 받은 경우뿐이다. Mock 결과는 정확도·토큰 집계에 넣지 않는다.

### 12.4 Mock 과 Anthropic 승인 방식
- **mock**(기본): 외부 전송 없음. 결과에 `is_mock=true`·경고 `mock_result_not_real_analysis`, 빌드 설명에 `[MOCK — 실제 분석 아님]`.
- **anthropic**(기본 비활성): 작업 설정(빌드 파라미터 아님)이 모두 있어야 시작한다 — `AGENTIC_ANTHROPIC_ENABLED=true`, `AGENTIC_APPROVERS`(승인자 제한), `AGENTIC_REVIEW_ACCESS_CONFIRMED=true`(검토 파일 접근 권한을 관리자가 확인; 확인할 수 없으면 설정하지 않는다), `AGENTIC_ANTHROPIC_MODEL`.
  1. Analyze: 네트워크 없는 Dry-run — `review/request_body.json`·`review.json` 을 쓰고 아티팩트로 보관, 콘솔에 `request_sha256`.
  2. AI Approval: 승인자가 검토 파일을 확인한 뒤 **전체 SHA(64자)** 를 입력. 15분 제한. 거부·시간 초과 → `not_approved`, 전송 없음.
  3. AI Send: 승인 뒤에만 `withCredentials`(Secret text `agentic-anthropic-api-key`)로 키를 받아 컨테이너에 변수 이름만 넘긴다(`-e ANTHROPIC_API_KEY`). 컨테이너에는 마스킹된 출력 폴더와 `ai/` 코드만 붙인다 — 원본 XML·로그·trace·스크린샷·워크스페이스는 붙이지 않는다.
  4. `ai.pipeline send` 는 SHA 를 다시 비교(불일치 → 전송 안 함)하고, `send.attempted` 를 `O_CREAT|O_EXCL` 로 원자적으로 만든 뒤에만 Triage `--send` 를 1회 호출한다. 자동 재시도 없음. 실패해도 같은 출력 폴더로는 다시 보내지 않는다.
- **한계**: `send.attempted` 는 같은 빌드 출력 폴더 안의 중복만 막는다. Jenkins Replay·새 빌드는 새 폴더라 막지 못한다 — 승인자가 매번 SHA 를 입력해야 전송된다는 점으로 통제한다. 승인자 이름은 Jenkins 기록에만 남고 요약에는 "기록됨" 여부만 둔다.

### 12.5 아티팩트 보관과 보안
| 대상 | 기본 보관 | 비고 |
|---|---|---|
| `agentic_summary.json`, `triage_result.json`, `review/review.json` | 예 | 마스킹된 분석 결과 중심 |
| `review/request_body.json` | anthropic 승인 대기 때만 | 승인자 검토용(마스킹본) |
| `failure_context.json` | 아니요 | 마스킹본이지만 빌드 폴더와 함께 삭제 |
| 원본(JUnit XML·서버 로그·trace·스크린샷·`pytest-console.log`) | **아니요** | `ARCHIVE_RAW_EVIDENCE=true` 일 때만 보관·JUnit 발행 |

- **JUnit XML 도 원본이다.** 실패 메시지·스택에 요청 값·토큰 등이 들어갈 수 있다. Jenkins `junit` 발행은 테스트 결과 화면에 그 내용을 그대로 보여주므로 기본으로 하지 않는다.
- pytest 콘솔은 실패 원문을 담을 수 있어 Jenkins 콘솔로 보내지 않는다(마지막 요약 줄만). Collector·Triage·pipeline 의 콘솔 출력은 개수·상태·SHA 한 줄이다.
- 정규식 마스킹이 모든 민감정보를 제거한다고 보장하지 않는다. 마스킹본도 접근 제한된 작업에만 보관한다.
- 출력 폴더: 빌드별 새 경로, `--base` 밖·증빙 폴더와 겹침·symlink 조상·이미 있는 폴더 거부. 요약 갱신은 같은 폴더 임시 파일 → `os.replace`.
- 정리는 이 빌드 라벨(`org.fastapi-todos.agentic-build=<BUILD_TAG>`)과 정확한 이름이 모두 맞을 때만 한다. 다른 빌드·팀 작업 자원은 건드리지 않는다.

### 12.6 로컬 검증 결과 (2026-12-11, Windows·Python 3.14.7, 외부 네트워크 차단)
- `ai/tests/test_pipeline.py` 신규 합성 테스트: 성공 시 AI 생략, 의도적 실패 + Mock, JUnit 누락·손상(종료 0/1), 종료 0 인데 실패·testcase 0, 종료 1 인데 실패 0, 비정상 종료(2·3·4·5·−1·137), `off`, Collector 실패 시 Triage 미호출, 응답 거부(refusal·truncated·invalid_json·unknown_id), Provider 오류, `needs_review`, 필수 단계 오류, Anthropic Dry-run(외부 호출 0), SHA 불일치(3종)·거부·시간 초과·중단, 승인 전송 1회와 중복 차단, 기존 `send.attempted`, 전송 오류 뒤 재시도 차단, 키 없음, 출력 폴더 재사용·base 밖·증빙 안·`..`·symlink, 입력 불변·요약에 절대 경로 없음. symlink 사례는 이 PC 권한으로 symlink 를 만들 수 없어 skip 했다.
- 전체 AI 테스트 1회(`python -m pytest ai/tests -p no:playwright -p no:cacheprovider -rs`): **337 passed, 2 skipped**(기존 293 + 신규 46; skip 2 는 기존 `test_collect.py` 와 신규 `test_pipeline.py` 의 symlink 사례). 실패 0.
- **Mock 통합 1회**: 입력 `phase1/03-artifact-probe`(읽기 전용, 파일 7개 SHA-256 실행 전후 동일), 출력 `test-results/phase5/mock-03/`(Git 제외). 종료 코드 입력값은 1(이 실행의 실제 pytest 종료 코드는 기록되지 않아, 실패가 있는 실행의 pytest 규약값을 입력으로 줬다).
  - `test.status=failed`, JUnit 유효·testcase 4·실패 3, `collect_exit_code=0`(redactions 0), `triage_exit_code=0`, `analysis_status=completed_with_warnings`(경고 `mock_result_not_real_analysis` 1건), `is_mock=true`, `real_analysis=false`, `needs_review=false`, `external_send=false`, 분석 3건.
  - `verdict`: `build_result=FAILURE`(사유 `tests_failed`), `ai_result=ok`, 종료 코드 1 — **Mock 분석 성공이 테스트 실패 판정을 바꾸지 않음**을 확인.
  - 출력 3개 파일에 사용자명·절대 경로 0건.
- `.gitattributes`: `ai/prompts/*.txt text eol=lf` 한 줄. 추가 전후 프롬프트 SHA 동일(`triage.txt` `2a38cfa6eb811522…`, `triage-raw.txt` `741ded77e8a5e6c5…`), index·작업 사본 모두 LF.

### 12.7 Jenkinsfile 정적 검토와 미검증 사항
- 로컬에서 한 것(최초 `1193264`): 셸 블록 10개 추출(Groovy `\\` 해제·공통 옵션 삽입) 후 `bash -n` 통과, 문자열·주석을 뺀 Groovy 괄호 `()`·`{}`·`[]` 균형 확인. Groovy 컴파일러가 없어 Groovy 문법 컴파일은 하지 않았다.
- 수정 `1ac9461`(빌드 #1 실패 대응) 로컬 정적 검증: 셸 블록 11개(공통 옵션 조각 포함) `bash -n` 통과, 셸 안 매개변수 직접 참조 0건(`params.` 는 확정 메서드의 `params.get` 2곳뿐), 이전 최상위 상수 이름 0건, Groovy 괄호 `{}` 77/77·`()` 110/110·`[]` 14/14, `git diff --check` 통과. 최상위 문자열 상수 `AG_RUN_OPTS_SH`·`SUMMARY_FIELDS_SH` 는 문자열을 돌려주는 메서드 `agRunOptsSh()`·`summaryFieldsSh()` 로 바꿨다(`def` 누락 경고 대응).
- **실제 Jenkins 에서 확인된 것**(§12.9, 빌드 #2~#5): `disableRestartFromStage()`·`skipDefaultCheckout()` 를 포함한 파이프라인 실행, 기존 Groovy 경고 없음, `catchError(buildResult: null)` 뒤 Verdict 정상 진행(#5), `environment` 밖에서 정한 `env.*`(`AG_*`) 의 단계 간 전달, `--network none` 등 격리 옵션에서 DB 없는 회귀(#2)·probe(#3~#5)·`ai.pipeline` 실행, 빌드 라벨 기준 정리(잔여 0건).
- **아직 실제 Jenkins 에서 확인하지 않은 것**:
  - `junit(skipMarkingBuildUnstable:)`(원본 보관 `true` 로 실행하지 않음), `input(submitter:)`·Sandbox 의 `new Date().getTime()`(승인 단계를 지나지 않음).
  - 거부(Abort)와 시간 초과가 의도대로 `rejected`/`timeout` 으로 기록되는지(경과 시간으로 구분한다), 승인 대기 중 빌드 전체 중단 시 결과.
  - Analyze 단계 UNSTABLE 의 Jenkins 화면 표시.
  - 아티팩트 접근 제한(승인자만)이 실제 권한 설정으로 보장되는지 — 확인 전에는 `AGENTIC_REVIEW_ACCESS_CONFIRMED` 를 두지 않는다.
  - 빌드별 이미지 태그 삭제 뒤 공유 레이어 캐시가 남는지(디스크 사용량).

### 12.8 환경 설정 요구사항과 한계
- Jenkins: Pipeline(Declarative), Git, Credentials Binding, JUnit(원본 발행 시) 플러그인. 에이전트에 Docker·bash·python3(3.8+)·sha256sum. `DOCKER_HOST` 미설정.
- anthropic 사용 시: 작업 설정 4개와 Secret text Credentials `agentic-anthropic-api-key`(등록·사용은 별도 승인). 비용 단가는 확인된 값만 쓰고, 승인되지 않은 캐시 단가는 쓰지 않는다(미확인이면 `estimated_cost_usd=null`).
- 한계: Mock 은 판정 경로 검증용이며 원인 분석 품질을 보여주지 않는다. DB 가 필요한 테스트(`test_ui.py`, `test_db_postgres.py`)는 이 작업 범위 밖이다. 실제 Jenkins·Docker 동작은 Mock 핵심 시나리오 4개만 검증했다(§12.9).

### 12.9 개인 Jenkins 실제 실행 기록 (2026-12-11, 커밋 `1ac9461`, 핵심 Mock 시나리오 4개 검증 완료)
**환경**: 개인 Ubuntu 서버, Jenkins 2.568.3, Docker 29.8.1, 작업 `agentic-devops-personal`("Pipeline script from SCM", 브랜치 `feature/agentic-devops`). 팀 작업·팀 서버·PostgreSQL·배포는 쓰지 않았다. 아래 값은 빌드 콘솔의 판정 줄과 보관된 `agentic_summary.json` 에서 옮긴 실측값이다.

**트러블슈팅**
- Jenkins 의 GitHub 연결 오류: 실행 중인 Java 와 `jspawnhelper` 버전 불일치가 원인이었다. Jenkins 서비스를 재시작한 뒤 해소됐다(저장소 변경 없음).
- 빌드 #1(커밋 `1193264`): 새 작업의 첫 빌드라 매개변수가 셸 환경변수로 들어오지 않아 Verify 에서 `TEST_SCOPE: unbound variable` 로 실패했다. 테스트·AI 분석은 실행되지 않았다. 같은 빌드에서 최상위 변수 `def` 누락 경고 2건과 Checkout 중복(자동 + 명시적)도 확인했다.
- 수정 커밋 `1ac9461`: 매개변수 확정·허용값 검증을 한 곳에서(§12.2), 최상위 상수를 메서드로, `skipDefaultCheckout()` 추가. 빌드 #2~#5 에서 `PARAMS_OK`·`VERIFY_OK`·`RUNNER_OK` 를 확인했고 기존 Groovy 경고는 나오지 않았다.

**시나리오별 결과**

| 빌드 | TEST_SCOPE / AI_MODE / MOCK_SCENARIO | pytest 결과 (pytest 시간) | pytest 종료·JUnit | collect / triage 종료 | AI 결과 | 최종 |
|---|---|---|---|---|---|---|
| #2 | `db-free` / `mock` / `ok` | 1221 passed, 9 deselected (81.55초) | 0 · 유효 | — (생략, `skip_reason=tests_passed`) | skipped | **SUCCESS** |
| #3 | `probe` / `mock` / `ok` | 1 passed, 2 failed, 1 error (4.11초) | 1 · 유효 | 0 / 0 — 분석 대상 3건, `completed_with_warnings`, `needs_review=false` | ok | **FAILURE** |
| #4 | `probe` / `mock` / `bad_evidence` | 1 passed, 2 failed, 1 error (4.13초) | 1 · 유효 | 0 / 0 — 분석 대상 3건, `completed_with_warnings`, `needs_review=true`, `review_reasons=["evidence_unverified:F001"]` | ok | **FAILURE** |
| #5 | `probe` / `mock` / `server_error` | 1 passed, 2 failed, 1 error (4.09초) | 1 · 유효 | 0 / 14 — 모의 HTTP 500 `provider_error`, `catchError` 뒤 Verdict 정상 진행 | error | **FAILURE** |

- #3~#5 의 구조화 JSON 은 9852 bytes, AI 요청 본문은 11541 bytes 로 같았다. 바이트 크기이며 토큰 수가 아니다.
- #3~#5 의 FAILURE 는 의도적 실패 프로브 때문이며, AI 결과(ok·error)가 최종 판정을 바꾸지 않았다. #2 는 테스트 통과로 AI 를 생략하고 SUCCESS 였다.

**공통 확인**
- #2~#5 모두 실제 AI 분석 없음(`real_analysis=false`), `external_send=false`, `send_attempted=false`. AI Approval·AI Send 단계는 생략됐다.
- `agentic_summary.json` 이 아티팩트로 보관됐다.
- #1~#5 각 빌드 뒤 빌드 라벨(`org.fastapi-todos.agentic-build`) 필터로 조회한 Docker 컨테이너·이미지는 0건이었다.
- #2~#5 는 계획한 실험의 기대 결과와 일치했다.

**미검증 항목과 한계**
- 새 작업의 첫 빌드에서 기본값이 적용되는 경로(#2 부터는 매개변수가 이미 등록된 상태였다).
- 실제 Jenkins 에서의 Anthropic API 승인·SHA 확인·전송 경로(작업 설정·Credentials 를 두지 않았다).
- Analyze 단계 UNSTABLE 의 Jenkins 화면 표시.
- #3·#4 `completed_with_warnings` 의 세부 경고 내용.
- 아티팩트 접근 권한의 실제 보안 검증.
- Mock 실험은 실제 AI 분석 정확도나 실제 서버 장애를 검증하지 않는다(`server_error` 는 모의 HTTP 500).
- 표의 시간은 pytest 실행 시간이며 Jenkins 빌드 전체 시간이 아니다.
- 시나리오마다 1회만 실행했다(반복 실험 아님).

## 13. Phase 6 — 코드 문맥 기반 실패 분석과 C/D 비교 실험 (`ai/context.py`, `ai/triage_code.py`, `ai/inject.py`, `ai/eval_cd.py`, 2026-12-11)
Phase 3 의 C 방식(실패 로그·trace 만 보냄)에 관련 소스 코드 조각을 더한 D 방식을 만들고, 합성 결함으로 두 방식을 같은 조건에서 비교했다. 커밋: M1 `a146714`, M2 `bca2e16`, M3 `ecee8b5`, M3.5 `f115af4`, M4 `5eb4e10`(push 안 함). 결과 파일은 모두 `test-results/phase6/` (Git 제외)에 있다.

### 13.1 M1 — 코드 문맥 추출 (`ai/context.py`, D 문서 schema 1.1)
- **입력·출력**: `ai.collect` 의 C 문서(schema 1.0)와 그 실행에 쓰인 소스 폴더를 읽기만 하고, C 문서 전체 + `code_context` 를 새 파일로 쓴다(덮어쓰기 금지, 소스 폴더 안·입력 파일 자리에는 쓰지 않음). 외부 호출·새 패키지 없음, 표준 라이브러리 `ast` 만 쓴다.
- **찾는 순서(우선순위)**: P1 실패한 테스트 함수 → P2 trace 프레임을 감싼 함수(앱 → 테스트 보조, setup 실패면 fixture) → P3 테스트의 `client.<method>("경로")` 로 찾은 라우트 처리 함수 → P4 처리 함수가 부르는 같은 모듈 함수·참조 모델·모델 검증기가 부르는 함수·테스트 보조 함수 → P5 fixture. 상한에 걸려 빠진 후보는 `omitted` 에 우선순위·이유와 함께 남는다.
- **상한(`Limits`)**: 조각당 80줄·4 KB(일반 실패의 P5 fixture 는 1 KB), 실패당 6조각·300줄, 전체 12조각·600줄·코드 24 KB, 한 줄 300자, 소스 파일 256 KB, 출력 2 MB. 긴 함수는 초점 줄 앞뒤 10줄만 남기고 나머지는 `omitted_line_ranges` 로 표시한다.
- **파일 접근 제한**: 허용 목록(`main.py`, `db.py`, `auth.py`, `tests/*.py`)만 읽는다. `.env`·`pgpass`·`secret`·`credential`·`.pem`·`.key`·`alembic.ini`·`.json`·숨김 파일은 거부한다. 루트부터 대상까지 모든 경로 단계가 링크·정션이 아니고 대상이 일반 파일이며 소스 폴더 안일 때만 읽는다. 정답·결함 정의·데이터·설정 파일은 읽지 않는다.
- **마스킹**: 조각 내용은 `ai/redact.py` 로 마스킹하고(마스킹 실패 줄은 `[REDACTION_FAILED]`), PEM 개인 키 블록·구분 표시(`<<<`, `UNTRUSTED_TEST_DATA`)를 무력화하며, 지시문 형태의 줄은 개수만 센다.
- **로컬 전용 정보**: 파일 SHA·줄 수·크기·마스킹 통계, `source`, `test_index`, `limits`, `totals`, 실패별 `notes`·`routes`·`omitted` 상세는 로컬 검증용이며 전송하지 않는다(§13.2).
- **실패별 코드 참조**: 조각마다 `ref`(예: `F001.code1`), 상대 경로, `side`(application/test), `scope_range`, `segments`(실제 제공 줄), `omitted_line_ranges`, 선정 이유가 붙는다. M1 시점 실측: 03 프로브 7조각·46줄·2,896 B, 05 프로브 9조각·43줄·2,390 B, 두 사례 모두 실패 위치 3/3 포함.
- **한계**: 같은 파일 안의 정적 호출만 따라간다(동적 호출·다른 모듈·`include_router` 인증 의존성 문맥 없음). 조각이 관련 있다는 보장은 없고, 결함 줄이 상한 밖으로 밀려날 수 있다(M3 에서 실제로 발생, §13.4).

### 13.2 M2 — 코드 기반 AI 분석 (`ai/triage_code.py`, 프롬프트 `triage-code-v1`)
- **C/D 입력 구조**: C 는 실패별 이벤트(메시지·trace)·nodeid·산출물 개수만 보낸다. D 는 여기에 실패별 `code`(조각 배열)와 `code_context_omitted`(빠진 후보 개수)를 더한다.
- **전송 허용 목록**: 전송 데이터는 필드를 하나씩 골라 새로 만들고, `PAYLOAD_SHAPE` 로 키·값 형태를 다시 검사한다. 입력에 새 필드가 생겨도 자동으로 전송되지 않는다. 입력의 `local_only` 표시는 참고만 하고 경계로 믿지 않는다.
- **코드 근거 검증**: 그 실패의 code ref 이고, 줄 범위가 실제로 보낸 `segments` 안에 있으며(생략·조각 밖 줄 불가), 인용이 그 줄 범위 내용의 부분 문자열일 때만 `verified`.
- **수정 대상 검증**: 대상 ref·줄 범위가 같은 규칙을 만족하면 `target_verified`. 경로·파일 SHA 는 로컬 메타데이터에서 붙이고 모델이 준 값은 버린다. side 불일치, application 쪽 기대값 변경, 명령 형태 문장, 검증 약화 의심은 검사 사유로 남긴다. `target_verified` 는 대상의 존재와 범위만 확인한 것이지 수정이 옳다는 뜻이 아니다.
- **재테스트 검증**: nodeid 가 로컬 `test_index` 와 정확히 같으면 `verified`. 매개변수 nodeid 는 이번 실패 nodeid 와 정확히 같을 때만 verified. scope(`failed_only`/`related_file`/`db_free_regression`)와 nodeid 형태의 일관성을 검사한다. 어떤 제안도 실행하지 않는다.
- **needs_review**: 근거·수정 대상·재테스트 검증 실패, 코드 근거 없는 `application_bug`, 코드 근거 없는 high confidence 가 있으면 `true`. 구조 오류(필드 누락·열거값·길이 초과)는 응답 전체를 거부한다(종료 코드 15). `needs_review=false` 여도 분석은 추정이며, 수정 적용·명령 실행에는 사람의 승인이 필요하다.
- **기존 C 호환**: C 경로(`ai.triage`, `triage-v1`)와 프롬프트는 바꾸지 않았다. 요청 SHA 는 C 와 같은 정의에 `request_kind: "triage-code"` 를 더해 계산하므로 C 승인과 섞이지 않는다. M2 전후 기존 C 요청 SHA 4건·프롬프트 SHA 2개가 같았다.

### 13.3 M3 — 합성 결함 실험 (`ai/inject.py`, `ai/defects/D1~D3.json`)
| 사례 | 결함 | 정답 분류 / 수정 쪽 | 예상 실패 |
|---|---|---|---|
| D1 | `clean_tag_list` 의 대소문자 무시 중복 제거가 대소문자 구분 비교로 바뀜 | `application_bug` / application | 1 (`test_a9_tags_case_insensitive_dedup_keeps_first`) |
| D2 | `apply_completion` 이 완료 해제 때 `completed_at` 을 비우지 않고 이전 값을 유지 | `application_bug` / application | 2 (`test_a15_uncomplete_clears_completed_at`, `test_bulk_uncomplete_clears_completed_at`) |
| D3 | 월말 반복 체인 테스트가 다음 일정 대신 원래 항목을 다시 고름(앱은 정상) | `test_implementation` / test | 1 (`test_monthly_chain_keeps_clamped_day`) |

- **격리 절차**: 허용 목록 파일만 `test-results/phase6/m3/<id>/` 로 복사 → 정상(Baseline) → 결함 1곳 주입(줄 수 같음, 새 주석·표식 금지) → 결함 상태 테스트 → C·D 문서 생성 → 복사본 복원 → 복원 테스트. 예상과 다르면 그 자리에서 멈춘다.
- **결과(3개 사례 합계)**: 정상 9 passed → 결함 4 failed·5 passed → 복원 9 passed. 복원 뒤 모든 파일이 원본과 같고, 원본 앱(`fastapi-app/`)은 바뀌지 않았다.
- **정답 분리**: C·D 문서의 공통 실패 정보가 같고, 정답 문자열·원래 코드·실험 경로 누출 0건(C·D 모두).
- **테스트 실행 조건**: pytest 는 고정 인자(`-p no:playwright -p no:cacheprovider`)·허용 nodeid 만 쓰고, 환경 변수는 허용 목록만 넘기며(DB 접속 정보·API 키 제외), 테스트 프로세스 안에서 외부 소켓 연결을 막는다.
- **하네스 수정 3건(승인 후)**: 플러그인 함수 이름이 pytest hook 으로 인식된 문제, Windows asyncio socketpair 차단 문제, 실행 폴더 이름(`mutated`)이 문서에 새던 문제. 중단된 시도는 `m3-aborted/` 에 보존했다.
- **발견한 한계**: M1 추출기로는 결함 위치가 사례 1/3·실패 1/4 에만 들어갔다(D1·D2 결함 함수가 모델 검증기·간접 호출 뒤에 있음).

### 13.4 M3.5 — 문맥 추출 개선 (`ai/context.py`)
- **간접 탐색**: 처리 함수가 참조하는 모델의 기반 클래스·필드 검증기가 부르는 함수·필드 주석의 함수(한 단계 별칭 포함)·중첩 모델을 따라간다. 깊이 2(`max_model_depth`), 처리 함수당 후보 8개(`max_indirect_per_route`)로 제한한다.
- **우선순위 개선**: P4 안에서 의미 있는 같은 파일 함수(더 많은 처리 함수에서 닿고 더 얕을수록 먼저) → 테스트 보조 → 모델 → 문장 하나짜리 감싸기 함수 순. 특정 결함 이름을 코드에 넣지 않았다.
- **결과(M3 사례 재추출, 앱 pytest 없이)**: 결함 위치 포함 사례 1/3 → 3/3, 실패 1/4 → 4/4. 코드 조각 21 → 22, 코드 줄 124 → 200, 코드 바이트 6,923 → 11,113, D 문서 바이트 84,977 → 95,970. 기존 프로브 실패 위치 6/6 유지. M3.5 D 문서: D1 6조각·44줄·2,471 B, D2 10조각·97줄·5,360 B, D3 6조각·59줄·3,282 B.
- **상한 유지**: §13.1 의 상한은 바꾸지 않았다.
- **한계**: 같은 결함을 관찰한 뒤 개선했으므로 독립적인 일반화 검증이 아니다. 05 프로브 F002 에 관련성 낮은 모델 문맥이 들어가 P5 fixture 하나가 밀려났다.

### 13.5 M4 — 실제 C/D 비교 실험 (`ai/eval_cd.py`, `ai/experiments/m4-plan.json`)
**설계와 통제 조건**
- 같은 M3.5 D 문서에서 두 요청을 만든다. M4-C 는 실패별 `code` 를 빈 배열로 하고 `code_context_omitted` 를 빼며 안내 문장 1개를 "이 비교 조건에서는 소스 코드 조각을 보내지 않았다"로 바꾼다. M4-D 는 코드 문맥을 그대로 보낸다. C/D 차이는 이 세 가지(코드 배열·생략 정보·안내 문장)이며, 나머지 공통 실패 정보와 요청 틀(모델·system·메시지 앞뒤)이 같은지 prepare 때 검사한다.
- 두 조건 모두 `triage-code-v1` 프롬프트(`e79f3fd7…`), `claude-sonnet-5-5`, `anthropic-version 2026-10-21`, 최대 출력 8,192 토큰, timeout 300초, 단일 호출, 재시도 없음, 이전 응답 전달 없음.
- **Phase 3 의 C 와 다르다**: Phase 3 의 C 는 `ai.triage`·`triage-v1` 프롬프트·collect 문서였다. M4-C 는 D 와 같은 프롬프트에서 코드만 비운 조건이다.
- 호출 순서(고정): D1-C → D1-D → D2-D → D2-C → D3-C → D3-D.
- 정답·결함 정의·원래/변경 코드 비교 정보는 요청에 넣지 않았다(prepare 의 정답 누출 검사, 원문·복호 텍스트 양쪽).

**사전 확정 rubric** (`m4-rubric-v1`, 응답을 보기 전에 고정, SHA `604a05430937f41c6fe43720b3fac43321a4af2ce9077261655b9e6c1171b7bd`)
- 실패마다 5개 항목, 각 0/1: 분류(자동 — 정답 허용 분류와 비교), 결함 함수·테스트 식별, 구체적 원인, 수정 방향, 수정 쪽(application/test) — 뒤 4개는 사람 판단 항목이며 문자열 일치로 판정하지 않는다.
- 조건별 실패 4개 = 20점, 결함 평균 기준 15점(D2 는 한 결함에서 실패 2개). 무효 응답은 0점, 미전송은 미산출.
- D 전용 지표(코드 근거 검증, 결함 줄 식별, 수정 대상 검증, 정답 수정 위치 일치, 재테스트 검증)는 공통 점수와 섞지 않는다.
- rubric 은 D1~D3 결함 정의를 본 뒤, 응답을 받기 전에 작성했다.

**실제 호출** — Anthropic API 6회(요청 6개 각 1회), 2026-12-11 사용자가 PowerShell 에서 직접 실행, 재시도·중복 0, 오류 0, 6개 모두 `completed`(`end_turn`), 캐시 생성·읽기 0.

| 요청 | 요청 바이트 | 입력 토큰 | 출력 토큰 | API 왕복 ms | 전체 ms | 근거 검증 | needs_review |
|---|---|---|---|---|---|---|---|
| D1-C | 10,810 | 4,615 | 1,019 | 7,926 | 8,047 | 2/2 | 아니오 |
| D1-D | 15,419 | 6,459 | 1,199 | 8,670 | 8,799 | 3/3 | 아니오 |
| D2-D | 23,319 | 9,569 | 3,950 | 29,122 | 29,270 | 7/8 | **예** |
| D2-C | 12,147 | 5,154 | 1,534 | 10,695 | 10,956 | 4/4 | 아니오 |
| D3-C | 11,321 | 4,852 | 1,975 | 14,685 | 14,837 | 2/2 | 아니오 |
| D3-D | 16,934 | 7,105 | 2,815 | 21,973 | 22,116 | 4/4 | 아니오 |

**분석 결과와 평가** (AI 보조 평가 — 확정 rubric 으로 Claude 가 작성한 채점안이며 독립적인 사람 평가가 아니다. 사용자가 이 점수를 유지하기로 했다)
| 조건 | 분류 일치 | 실패 기준 (20점) | 결함 평균 기준 (15점) |
|---|---|---|---|
| C | 0/4 | 1 / 20 | 1.0 / 15 |
| D | 4/4 | 20 / 20 | 15.0 / 15 |

- **C 의 판단 보류**: C 응답 4개는 모두 `insufficient_evidence`·`low` 로 판단을 보류했고, 잘못된 단정은 없었다. 결함 함수를 지목하거나 수정 방향을 제시하지 않아 해당 항목이 0 이다(보류에 대한 부분 점수는 rubric 에 없다). 빈 구조화 수정 제안 자체는 감점하지 않았다.
- **D3-C**: 정답 메커니즘(이미 완료된 원래 항목을 다시 고름)을 두 가설 중 하나로 구체적으로 설명해 원인 항목만 1점이다. 위치·수정 쪽은 두 후보를 같은 무게로 두어 0점. 원인 항목을 0 으로 보면 C 는 0/20 이 된다.
- **D**: 4개 실패 모두 정답 분류, 결함 함수·테스트(`clean_tag_list`, `apply_completion`, 테스트 707행), 정답과 같은 메커니즘·수정 방향·수정 쪽을 제시했다.
- **D 전용 지표**: 코드 근거 검증 10/11, 실제 결함 줄 식별 4/4, 수정 대상 ref·범위 검증 4/4, 정답 수정 위치 일치 4/4, 재테스트 nodeid 검증 4/4. 수정안의 실제 적용·재테스트 성공은 측정하지 않았다(Phase 7).
- **D2-D 줄 번호 오류**: F002 의 코드 근거 1개가 인용 문장은 보낸 조각에 있으나 실제 530행을 524행으로 적었다. 검증기가 `quote_mismatch` 로 잡아 `needs_review=true`(`evidence_partially_verified:F002`, `code_evidence_quote_mismatch:F002`)가 되었다. 결함 위치 판단과 무관하므로 공통 점수에서는 감점하지 않고 D 전용 근거 검증 지표에만 반영했다.
- **재테스트 범위 불일치와 자동 검증의 한계**: D2-D F001 은 scope 가 `failed_only` 인데 rationale 은 "같은 파일의 다른 테스트도 확인"이라 적었다. 자동 검사(`scope_consistent`)는 scope 와 nodeid 형태만 보므로 `true` 였다. 공통 rubric 에 재테스트 항목이 없어 점수에는 반영하지 않고 채점안에 기록했다.

### 13.6 효율성 비교 (C → D, 3개 요청 합계, Provider 실측)
| 항목 | C | D | 증감 |
|---|---|---|---|
| 요청 바이트 | 34,278 | 55,672 | +62.4% |
| 입력 토큰 | 14,621 | 23,133 | +58.2% |
| 출력 토큰 | 4,528 | 7,964 | +75.9% |
| 입력·출력 합산 | 19,149 | 31,097 | +62.4% |
| API 왕복 시간 합계 | 33,306 ms | 59,765 ms | +79.4% |
| 추정 비용 | $0.074522 | $0.125906 | +69.0% |

- 추정 비용은 Phase 3 와 같은 비교용 가정 단가(입력 100만 토큰당 $2, 출력 100만 토큰당 $10)로 계산했다. **공식 청구 금액이 아니다.** 6회 합계 추정 비용은 $0.200428 이다. 캐시 사용량이 0 이라 캐시 단가는 적용하지 않았다.
- 바이트 증가와 토큰 증가는 같지 않다(바이트당 입력 토큰: C 2.34, D 2.41). Provider 가 `total_tokens` 를 주지 않아 결과 파일에는 `null` 이며, 합산값은 보고용으로 입력·출력을 더한 것이다.

### 13.7 재현과 안전성
```powershell
python -m ai.eval_cd rubric  --plan ai/experiments/m4-plan.json                 # rubric·채점 템플릿 고정 (새 파일만)
python -m ai.eval_cd prepare --plan ai/experiments/m4-plan.json --all           # 6개 요청 검토 파일 (외부 호출 없음)
# 실제 전송 (요청마다 별도 승인, 검토한 SHA 그대로, 순서대로)
python -m ai.eval_cd send    --plan ai/experiments/m4-plan.json --label D1-C --approve-sha256 <request_sha256>
python -m ai.eval_cd compare --plan ai/experiments/m4-plan.json --rubric-sha256 <rubric SHA> `
    --grades <채점안> --price-input-per-1m 2 --price-output-per-1m 10 --price-source "<가정 단가 출처>"   # 외부 호출 없음
```
- **전송 승인·중복 방지**: send 는 rubric 고정 여부를 확인하고, 요청을 다시 만들어 승인 SHA 와 비교한 뒤(`hmac.compare_digest`), 순서·같은 라벨 시도·같은 SHA 시도를 막는다. API 키 존재를 확인한 다음 `attempts/<label>.json` 을 **먼저** 쓰고 1회만 전송한다. 자동 재시도는 없다. Provider 오류·응답 거부도 결과 파일로 남고 그 라벨은 다시 보낼 수 없다.
- **API 키**: 환경 변수 `ANTHROPIC_API_KEY` 에서만 읽고, 출력·저장·로그 기록을 하지 않는다. 이번 실험은 사용자가 PowerShell 세션 환경 변수로 설정해 직접 실행했다. 결과·시도 파일 12개에서 키 형태 문자열은 0건이었다.
- **파일 경로** (`test-results/phase6/m4/`, Git 제외): `requests/<label>/`(요청 본문·검토 파일), `attempts/<label>.json`, `results/<label>.json`(실제 응답 검증 결과), `eval/rubric.json`·`grades-template.json`·`grades-ai-assisted-v1.json`(SHA `2ad5ad4d…`), `compare/comparison.json`(SHA `c27808e1…`)·`comparison.md`(SHA `7a35b179…`).
- **pytest 는 반드시 `-p no:playwright -p no:cacheprovider` 로 실행한다.** pytest-playwright 0.10.0 의 세션 픽스처 `delete_output_dir` 가 현재 폴더의 `--output`(기본 `test-results`)을 `shutil.rmtree` 로 지운다.
  - **사고 기록(M2)**: M2 중 저장소 루트에서 `-p no:playwright` 없이 pytest 를 3회 실행해 루트 `test-results/` 가 지워졌고, M1 측정 결과 4개가 사라졌다(시각 대조로 판단, 재현은 하지 않음). 같은 코드·같은 C 입력으로 03/05 D 문서를 `test-results/phase6/recovered/` 에 재생성했고(원본 복구가 아니라 재생성, `REGENERATED.json` 에 기록), 조각·줄·바이트·실패별 범위가 원래 기록과 같고 Mock 요청 SHA 가 원본 문서로 만든 값과 같음을 확인했다. 보완 전 결과 2개는 파일 없이 기록만 남아 있다.
- **기존 아티팩트 보존**: Phase 1~5 결과·M3(180개)·M3.5(27개)·두 매니페스트, M4 준비 결과 14개, 실제 호출 결과 12개, 평가 결과 3개, 총 328개 파일의 SHA 가 각 단계 전후로 일치했다. Git 이 추적하는 결과 파일은 0개다.
- **최종 오프라인 회귀**: `python -m pytest ai/tests -p no:playwright -p no:cacheprovider` → **537 passed, 4 skipped**(M4 커밋 전, 네트워크 차단 유지). `ai/tests/test_eval_cd.py` 24개는 합성 소스·합성 결함·가짜 transport 만 쓴다.

### 13.8 연구 한계
- 합성 결함 3개, 실패 4개, 조건별 단일 반복이다. 차이는 관찰이며 통계적 결론이 아니다.
- M3.5 추출기는 같은 결함을 관찰한 뒤 개선했다. 처음 보는 결함에 대한 일반화 검증이 아니다.
- 같은 프롬프트(`triage-code-v1`)가 코드 근거를 요구하므로, C 가 판단을 보류하는 쪽으로 기울었을 수 있다.
- C/D 요청은 코드 배열 외에 코드 생략 정보와 안내 문장 1개도 다르다.
- D2 의 C/D 호출 사이에 약 3시간 36분 간격이 있다(D2-D 05:11Z, D2-C 08:47Z).
- D2 의 두 실패는 같은 결함에서 나왔으므로 실패 기준 점수에서 비중이 크다(결함 평균 기준 점수를 함께 보고한다).
- 평가는 AI 보조 채점안이며 독립적인 사람 평가가 아니다.
- D 의 수정안은 실제로 적용·재테스트하지 않았다(Phase 7).
- 근거 검증 통과는 인용이 실제 데이터에 있다는 뜻일 뿐, 원인 분석이 정확하다는 보장이 아니다.

## 14. Phase 7 — Approval-Based Repair and Retest Loop
Phase 6 M4 의 D 조건 실제 AI 응답(`fix_proposals`)을 근거로 Claude Code 가 후보 패치를 쓰고, 사용자가 diff·승인 SHA 를 확인한 뒤에만 격리 복사본에 적용해 재테스트하는 사용자 승인형 수정 루프를 만들고 D1~D3 에 실제로 적용했다(2026-12-11). 커밋: M2 `eb1224a`, M2.1 `1733b40`, M2.2 `0c63f13`(push 안 함). 결과 파일은 모두 `test-results/phase7/` (Git 제외)에 있다.

### 14.1 M1 — 설계 (사용자 승인 기반 수정 루프)
- **흐름**: prepare(격리 복사 → 결함 재현 → 결함 상태 테스트 → 패치 검증 → diff·승인 자료, 적용 없음) → 사용자 검토·승인 → apply(재검증 → 시도 기록 → 적용 → 재테스트 → 판정 → 결함 상태로 복원·무결성 확인 → 정리) → summary(집계·사후 대조).
- **패치 작성 주체**: 사람 역할의 Claude Code 가 M4 D 응답의 수정 제안을 패치 명세(`ai/experiments/p7-patches/D1~D3.json`)로 옮긴다. 결함 정의의 `original` 을 쓰는 역방향 mutation 은 금지했고, 원본과 바이트가 같아지는 것은 허용하되 사후 관찰로만 기록한다. Claude Code 가 정답을 알고 있다는 비독립성은 한계로 유지한다(§14.7).
- **사례별 결정**: D1 은 `casefold` 사용, D2 는 두 제안(F001·F002)을 한 패치로 합치고 `or not new.completed` 만 지우며 괄호는 유지, D3 는 승인된 테스트 줄 범위만 수정.
- **안전 정책**: 사례당 적용 1회, 원본 프로젝트 직접 수정 금지, 승인된 파일·줄 범위 밖 수정 금지, 승인 SHA 불일치 시 중단, `needs_review` 미확인 상태에서 적용 금지, 테스트 삭제·skip/xfail 추가·assert 제거·기대값 약화 금지, 임의 명령·외부 네트워크·DB·Docker·Jenkins 없음, 자동 commit·push 없음.

### 14.2 M2·M2.1·M2.2 — 구현 (`ai/repair.py`, `ai/tests/test_repair.py`)
- **M2 (`eb1224a`)**: CLI `prepare`/`apply`/`summary`, 종료 코드 30~39.
  - **패치 검증**(`build_patch`, 결함 정의를 받지 않는다): 참조한 제안이 있고 `target_verified`·`side_matches_file` 이 참이며, 수정 파일이 제안 대상과 같고, 수정 줄이 모든 참조 제안의 범위 안이고, 제안의 `file_sha256` 이 복사본 파일 SHA 와 같아야 한다. 수정 가능 파일은 `main.py`(application)·`tests/test_api.py`(test)뿐이고 side 와 파일이 맞아야 한다. `old` 줄 일치, no-op 금지, 최대 10줄, `ast.parse` 통과. 테스트 파일이면 AST 약화 검사(테스트 함수 집합·데코레이터·assert 다중집합·skip/xfail 수).
  - **승인 SHA**: 계획 사례 정보·패치 명세 SHA·M4 응답 SHA·참조 제안·수정 내용·대상 파일 전후 SHA·결함 상태 복사본 전체 SHA·확정 테스트 범위·필요한 확인 목록을 정규화 JSON 으로 묶은 SHA-256 하나. apply 는 이 자료를 다시 만들어 prepare 값·사용자 입력과 비교한다(`hmac.compare_digest`).
  - **apply**: 시도 기록 `attempt.json` 을 배타 생성(`xb`)한 뒤 적용한다(사례당 1회, 동시 실행도 1회만). 대상·대조·검증된 AI 재테스트 nodeid 와 `tests/test_api.py` 전체 회귀를 실행하고, 성공·실패와 관계없이 결함 상태 바이트로 되돌린 뒤 복사본·원본 무결성을 확인한다. 확인에 성공한 경우에만 `src/` 를 지우고, 실패하면 `restore_failed`(36)로 복사본을 보존한다. apply 는 결함 정의를 읽지 않는다.
  - **테스트 실행**: Phase 6 `ai.inject` 의 고정 pytest 인자(`-p no:playwright -p no:cacheprovider -p ai.inject`, 소켓 차단)·허용 환경 변수만 쓴다.
- **M2.1 (`1733b40`) — HTML 의존 파일**: 첫 prepare 전 점검에서 `tests/test_api.py` 의 `test_index_served` 와 칸반 계약 테스트(`js_todo_fields`)가 `templates/index.html` 을 읽는데 `ai.inject.COPY_FILES` 에 없어서 전체 회귀가 복사본에서 실패할 것을 확인했다. `ai.inject` 는 바꾸지 않고 `ai.repair` 의 `DEPENDENCY_FILES` 로 복사한다. 패치 대상이 아니며, 경로 단계별 링크·정션·경로 이탈·비정규 파일·1 MiB 초과·누락을 거부하고, 원본·복사본 SHA 일치와 복사본 전체 파일 집합·SHA 검사(승인 SHA 포함)에 들어간다. 정적 검토에서 다른 누락 의존 파일은 없었다.
- **M2.2 (`0c63f13`) — 추가 기준선 실패**: 결함 상태 전체 회귀에서 기존 예상 실패가 모두 `failed`, 정상 대조가 모두 `passed`, `error` 0, 종료 코드 1, 대상 누락 없음일 때만 기준선을 쓰고, 그 밖의 `failed` 는 `additional_baseline_failures`(nodeid, 예외 이름, JUnit 경로·SHA — 메시지 본문은 저장하지 않음)로 기록한다. 추가 실패를 결함 때문이라고 자동 판정하지 않는다. 추가 실패 목록·전체 결과 SHA(`outcomes_sha256`)·`required_baseline_ack` 는 승인 SHA 에 들어가며, apply 는 `--ack-baseline-failures` 로 정확히 같은 목록을 요구한다(`--ack-review` 와 별개). 수정 후 판정(`judge_full`)은 완화하지 않고 `baseline_failures_passed`(예상·추가 실패 모두 `passed`)를 더했다.
- **오프라인 회귀**: `python -m pytest ai/tests -p no:playwright -p no:cacheprovider` → M2 592 passed·5 skipped, M2.1 601 passed·5 skipped, **M2.2 614 passed·5 skipped**. `ai/tests/test_repair.py` 는 합성 앱·합성 결함·합성 M4 응답·가짜 실행기를 쓰고, 실제 pytest 하위 프로세스는 합성 앱으로만 3건 돌린다. skip 은 이 환경의 심볼릭 링크 권한 부족 때문이며 정션 경로는 실제로 검증했다.
- **"읽기 전용"의 의미**: 운영체제 수준의 쓰기 차단이 아니다. 패치 대상 제외 정책과 SHA 기반 전후 무결성 검사로, 테스트가 파일을 바꾸면 막지는 못하지만 반드시 찾아내 실패 처리하고 복사본을 보존한다.

### 14.3 최초 prepare 중단과 재실행
- **최초 실행** (`ai/experiments/p7-plan.json`, 출력 `test-results/phase7/m3/`): D1 prepare 가 종료 코드 32, `full_regression_unavailable` 로 멈췄다(M2.1 적용 후, M2.2 적용 전). 결함 상태 전체 회귀 208개 중 206 passed·2 failed 로, 예상 실패 `test_a9_tags_case_insensitive_dedup_keeps_first` 외에 `test_a17_put_normalizes_values`(PUT 의 태그 정규화, `['Work', 'work']`)가 함께 실패했다. 당시 판정은 실패 목록이 예상 실패와 정확히 같아야 했다. D2·D3 는 실행하지 않았다.
- **유지한 것**: 결함 정의(`ai/defects/D1.json` 의 `expected_fail`)는 Phase 6 에서 확정·커밋했고 M3·M4 기록이 이를 참조하므로 고치지 않았다. M4 AI 응답과 패치 명세도 그대로 두었다. 대신 판정 쪽을 M2.2 로 보완했다(추가 실패를 기록하고 사용자가 확인, 수정 후에는 모두 통과해야 함).
- **보존**: 중단된 D1 결과 17개(`prepare/report.json` SHA `3b9e2299…`)와 기존 계획 파일을 지우거나 고치지 않았다. 같은 계획으로 다시 실행하면 `output_exists` 로 거부되므로, 출력 경로만 다른 `ai/experiments/p7-plan-r2.json`(출력 `test-results/phase7/m3-r2/`, SHA `afc306ca…`)을 새로 만들었다. 두 계획의 차이는 `out_dir` 하나다.

### 14.4 최종 실험 결과 (`p7-plan-r2.json`, M3 prepare → M4 apply·summary)
| 사례 | 수정 대상 | 전체 회귀 (결함 상태 → 수정 후, 각 208개) | 예상 실패 해결 | 추가 실패 해결 | apply 시간 |
|---|---|---|---|---|---|
| D1 | `main.py` 110–111 (application) | 206 passed / 2 failed → 208 passed | 1/1 | 1/1 | 19,003 ms |
| D2 | `main.py` 310 (application) | 204 passed / 4 failed → 208 passed | 2/2 | 2/2 | 18,139 ms |
| D3 | `tests/test_api.py` 707 (test) | 207 passed / 1 failed → 208 passed | 1/1 | — | 18,959 ms |

- prepare 3/3 `prepared`, apply 3/3 `passed`(종료 코드 0). 사례별 apply 1회, 총 3회.
- 예상 실패 4건, 추가 실패 3건, 전체 회귀 실패 7건 모두 해결. 누적 617/624 passed → 624/624 passed.
- 수정 후 새 회귀 실패·errors·skip·xfail 모두 0, 테스트 집합 동일, `baseline_failures_passed` 3/3.
- apply 시간 평균 18,700 ms, 합계 56,101 ms (prepare 총 시간 18,552 / 19,010 / 19,908 ms).
- 결함 상태 복원·무결성 확인 3/3, `src/` 정리 3/3, 원본 앱 불변 3/3. 추가 AI API 호출 0회.
- 실제 패치: D1 `if tag not in seen:` → `if tag.casefold() not in seen:`, `seen.add(tag)` → `seen.add(tag.casefold())` / D2 `(old.completed == new.completed or not new.completed)` → `(old.completed == new.completed)` / D3 `current = todos_now()[0]` → `current = todos_now()[-1]`.

### 14.5 사용자 승인과 근거 검토
| 사례 | 승인 SHA | AI 근거 확인 (`--ack-review`) | 추가 실패 확인 (`--ack-baseline-failures`) |
|---|---|---|---|
| D1 | `ad721284…` | 없음 | `test_a17_put_normalizes_values` |
| D2 | `a942fbaf…` | `code_evidence_quote_mismatch:F002`, `evidence_partially_verified:F002` | `test_kanban_move_preserves_all_fields`, `test_recomplete_does_not_spawn_again` |
| D3 | `426dcf05…` | 없음 | 없음 |

- **추가 실패의 코드상 근거**: D1 의 `test_a17` 은 POST·PUT 이 함께 쓰는 `clean_tag_list` 를 거친다. D2 의 두 테스트는 PUT 으로 완료를 해제한 뒤 `completed_at is None` 을 확인하며, PUT 은 결함이 있는 `apply_completion` 을 거친다. 모두 결함 영향일 가능성이 높지만 자동 판정이 아니라 사용자가 확인해 받아들인 것이다.
- **D2 근거 오류**: F002 의 코드 근거가 `apply_completion(...)` 호출 문장을 524행으로 인용했지만 실제는 530행이라 근거 일부가 검증되지 않았다(`needs_review=true`). 수정 대상 근거(310–311행)는 F001·F002 모두 검증되었고 패치는 310행 조건만 바꾼다.
- **D2 retest 불일치**: F001 은 scope 가 `failed_only` 인데 rationale 은 같은 파일의 다른 테스트 확인을 말한다. 검증기(`scope_consistent`)는 nodeid 형태만 보아 잡지 못했다. 이번 검증은 전체 회귀를 실행하므로 넓은 확인이 실제로 포함됐다.
- **D3 테스트 수정**: 조회 대상만 바꾸고 assert·기대값·테스트 범위는 그대로다. AST 약화 검사는 통과했지만 의미상 약화는 잡지 못하므로 사용자가 diff 를 직접 검토했다.

### 14.6 사후 대조 (summary 에서만 결함 정의 사용)
| 사례 | 수정 파일 일치 | 수정 side 일치 | 결함 줄과 겹침 | 원본과 바이트 일치 |
|---|---|---|---|---|
| D1 | 예 | 예 | 예 | 아니오 — 110행 주석 앞 공백(원본 정렬 공백 11칸, 패치 2칸) |
| D2 | 예 | 예 | 예 | 아니오 — 남겨 둔 괄호 `(old.completed == new.completed)` (논리 동일) |
| D3 | 예 | 예 | 예 | 예 |

- 수정 파일·side·결함 줄 겹침 3/3, 원본 바이트 일치 1/3. 원본 바이트 일치는 성공 판정 조건이 아니며, 원본과 같아지도록 패치를 맞추지 않았다.

### 14.7 재현 방법
```powershell
python -m ai.repair prepare --plan ai/experiments/p7-plan-r2.json --case D1          # 적용 없음, 승인 SHA·diff 출력
python -m ai.repair apply   --plan ai/experiments/p7-plan-r2.json --case D1 `
    --approve-sha256 <approval_sha256> [--ack-review <사유,...>] [--ack-baseline-failures <nodeid,...>]
python -m ai.repair summary --plan ai/experiments/p7-plan-r2.json                    # 보고서 집계·사후 대조
python -m pytest ai/tests -p no:playwright -p no:cacheprovider                       # 오프라인 테스트
```
- **전제**: Phase 6 M4 실제 AI 응답 `test-results/phase6/m4/results/D1-D.json`·`D2-D.json`·`D3-D.json`(Git 제외, SHA `7dd0e320…`·`d3e05036…`·`6750e786…`)이 있어야 한다. 계획 파일이 SHA 를 고정하므로 응답이 다르면 중단된다.
- **출력 경로**: 기존 결과가 있으면 덮어쓰지 않고 `output_exists` 로 거부한다. 다시 실행하려면 기존 결과를 지우지 말고 출력 경로만 다른 새 계획 파일을 쓴다(§14.3).
- **확인 옵션**: `--ack-review` 는 M4 응답의 `needs_review` 사유, `--ack-baseline-failures` 는 prepare 가 기록한 추가 실패 nodeid 이며, 둘 다 쉼표 구분·정확히 일치해야 한다.
- **pytest 는 반드시 `-p no:playwright -p no:cacheprovider` 로 실행한다**(§13.7 사고 기록).
- **결과 파일** (`test-results/phase7/`, Git 제외): `m3/D1/`(최초 중단 실행 17개), `m3-r2/<사례>/prepare/{report,approval}.json·patch.diff`, `m3-r2/<사례>/attempt.json`, `m3-r2/<사례>/apply/report.json`, `m3-r2/<사례>/runs/`(JUnit·로그), `m3-r2/summary.json`(4,953 B, SHA `9a6013501d28c9fa99011bb2476b26dd57d8670c757e4c29d9e214a797f98934`), `sha-baselines/`(apply 전후 SHA 기준 목록 3개).
- **보존**: Phase 1~6 결과 328개와 최초 중단 실행 17개, 보관하는 prepare 결과 33개, apply 결과 30개, 총 408개 파일의 SHA 가 각 단계 전후로 일치했다. 정상 정리로 지운 `src/` 24개는 의도된 삭제다. Git 이 추적하는 결과 파일은 0개다.

### 14.8 연구 한계
- 합성 결함 3개, 사례당 1회 적용이다. 반복 실행으로 간헐 실패를 배제하지 않았고 통계적 결론이 아니다.
- 패치 작성자인 Claude Code 가 결함 정의와 정답을 알고 있었다(비독립). 3/3 을 AI 수정 제안의 독립적인 성능으로 해석할 수 없다.
- 완전 자율 수정이 아니라 AI 수정 제안을 근거로 Claude Code 가 후보 패치를 쓰고 사용자가 승인하는 수정·검증 루프의 실험이다.
- 전체 회귀는 `tests/test_api.py` 208개로 제한된다. UI(Playwright)·PostgreSQL·인증 경로 테스트는 검증하지 않았다.
- 추가 실패의 원인은 자동 판정하지 않는다(코드상 근거와 사용자 확인).
- D2 응답의 근거 일부(524행/530행)는 검증되지 않은 채 남고, retest scope/rationale 불일치는 검증기가 잡지 못한다.
- AST 검사는 의미상 테스트 약화를 완전히 탐지하지 못한다.
- "읽기 전용" 의존 파일은 운영체제 수준 쓰기 차단이 아니라 정책·SHA 검사다.
- 수정 루프를 Jenkins 파이프라인(§12)까지 통합해 실행하지는 않았다.
