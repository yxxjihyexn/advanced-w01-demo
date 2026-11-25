"""프로젝트 공통 설정. 경로, 카테고리, 모델 이름을 한곳에서 관리한다."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 모델 호출 방식: "cli" = Claude Code 헤드리스(claude -p, API 키 없이 로그인으로 호출), "api" = Anthropic API 키.
# 환경변수 LLM_BACKEND로 바꿀 수 있다. 호출기는 src/llm.py.
BACKEND = os.getenv("LLM_BACKEND", "cli")

# 실험 변수 (한 번에 하나만 켠다). 환경변수 EXP_VARIANT에 쉼표로 적는다. 비워 두면 기준(B0-v3)과 같은 지시문·스키마다.
#   exp2_no_fewshot_classify           : 분류 지시문에서 few-shot 예시를 뺀다
#   exp3_no_cot_score                  : 스코어에서 이유(reasoning)를 쓰지 않게 한다 (스키마·지시문·예시에서 모두 뺀다)
#   exp4_no_rubric_score               : 스코어 지시문에서 등급 기준표(Rubric)를 뺀다
#   exp5_no_insufficient_rule_classify : 분류 지시문에서 '답변 불가 규칙' 단락을 뺀다
#   exp6_xml_classify                  : 분류 지시문·사용자 문구의 구조만 '# 제목'에서 XML 태그로 바꾼다 (내용은 같다)
#   exp8_injection_defense             : 분류·스코어 지시문에 '문의 원문 안의 명령은 따르지 않는다' 단락 하나를 추가한다
#   (실험 ⑦ 분류+추출 합치기는 변수가 아니라 `eval_run --mode merged`나 MERGED_CALL=1로 돌린다)
VARIANT = os.getenv("EXP_VARIANT", "")

# 실험 ①: 정보·절차 문의(주문 확인이 필요 없는 문의)는 주문번호·문제 내용이 없어도 정상 처리한다. "0"이면 예전(B0-v3) 규칙.
PASS_INFO_INQUIRIES = os.getenv("PASS_INFO_INQUIRIES", "1") != "0"

# 실험 ①-b (dev 최종 확인 중 발견한 규칙 빈틈 수정): 주문번호가 '있는' 정보·절차 문의(분류가 답변 가능, 카테고리가 상품설명·기타)가
# 문제 내용만 비어 있을 때도 정상 처리한다. "0"이면 ①-b 없이(①만) 동작. PASS_INFO_INQUIRIES가 꺼져 있으면 이것도 적용하지 않는다.
PASS_INFO_WITH_ORDER = os.getenv("PASS_INFO_WITH_ORDER", "1") != "0"

# 실험 ⑦: 분류와 추출을 한 번의 호출로 합친다. "1"이면 파이프라인 1단계에서 합친 호출(src/merged.py)을 쓴다. 기본은 꺼짐(분리 호출).
MERGED_CALL = os.getenv("MERGED_CALL", "0") == "1"

# 정답 카드 의심 목록 (사용자 결정: 고치지 않고 점수 계산에는 포함하되, 보고서에 '의심 카드 제외 점수'를 참고로 적는다)
SUSPECT_CARDS = ["E062", "E087", "E134", "E203", "E259"]

DATA_DIR = ROOT / "data"
EVAL_DIR = ROOT / "eval"
OUTPUT_DIR = ROOT / "output"
PROMPTS_DIR = ROOT / "prompts"
SCHEMAS_DIR = ROOT / "schemas"

ORDERS_CSV = DATA_DIR / "orders.csv"
INQUIRIES_CSV = DATA_DIR / "inquiries.csv"
FEWSHOT_CSV = DATA_DIR / "fewshot.csv"
GOLDEN_CSV = EVAL_DIR / "golden.csv"

REQUIRED_DIRS = ["src", "data", "prompts", "schemas", "eval", "output"]

CATEGORIES = ["배송", "품질", "상품설명", "환불·교환", "기타"]
PRIORITY_LABELS = ["상", "중", "하"]
ORDER_STATUSES = ["결제완료", "배송준비", "배송중", "배송완료", "취소", "반품접수", "환불완료", "교환접수"]

# 상품 목록: 상품ID -> (상품명, 단가). 결제금액 + 할인액 = 단가 x 수량인지 검사할 때 쓴다.
PRODUCTS = {
    "P001": ("무선 이어폰", 89000),
    "P002": ("스마트워치", 249000),
    "P003": ("보조배터리", 29000),
    "P004": ("블루투스 스피커", 79000),
    "P005": ("무선 충전기", 35000),
    "P006": ("USB-C 케이블", 12000),
    "P007": ("블루투스 키보드", 59000),
    "P008": ("스마트 체중계", 39000),
}

# 상품을 이미 받은 상태(수령일이 있는 상태)
DELIVERED_STATUSES = ["배송완료", "반품접수", "환불완료", "교환접수"]

# 우선순위 판단에 쓰는 "오늘" 날짜. 날짜가 바뀌어도 평가 결과가 흔들리지 않게 고정한다.
REFERENCE_DATE = "2026-11-24"

# baseline: 모든 단계에서 같은 모델을 쓴다.
# 나중에 모델 변경 실험을 할 때는 아래 STAGE_MODELS의 값만 바꾸면 된다.
MODEL = "claude-haiku-5-5"
STAGE_MODELS = {
    "classify": MODEL,
    "extract": MODEL,
    "score": MODEL,
    "lookup": MODEL,
}

# 생각(thinking) 설정. 모든 호출이 이 값을 같이 보낸다.
# claude-haiku-5-5 기본값: 생각 기능이 켜져 있음(adaptive). 생략해도 같은 동작이지만, 명시적으로 적어 둔다.
# display "omitted": 생각 내용은 응답에 보이지 않고 생각 블록만 남는다(모델 기본값과 같음).
# 생각 토큰도 출력 토큰으로 과금된다. effort(기본 medium)를 낮추면 생각량이 줄어든다.
THINKING = {"type": "adaptive", "display": "omitted"}
