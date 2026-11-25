baseline_v1 (복사 날짜: 2026-11-24)

[보관 내용]
- prompts/ : 분류·추출·스코어·주문조회 프롬프트 (스코어에 '근거는 완전한 문장으로' 규칙 추가 후 버전)
- data/fewshot.csv : priority_reason 8개를 완전한 문장으로 고친 후 버전
- src/config.py : 모델 이름과 생각 설정이 들어 있는 설정 파일
- schemas/ : 분류·추출·스코어 JSON Schema 원본

[모델 설정]
- 모델 이름(MODEL): claude-haiku-5-5
- 단계별 모델(STAGE_MODELS): classify, extract, score, lookup 모두 claude-haiku-5-5
- 생각(THINKING): {"type": "adaptive", "display": "omitted"}
  (claude-haiku-5-5의 기본값과 같은 설정을 명시적으로 적은 것. effort는 생략 = 모델 기본값 medium)

[검증 결과]
- validate_data 통과 (겹침 검사 포함)
- Q006, Q002, Q007 reasoning이 완전한 문장으로 끝남

[참고]
- 이 프로젝트는 git 저장소가 아니라서 폴더 복사로 보관함

[상태 갱신 - 2026-11-24]
- 리뷰 규칙 수정 반영, 평가 실행 전
- 수정 내용: type이 '리뷰'인 글은 주문번호가 없어도, 칭찬만 있어도 멈추지 않고 스코어링까지 진행 (src/pipeline.py)
- 수정 근거: LABELING_GUIDE.md와 코드의 불일치를 가이드 기준으로 맞춘 것. golden 평가 결과를 보고 한 수정이 아님 (CHANGELOG.md 참고)
- 추가 보관: src/pipeline.py, CHANGELOG.md
- 영향받은 5건(Q033, Q034, Q036, Q037, Q040) 재실행 결과: 모두 스코어링까지 정상 종료
