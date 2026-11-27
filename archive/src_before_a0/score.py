"""7단계: 스코어링 (CoT + Rubric). 호출 한 번만 담당한다.

입력(chain)은 파이프라인이 앞 단계 결과로 만들어 넘긴다. 이 파일은 전역 변수를 쓰지 않는다.
여러 단계를 묶는 일은 src/pipeline.py가 한다.

- reasoning은 score보다 먼저 나와야 한다. (스키마는 순서를 못 보니 key_order_problems로 따로 검사)
"""
import json
import time

import anthropic

from src import config
from src.classify import check_schema
from src.prompts import build_system, build_user

KEY_ORDER = ["reasoning", "score", "priority_label"]
MAX_TOKENS = 1024

# LABELING_GUIDE.md 기준에서 근거로 쓰일 말들. reasoning 안에 있는지 보여 준다.
GUIDE_TERMS = ["5만원", "고액", "지연", "예정일", "안전", "신고", "반복", "환불", "교환", "단순", "정보 부족"]


def order_info_text(order: dict | None) -> str:
    """주문 조회 결과를 스코어 프롬프트에 넣을 한 줄 글로 바꾼다."""
    if order is None:
        return "조회 안 함 (주문번호 없음)"
    if order["result"] == "NOT_FOUND":
        return f"NOT_FOUND ({order['reason']})"
    delay = order["delay_days"]
    delay_text = "지연 해당 없음" if delay is None else f"지연 {delay}일"
    delivered = order.get("delivered_date")
    delivered_text = f"배송완료일 {delivered}, " if delivered else ""
    return (
        f"상품 {order['product']}, 상태 {order['status']}, 결제 {order['amount']:,}원, "
        f"예정일 {order['expected_delivery']}, {delivered_text}{delay_text} (기준일 {order['reference_date']})"
    )


def key_order_problems(parsed) -> list[str]:
    if not isinstance(parsed, dict):
        return []
    if "reasoning" not in parsed:
        # 이유(reasoning)가 없는 응답(실험 ③ 이유 쓰기 제거)에서는 '이유가 점수보다 먼저' 검사가 의미가 없다.
        # (기준 스키마에서는 reasoning이 필수라 스키마 검사가 먼저 잡으므로 기준 실행의 결과는 바뀌지 않는다)
        return []
    present = [k for k in KEY_ORDER if k in parsed]
    actual = [k for k in parsed if k in KEY_ORDER]
    if actual != present:
        return [f"항목 순서가 틀림: {actual} (기대: {present})"]
    return []


def score_call(
    client: anthropic.Anthropic,
    inquiry: dict,
    chain: dict,
    full_schema: dict,
    api_schema: dict,
) -> dict:
    """스코어 호출 한 번. chain: category, order_id, product, issue, order_info."""
    user_text = build_user("score", inquiry, chain)
    system = [{
        "type": "text",
        "text": build_system("score"),
        "cache_control": {"type": "ephemeral"},
    }]

    started = time.perf_counter()
    response = client.messages.create(
        model=config.STAGE_MODELS["score"],
        max_tokens=MAX_TOKENS,
        thinking=config.THINKING,
        system=system,
        messages=[{"role": "user", "content": user_text}],
        output_config={"format": {"type": "json_schema", "schema": api_schema}},
    )
    elapsed = time.perf_counter() - started

    raw_text = "\n".join(b.text for b in response.content if b.type == "text")
    parsed = None
    parse_error = None
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as e:
        parse_error = str(e)

    problems = check_schema(full_schema, parsed) if parsed is not None else ["JSON 파싱 실패"]
    problems += key_order_problems(parsed)

    reasoning = parsed.get("reasoning", "") if isinstance(parsed, dict) else ""
    usage = response.usage
    return {
        "stop_reason": response.stop_reason,
        "block_types": [b.type for b in response.content],
        "raw_text": raw_text,
        "parsed": parsed,
        "parse_error": parse_error,
        "problems": problems,
        "guide_hits": [t for t in GUIDE_TERMS if t in reasoning],
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
        "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
        "seconds": elapsed,
    }
