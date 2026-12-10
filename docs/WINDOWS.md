# Windows 호환성 (2026-12-05 CI 실패 수정 기록)

첫 GitHub Actions 실행 `47494080597`에서 `ubuntu-latest` 8개 도구는 모두 통과했고,
`windows-latest`에서 `circuit-guard`만 빼고 7개가 실패했다. 여기에는 그때의 원인과
수정 내용을 남긴다. 같은 문제가 다시 들어오지 않도록 도구 코드는 이 문서의 계약을
지킨다.

## 공통 뿌리

1. **CRLF 체크아웃** — Windows 기본 `core.autocrlf=true`가 텍스트 파일을 CRLF로
   체크아웃한다. 바이트 SHA-256을 계약으로 쓰는 동결 코퍼스(`FROZEN.json`,
   `corpus.sha256`)와 패치(diff) 적용이 전부 어긋났다.
   → 루트 `.gitattributes`의 `* text=auto eol=lf`로 고정하고, 도구가 파일을 쓸 때도
   `newline="\n"`을 명시한다.
2. **파이프 인코딩** — `print()`로 나가는 한글이 cp1252 파이프에서
   `UnicodeEncodeError`로 프로세스를 죽였다(훅은 exit 1, CLI는 traceback).
   → 각 CLI/훅 진입점에서 `sys.stdin/stdout/stderr.reconfigure(encoding="utf-8",
   errors="replace")`를 호출한다. (circuit-guard가 이미 쓰던 방식과 같다.)

## 도구별

| 도구 | 실패 | 원인 | 수정 |
| --- | --- | --- | --- |
| `agent-hooks` (17) | 훅 프로세스가 exit 1, `decision=None`, doctor `probe-block` FAIL, simulate 3/4 실패 | 훅 진입점이 한글 deny JSON을 cp1252 파이프에 `print`하다 `UnicodeEncodeError` | 생성되는 훅 진입점 템플릿과 CLI가 UTF-8로 스트림 재설정 |
| | `test_concurrent_record_read` `PermissionError: ...json.lock` | Windows는 **다른 스레드가 연** 락 파일에 `O_CREAT|O_EXCL`을 걸면 `EEXIST`가 아니라 `EACCES`를 준다 | `file_lock`: 락 파일이 존재하는 `PermissionError`는 경합으로 보고 재시도, 없으면 실제 오류로 올림 |
| | doctor `entrypoint` WARN | 템플릿이 경로를 `repr()`로 심어 Windows에서는 `C:\\...`로 적히는데 원문 비교 | `entrypoint_names_toolkit()`으로 `repr` 표기 후보를 함께 대조 |
| | `/tmp/p`, `C:/` 소문자, `state_file` `/` 구분자 등 7건 | POSIX 표기를 전제한 테스트 단언 | `os.path.join`/`os.path.abspath`/`casefold=False`/`os.path.basename`로 플랫폼 중립화 |
| `exec-critic` (46) | `AssertionError: pass_fds not supported on Windows` | `subprocess`는 Windows에서 `pass_fds`를 지원하지 않는데 nonce 전달이 fd 상속을 씀 | `os.pipe()`의 읽기 핸들을 `os.set_inheritable(True)`로 켜고 `close_fds=False`로 상속. POSIX는 기존 `pass_fds` 유지 |
| | 동결 코퍼스 불일치, `audit` exit 8 | CRLF | `.gitattributes` + selftest 픽스처 `newline="\n"` |
| | 패치 모드 2건(`V_FROZEN_MODIFIED`, patch does not apply), `selftest` 마커 경로 오류 | `git archive`·`git apply`가 `core.autocrlf=true`를 따라 작업 트리에 CRLF를 씀(작업 트리는 git 저장소가 아니라 `.gitattributes`도 못 읽음). 픽스처는 `/tmp/...` 마커를 씀 | `git -c core.autocrlf=false -c core.eol=lf archive/apply`로 바이트 고정, Windows에서는 픽스처의 `/tmp/`를 `tempfile.gettempdir()`로 치환 |
| | selftest 케이스 3건(`19_platform_skip`·`27_non_required_skip`·`39_case_collision`) | 앞의 둘은 픽스처가 `os.name != 'nt'`로 skip을 만들어 Windows에서는 테스트가 실제로 돌았다. 마지막은 대소문자만 다른 경로를 만드는 케이스라 NTFS에서 재현할 수 없다 | 픽스처의 플랫폼 조건을 모든 OS에서 거짓인 조건으로 고정, 대소문자 구분 파일시스템이 필요한 케이스는 `requires_case_sensitive_fs`로 표시하고 해당 호스트에서는 사유를 남기고 skip(코퍼스 재생성 + FROZEN 갱신) |
| `output-guard` (2) | `FROZEN 불일치` 34케이스 | CRLF | `.gitattributes` |
| `py-codegraph` (4) | `ModuleNotFoundError: No module named 'resource'` | `scripts/bench.py`가 POSIX 전용 모듈을 최상위에서 import | `resource`를 try/except로 감싸고 Windows는 `psapi.GetProcessMemoryInfo`로 RSS, 실패하면 `None` |
| | `a\b.py` 스캔 테스트 | NTFS는 파일 이름에 역슬래시를 허용하지 않아 같은 테스트를 만들 수 없음 | 이름 조합 단계(`_join_rel`) 검증은 전 플랫폼에서, 파일시스템 테스트는 POSIX에서만(사유 명시 skip) |
| | `--deep` mtime 테스트 | 테스트가 텍스트 모드로 써서 CRLF → 크기 1바이트 증가 | `wb`로 씀 |
| `cron-guard` (3) | `tz().utcoffset(None) == 0` 실패(+9h) | Windows에는 IANA DB가 없어 `ZoneInfo("UTC")`가 실패하고 조용히 KST로 폴백 | UTC 계열·DST 없는 시간대 고정 오프셋 표, 그 밖에는 경고 후 KST |
| | `data/cron-guard.db` 경로, 5001 vs 5002바이트 | POSIX 표기·CRLF | `os.path.join`, 자식이 `sys.stdout.buffer`로 정확한 바이트를 쓰게 수정 |
| `merge-gate` (5) | `--help` exit 1, `eval` exit 10 | 한글 도움말 출력 크래시 + CRLF로 평가 케이스 의미가 바뀜(동결 검증도 실패) | CLI UTF-8, `.gitattributes` |
| | in-place `getcwd` 비교 | 임시 경로가 8.3 단축명(`RUNNER~1`)으로 돌아옴 | 양쪽을 `os.path.realpath`로 비교 |
| `run-journal` (3 + 1) | `Can't get local object ...<locals>.worker` + `EOFError` | Windows는 spawn만 있어 pickle 가능한 모듈 수준 타깃이 필요 | 테스트 워커를 모듈 수준 함수로 이동 |
| | `test_t97_loop_sleeps_once_between_two_runs`의 `elapsed >= 0.015` | 시계 해상도·부동소수 오차로 0.0149999… | 하한 0.01·상한 0.035로 의도(런 사이 1회만 잠)를 그대로 표현 |

## CI에서 추가로 드러난 것 (ubuntu)

- `circuit-guard`의 `test_t64_budget_across_four_processes`가 `database is locked`로
  간헐 실패했다. 네 프로세스가 동시에 열면서 `PRAGMA journal_mode=WAL`(배타 잠금 필요)이
  `SQLITE_BUSY`로 죽은 것. `busy_timeout`을 먼저 걸고, 이미 WAL이면 통과, 아니면
  timeout 안에서 재시도하도록 `SqliteStore._enable_wal`로 분리했다.

## 2026-12-11 전수 점검에서 고친 것

이번에는 CI 실패가 아니라 코드를 읽으며 찾은 Windows 관련 결함이다. Linux 3.12에서
모든 테스트·selftest·doctor가 초록인 상태에서도 아래 두 가지는 Windows에서만
드러난다.

| 도구 | 결함 | 수정 |
| --- | --- | --- |
| `py-codegraph` | `connect(path, check=True)`에서 `check_schema`가 거절하면 연결을 닫지 않고 예외를 올렸다(`db.py`). Python은 결국 GC로 닫지만, Windows에서는 그 사이 `.db`·`-wal` 핸들이 남아 다음 열기가 `PermissionError`(sharing violation)가 될 수 있다. | `check_schema` 실패 시 `con.close()` 후 재전달. 회귀 테스트 `test_rejected_schema_closes_the_connection`(연결이 실제로 닫혔는지 `ProgrammingError`로 확인). |
| `run-journal` | `bin/run-journal.cmd`가 POSIX 런처와 달리 `PYTHONPATH`를 잡지 않아, 설치하지 않은 체크아웃에서 `bin\run-journal.cmd`를 부르면 `No module named run_journal`로 죽었다. | `.cmd`가 `%~dp0..`를 `PYTHONPATH`에 넣는다(다른 도구 런처와 같은 모양). |
| `py-codegraph` | `bin/py-codegraph.cmd`가 `py -3` 실행이 **0이 아닌 종료 코드**를 내면 같은 명령을 `python`으로 한 번 더 실행했다. 사용법 오류·인덱스 없음 같은 정상적인 실패에서 `init`이 두 번 돌거나 부작용이 두 번 날 수 있다. | 인터프리터 선택을 `where py`로 먼저 정하고 명령은 한 번만 실행, `exit /b %ERRORLEVEL%`. |
| `budgetctl`, `stream-guard` | `bin/` 런처가 아예 없어 루트 README의 "각 폴더에 `bin/`(POSIX·Windows 래퍼)" 계약과 어긋났다. | `bin/<도구>`(sh) + `bin/<도구>.cmd` 추가, POSIX에서 실행 확인. |

줄바꿈은 그대로 `.gitattributes` 계약(`* text=auto eol=lf`, `*.bat`/`*.cmd` CRLF)을 따른다.
새로 만든 `.cmd`도 커밋 시 Git이 CRLF로 내보낸다.

런처 네 개(`py-codegraph`·`run-journal`·`budgetctl`·`stream-guard`)는 같은 모양이다:
`PYTHONPATH`를 먼저 잡고, 인터프리터를 골라 변수에 넣은 다음, `%PY% -m <모듈> %*`를
**괄호 블록 밖에서** 한 번만 부른다. `if (...)` 안에 `%*`를 넣으면 인자에 `)`나 `&`가
들어오는 순간 cmd 파서가 문장을 잘못 끊는다(예: `--paths "src/(old)/a.py"`).

## 손대지 않은 것

- 기능을 끄거나 테스트를 지워서 통과시키지 않았다. skip은 OS가 표현할 수 없는 경우
  (NTFS 파일명) 하나뿐이며 사유를 테스트에 적었다.
- `circuit-guard`는 이미 Windows에서 통과했고 변경하지 않았다.
