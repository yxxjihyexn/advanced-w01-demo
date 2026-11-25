"""프로젝트 공통 설정. 경로, 카테고리, 모델 이름을 한곳에서 관리한다."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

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
