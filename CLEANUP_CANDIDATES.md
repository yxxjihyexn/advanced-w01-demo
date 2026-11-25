# 정리 후보 목록 (삭제하지 않음, 승인한 것만 지운다)

CLAUDE.md 4번 규칙: 파일은 삭제하지 않고 목록만 둔다. 사용자가 승인한 것만 삭제한다.

## 요구 패키지(requirements.txt) 후보
`streamlit==1.67.0`은 추가했다. 아래는 이 서비스 코드(`src/`, `app.py`, `ui_common.py`, `pages/`)가 직접 쓰지 않는 줄이다(연습용 `main.py`나 다른 패키지의 부속). 지우지 않았다.
- `torch`, `torchvision`, `torchaudio`, `sympy`, `networkx`, `mpmath`, `filelock`, `fsspec`, `numpy`(다른 패키지가 쓸 수 있음), `pillow`(streamlit이 씀) **[처리됨: torch·torchvision·torchaudio·sympy·networkx·mpmath 줄은 requirements.txt에서 삭제, 2026-11-25. filelock·fsspec 등은 남김]**
- `fastapi`, `starlette`, `uvicorn`, `httptools`, `watchfiles`, `websockets` (연습용 `main.py` 전용) **[처리됨: 6줄 모두 requirements.txt에서 삭제, 2026-11-25. 새 환경 설치·실행 확인 통과(streamlit이 starlette·uvicorn·websockets를 자체로 설치함)]**
- `xlrd`(옛 `.xls` 읽기용, `archive/cards_v1_filled.xls`를 읽은 `apply_user_text.py`만 사용)
- `opentelemetry-api`, `Jinja2`, `PyYAML` 등은 다른 패키지의 부속일 수 있어 확인 후 판단
- 헤드리스가 기본이라 `anthropic`(API 방식·옛 baseline용)과 `python-dotenv`는 `LLM_BACKEND=api`로 되돌릴 때만 필요

## 파일·폴더 후보 (크기)
| 후보 | 크기 | 이유 | 지워도 되는가 |
|---|---|---|---|
| `main.py` | 4KB | 연습용 FastAPI 예제(과제와 무관, sonnet 모델 이름 사용) | 지워도 됨 **→ 처리됨(삭제, 2026-11-25)** |
| `.vscode/` | 1KB | 편집기 설정 | 지워도 됨 **→ 처리됨(삭제, 2026-11-25)** |
| `__pycache__/`, `src/__pycache__/`, `pages/__pycache__/` | 약 60KB | 자동 생성 캐시 | 지워도 됨(다시 생김) **→ 처리됨(삭제, 2026-11-25)** |
| `output/queue.json`, `output/call_log.csv` | 124KB, 12KB | 옛 규칙(2026-11-24)으로 전체 큐를 돌린 결과 | 지워도 됨(다시 돌리면 생성) **→ 처리됨(삭제, 2026-11-25)** |
| `output/ui_queue.json` | 124KB | Streamlit 화면이 쓰는 큐. 지우면 화면의 큐가 비어 시작 | 화면 시연 전에는 두기 |
| `output/baseline_log/` | 153KB | 옛 API 방식 baseline 출력 로그 | 기록용, 승인 시 보관 후 삭제 |
| `output/eval/<실행번호>/` 56개 | 5.1MB | 모든 평가 실행 결과. `experiments.csv`가 이 번호들을 가리킴 | **두기**(근거 자료). 무효 실행 `1128-9f1f`만 후보 |
| `archive/` | 845KB | 변경 전 보관본(코드·주문·카드·옛 실험 기록) | 규칙상 보관. 제출 전 압축해서 따로 옮기는 정도 |
| `baseline_v1/` | 348KB | 평가 전 기준 프롬프트·코드 사본 | 기록용, 승인 시 |
| `eval/cards_v2_draft.xlsx`, `eval/cards_v3_draft.xlsx` | 64KB, 68KB | 동결 전 초안 | 동결본(`cards_v2.xlsx`, `cards_v3.xlsx`)이 있어 지워도 됨 **→ 처리됨(삭제, 2026-11-25)** |
| `eval/cards_v1.xlsx` | 48KB | 보정 전 원본(CLAUDE.md가 수정 금지로 지정) | **두기**(수정만 금지, 삭제도 하지 않는다) |
| `ui_design/` | 32KB | 화면 설계 메모 | 기록용 |
| `src/cards_spec.py`, `build_cards*.py`, `apply_user_text.py` | - | 카드 제작 도구 | **두기**(test 카드 문장이 `cards_spec_v3.py`에 있어 test 후에도 열지 않는다) |
| `.env` | - | API 키 파일(값은 읽거나 출력하지 않음) | 헤드리스만 쓰면 불필요하지만 삭제하지 말고 사용자가 판단 |

## 두어야 하는 것
`data/`, `eval/cards_v*.xlsx`, `eval/golden.csv`, `eval/experiments.csv`, `src/`, `prompts/`, `schemas/`, `CLAUDE.md`, `CHANGELOG.md`, `HANDOFF.md`, `output/eval/test_runs.json`(test 사용 횟수 기록, 지우면 test를 다시 3번 돌릴 수 있게 되므로 **절대 지우지 않는다**).
