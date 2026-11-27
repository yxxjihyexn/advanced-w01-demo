# 고객 문의 분류·우선순위 서비스 — 구현 계획 (수정본 v2)

> **최종 상태 (2026-11-25 갱신): 구현·평가·최종 test까지 모두 끝났고 제출물 정리 단계입니다.** 아래 '단계 목록' 이하는 초기 계획 원문이며, 실제 진행과 다른 점은 이 박스가 우선합니다.

| 계획 단계 | 실제 결과 |
|---|---|
| 0~6, 8~10 (뼈대, 데이터, 스키마, 프롬프트, 분류, 추출, 스코어, 체이닝, 큐) | 완료. `src/pipeline.py`, `src/run_queue.py` |
| 7, 13 (function calling 도구) | `src/lookup.py`만 만들고 **파이프라인에는 쓰지 않음**(API 방식 전용). 13(추가 도구)은 하지 않음 |
| 10-B (Streamlit) | 완료. `app.py`, `pages/상세.py` |
| 11 (Prefix cache) | 고정부를 앞에 두는 구조로 반영. 헤드리스는 캐시 조절 불가, 호출 기록의 캐시 토큰으로 확인 |
| 12 (평가 자동화) | 완료. `src/eval_run.py`, `eval/experiments.csv`(실행 60줄: 기존 54 + 평가셋 v4 6, 2026-11-27 기준) |
| 14 (모델 변경 실험) | **하지 않음**(`claude-haiku-5-5`만 사용) |
| 15 (최종 점검 + README) | 완료. `README.md`, `output/결과리포트_최종.xlsx` |
| 변경점 | 모델 호출 방식을 API 키에서 **Claude Code 헤드리스(`claude -p`)**로 바꿈. 평가셋은 계획의 35건에서 **270건(dev 180 / test 90)**으로 확대, 정답 카드 동결 |
| 고도화: 평가셋 v4 (2026-11-27) | 실제 고객 말투에 가까운 **40건(dev 전용, 측정 전용)** 추가·동결(`eval/cards_v4.xlsx`, 주문 ORD-1158~1183). 최종 구성 그대로 측정: 격리 40/40·30/30·40/40, 종단 전부 맞음 39·39·40/40, 놓친 건 0/10, 잘못 막은 건 0/30. 상세 `eval/V4_DESIGN.md`, README 6장 |

**최종 결과**: 개선 ①(정보·절차 문의 통과)과 ①-b(주문번호 있는 정보 문의 통과)만 채택, 나머지 실험(②~⑧)은 미채택·기각·옵션. dev 종단 전부 맞음 94.4~96.7%, **test 87/90(96.7%)**, 놓친 건 0/11, 잘못 막은 건 0/79(test 1/3회 사용, 더 돌리지 않음). 추가 검증 v4(40건, 2026-11-27): 종단 전부 맞음 97.5~100%(기존 270건과 직접 비교하지 않음). 상세는 README, `CHANGELOG.md`, `HANDOFF.md`.

흐름: 접수 → 분류 → 추출 → 주문 조회(도구) → 스코어링 → 우선순위 큐

## 이번 수정에서 바뀐 점

| 요청 | 반영 위치 |
|---|---|
| 접수 단계 추가 | 2단계 (신규) |
| 리뷰형 글 5~10건 섞기 | 1단계 (inquiries.csv에 8건) |
| few-shot용(10건)과 golden(35건) 분리 | 1단계 (`data/fewshot.csv`, `eval/golden.csv`) |
| lookup_product / lookup_return_policy | 13단계 (선택, 핵심 흐름 뒤) |
| experiments.csv | 12단계 |
| baseline은 전 단계 같은 모델 | `src/config.py`의 `STAGE_MODELS` (전부 같은 값), 모델 변경은 14단계 (선택) |
| Streamlit 웹 화면 | 10-B단계 (선택, 큐 출력 뒤) |
| 발표·보고서 | 제외 |
| 범위 변경 | 상품을 소형 전자기기 8종으로 좁히고, 고액 기준을 5만원 이상으로 정함 (1단계 데이터와 LABELING_GUIDE.md 반영) |

## 번호 대응표 (이전 계획 → 수정본)

이전 0,1단계 → 0,1 / (신규 2 접수) / 이전 2~9단계 → 3~10 / 이전 10 → 11 / 이전 11 → 12 / 이전 12 → 15

## 단계 목록

### 핵심 흐름 (필수)

| # | 단계 | 완료 기준 명령 | 기대 출력(요약) |
|---|---|---|---|
| 0 | 프로젝트 뼈대 | `python -m src.check_setup` | `OK: API 키 확인됨, 폴더 구조 정상` |
| 1 | 더미 데이터 (주문 30, 문의 40(리뷰 8), few-shot 10, golden 35) | `python -m src.validate_data` | 건수·카테고리·겹침 0건 확인 후 `OK: 데이터 검증 통과` |
| 2 | 접수: 문의 1건 입력 → `inquiries.csv`에 저장 | `python -m src.intake --text "..."` | `접수 완료: Q041` |
| 3 | 출력 형식(JSON Schema) | `python -m src.test_schemas` | 정상 샘플 통과, 잘못된 샘플 거부 |
| 4 | 프롬프트 (System/User 분리, Few-shot, Rubric, 캐시 순서) | `python -m src.show_prompt --stage classify --sample 1` | 고정부가 앞, 가변부가 뒤 |
| 5 | 분류 + 답변 가능 여부 | `python -m src.classify --id Q006` | category·answerable 출력 |
| 6 | 정보 추출 | `python -m src.extract --id Q001` | order_id·product·issue_summary |
| 7 | 도구: lookup_order (function calling) | `python -m src.tool_demo --id Q001` | 도구 호출 로그와 주문 정보 |
| 8 | 스코어링 (CoT + Rubric) | `python -m src.score --id Q001` | reasoning → score → 등급 |
| 9 | 체이닝 + 답변 불가 처리 | `python -m src.pipeline --id Q011` | `status: insufficient_info` |
| 10 | 우선순위 큐 출력 | `python -m src.run_queue` | 점수 내림차순 표 |
| 11 | Prefix cache 확인 | `python -m src.cache_report` | 2번째 호출부터 cache_read 증가 |
| 12 | 평가 자동화 + experiments.csv | `python -m eval.run --name baseline` | 지표 + PASS/FAIL, experiments.csv에 1줄 추가 |
| 15 | 최종 점검 + README | `python -m eval.run --name final && python -m src.run_queue` | 평가 PASS 후 큐 출력 |

### 선택 단계 (핵심 흐름과 무관, 하고 싶을 때만)

| # | 단계 | 완료 기준 명령 |
|---|---|---|
| 10-B | Streamlit 웹 화면 (큐 표 + 문의 접수 폼) | `streamlit run app.py` → 브라우저에 큐 표시 |
| 13 | 도구 추가: lookup_product, lookup_return_policy (+ products.csv, return_policy.csv) | `python -m src.tool_demo --id Q028 --tools all` |
| 14 | 모델 변경 실험 (단계별로 다른 모델) → experiments.csv에 줄 추가해 비교 | `python -m eval.run --name haiku-classify --stage-model classify=<모델>` |

## 12단계: experiments.csv

평가를 돌릴 때마다 1줄씩 쌓입니다.

| 열 | 뜻 |
|---|---|
| run_name | 실험 이름 (baseline 등) |
| change | 무엇을 바꿨는지 (프롬프트 수정, 모델 변경 등) |
| classify_acc / extract_acc / answerable_acc / priority_acc | 정확도 |
| avg_latency_sec | 문의 1건당 평균 응답시간 |
| total_cost_usd | 전체 호출 비용 (토큰 × 단가) |

baseline은 분류·추출·스코어링 모두 같은 모델(`src/config.py`의 `MODEL`)로 한 번 돌려 기록합니다.

## 데이터 분리 원칙 (1단계)

| 파일 | 용도 | 건수 |
|---|---|---|
| `data/inquiries.csv` | 큐에 보여줄 실제 입력 (정답 없음) | 40 (리뷰 8) |
| `data/fewshot.csv` | 프롬프트에 넣는 예시 (정답 있음) | 10 |
| `eval/golden.csv` | 채점용 (정답 있음, 프롬프트에 절대 넣지 않음) | 35 |

세 파일은 ID·문장이 겹치지 않고, 비슷한 문장(유사도 0.8 이상)도 없어야 합니다. `validate_data`가 자동으로 검사합니다.
