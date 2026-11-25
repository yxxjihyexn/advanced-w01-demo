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
