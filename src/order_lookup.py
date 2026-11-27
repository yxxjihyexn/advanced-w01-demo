"""6단계: 주문 조회 도구. orders.csv에서 주문을 찾아 돌려준다.

- 지연 일수는 AI가 아니라 이 코드가 계산한다. 기준일은 config.REFERENCE_DATE(고정된 오늘)이다.
- 주문번호가 없거나 CSV에 없으면 NOT_FOUND를 돌려준다.
"""
from datetime import date

from src import config
from src.data_io import read_csv

# Claude에게 알려 줄 도구 정의 (Function calling).
# strict: true로 주문번호가 반드시 문자열이고 다른 칸이 없도록 강제한다.
LOOKUP_ORDER_TOOL = {
    "name": "lookup_order",
    "description": (
        "주문번호로 주문 정보를 조회한다. 상품, 배송상태, 주문일, 결제금액, 배송 예정일, "
        "지연 일수를 돌려준다. 주문번호가 없거나 찾을 수 없으면 NOT_FOUND를 돌려준다."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "주문번호. 예: ORD-1002"},
        },
        "required": ["order_id"],
        "additionalProperties": False,
    },
}


def _to_result(row: dict) -> dict:
    ref = date.fromisoformat(config.REFERENCE_DATE)
    expected = row["expected_delivery"] or None
    delivered = row["delivered_date"] or None

    delay_days = None
    if expected and row["status"] not in ("취소", "환불완료"):
        exp_date = date.fromisoformat(expected)
        # 이미 받았으면 받은 날 기준, 아직이면 오늘 기준으로 예정일보다 늦은 일수를 센다.
        end_date = date.fromisoformat(delivered) if delivered else ref
        delay_days = max(0, (end_date - exp_date).days)

    return {
        "result": "FOUND",
        "order_id": row["order_id"],
        "product": row["product_name"],
        "status": row["status"],
        "order_date": row["order_date"],
        "amount": int(row["amount"]),
        "expected_delivery": expected,
        "delivered_date": delivered,
        "delay_days": delay_days,
        "reference_date": config.REFERENCE_DATE,
    }


def lookup_order(order_id: str | None) -> dict:
    """주문 한 건을 찾는다. 없으면 NOT_FOUND와 이유를 돌려준다."""
    if not order_id or not order_id.strip():
        return {"result": "NOT_FOUND", "reason": "주문번호가 없음"}
    key = order_id.strip().upper()
    for row in read_csv(config.ORDERS_CSV):
        if row["order_id"] == key:
            return _to_result(row)
    return {"result": "NOT_FOUND", "reason": f"{key} 주문이 orders.csv에 없음"}


# ---- 고도화 A (2026-11-27, 설계안 2-2·2-4): 상품명+구매일로 주문 후보 찾기 (코드) ----
# 줄여 쓴 상품명도 정식 이름으로 맞춘다 (validate_cards.PRODUCT_ALIASES와 같은 줄임말).
PRODUCT_SHORT = {
    "무선 이어폰": ["이어폰"], "블루투스 스피커": ["스피커"], "블루투스 키보드": ["키보드"], "스마트 체중계": ["체중계"],
    "무선 충전기": ["충전기"], "USB-C 케이블": ["케이블"], "스마트워치": ["워치"], "보조배터리": ["배터리"],
}


def canonical_product(text: str | None) -> str | None:
    """추출한 상품명을 장부의 정식 상품명으로 바꾼다. 정확히 한 상품에만 맞을 때만 돌려주고, 아니면 None."""
    if not text:
        return None
    t = "".join(text.split()).lower()
    hits = {name for name, short in PRODUCT_SHORT.items()
            if any("".join(x.split()).lower() in t for x in [name] + short)}
    return next(iter(hits)) if len(hits) == 1 else None


def find_by_product_date(product_name: str, order_date: str) -> list[str]:
    """장부에서 상품명이 같고 주문일이 그 날짜(YYYY-MM-DD)인 주문번호 목록. 평가용: 장부 전체에서 찾는다.
    실제 서비스에서는 반드시 그 고객의 주문 안에서만 찾아야 한다(설계안 2-6 운영 주의)."""
    return [r["order_id"] for r in read_csv(config.ORDERS_CSV)
            if r["product_name"] == product_name and r["order_date"] == order_date]
