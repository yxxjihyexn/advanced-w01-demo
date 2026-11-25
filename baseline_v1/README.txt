baseline_v1 (갱신: 2026-11-24, 가이드 v2 반영, 평가 실행 전)

[상태]
- 가이드 v2(결정 1~4) 반영, 평가 실행 전. 평가셋(eval)은 아직 없음.
- 이전 baseline_v1(리뷰 규칙 수정 시점)은 archive/snapshot_before_v2/baseline_v1/ 에 그대로 보관되어 있음.
- 평가 결과를 보고 가이드를 바꾸지 않기로 함. (CHANGELOG.md 참고)

[보관 내용]
- prompts/ : 분류·추출·스코어·주문조회 프롬프트 (안전 위험, 번호 정규화, 중심 주문, 인용만, DB 우선 규칙 반영)
- schemas/ : 분류(safety_risk 포함)·추출·스코어 JSON Schema
- src/ : 코드 전체 (pipeline.py, config.py 등)
- data/fewshot.csv (safety_risk 열 추가), data/orders.csv (75건, discount 열), data/LABELING_GUIDE.md (v2)
- CHANGELOG.md

[모델 설정]
- 모델 이름(MODEL): claude-haiku-5-5
- 단계별 모델(STAGE_MODELS): classify, extract, score, lookup 모두 claude-haiku-5-5
- 생각(THINKING): {"type": "adaptive", "display": "omitted"}
  (claude-haiku-5-5의 기본값과 같은 설정을 명시적으로 적은 것. effort는 생략 = 모델 기본값 medium)

[검증 결과]
- validate_data 통과 (기존 검사 + 새 주문 검사, 겹침 검사 포함), test_schemas 통과
- 소량 호출 7건(임시 문장)으로 안전 위험 우선 접수, 번호 변형·복수·인용만, DB 불일치 규칙 반영 확인

[참고]
- 이 프로젝트는 git 저장소가 아니라서 폴더 복사로 보관함

[상태 갱신 2 - 2026-11-24]
- 가이드 공백 2건(카테고리 경계: 원인 기준, 여러 의도: 사유 순서) 확정을 가이드·프롬프트(classify_system.md, score_system.md)에 반영. 평가 실행 전.
- G028 정답 수정(환불·교환 -> 품질)은 가이드 공백을 메우는 수정이며 평가 결과와 무관 (CHANGELOG.md 참고). eval/golden.csv와 정답 카드(eval/cards_v1.xlsx)는 baseline에 넣지 않음.
- 추가 보관: src/gold_rules.py, cards_spec.py, build_cards.py, validate_cards.py, requirements.txt
- 이 baseline의 프롬프트 변경은 API로 다시 시험하지 않았음(조립·스키마 점검만 통과). 평가 때 처음 실제 호출로 측정됨.

[상태 갱신 3 - 2026-11-24]
- 사용자가 직접 쓴 10건의 문장을 카드 데이터에 반영(eval/cards_v1_applied.xlsx). 원본 eval/cards_v1.xlsx는 그대로.
- 추가 보관: src/apply_user_text.py, requirements.txt(xlrd 추가). 평가 실행 전.

[상태 갱신 4 - 2026-11-24]
- 카드 5건(E090, E091, E100, E108, E149) 정합성 보정은 문장과 정답을 맞춘 것이며 평가 결과와 무관(CHANGELOG.md 참고). 평가 실행 전.
- 보정은 eval/cards_v1_applied.xlsx에서만 했고 원본 cards_v1.xlsx는 그대로. src/validate_cards.py의 기대 건수만 보정에 맞춰 바뀜.

[상태 갱신 5 - 2026-11-24]
- 평가 실행기 1단계(src/eval_run.py, eval_metrics.py, eval_report.py) 추가 보관. 시험 실행 3건만 했고 프롬프트·가이드·카드는 바뀌지 않음.
