"""6단계: Function calling으로 주문 조회.

Claude가 문의를 보고 스스로 lookup_order 도구를 부르면, 이 코드가 도구를 실행하고
결과를 Claude에게 돌려준다. Claude는 그 결과를 받아 답을 이어 간다.

사용법:
    python -m src.lookup --id Q002 --id Q013 --id Q011

안전장치:
- 도구 호출은 문의 한 건당 최대 MAX_TOOL_CALLS회 (무한 반복 방지)
- 모델 호출은 MAX_MODEL_TURNS회를 넘지 않음
- 주문번호가 없는데 도구를 부르거나, NOT_FOUND인데 정보 부족으로 답하지 않으면 '정책 위반'으로 표시
"""
import argparse
import json
import re
import sys
import time

import anthropic
from dotenv import load_dotenv

from src import config
from src.intake import load_inquiry
from src.order_lookup import LOOKUP_ORDER_TOOL, lookup_order

MAX_TOOL_CALLS = 2                 # 문의 한 건당 도구 호출 최대 횟수
MAX_MODEL_TURNS = MAX_TOOL_CALLS + 1  # 모델 호출 최대 횟수 (도구 호출 후 답 한 번 더)
ORDER_PATTERN = re.compile(r"ORD-[0-9]{4}")


def _read_prompt(name: str) -> str:
    return (config.PROMPTS_DIR / name).read_text(encoding="utf-8")


def _usage_dict(resp, elapsed: float) -> dict:
    u = resp.usage
    return {
        "stop_reason": resp.stop_reason,
        "block_types": [b.type for b in resp.content],
        "input_tokens": u.input_tokens,
        "output_tokens": u.output_tokens,
        "cache_creation_input_tokens": u.cache_creation_input_tokens or 0,
        "cache_read_input_tokens": u.cache_read_input_tokens or 0,
        "seconds": elapsed,
    }


def run_one(client: anthropic.Anthropic, inquiry: dict) -> dict:
    system = [{
        "type": "text",
        "text": _read_prompt("lookup_system.md"),
        "cache_control": {"type": "ephemeral"},
    }]
    user_text = (
        _read_prompt("lookup_user.md")
        .replace("{{INQUIRY_ID}}", inquiry["inquiry_id"])
        .replace("{{INQUIRY_TEXT}}", inquiry["text"])
    )
    messages = [{"role": "user", "content": user_text}]

    tool_calls: list[dict] = []   # 도구 호출 기록
    model_calls: list[dict] = []  # 모델 호출 기록 (토큰, 시간)
    final_text = ""
    hit_limit = False

    for _ in range(MAX_MODEL_TURNS):
        started = time.perf_counter()
        resp = client.messages.create(
            model=config.STAGE_MODELS["lookup"],
            max_tokens=1024,
            thinking=config.THINKING,
            system=system,
            tools=[LOOKUP_ORDER_TOOL],
            messages=messages,
        )
        model_calls.append(_usage_dict(resp, time.perf_counter() - started))

        if resp.stop_reason != "tool_use":
            final_text = "\n".join(b.text for b in resp.content if b.type == "text")
            break

        # 도구를 부르겠다는 응답을 기록에 그대로 붙이고, 도구 결과를 이어서 보낸다.
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type != "tool_use":
                continue
            if len(tool_calls) >= MAX_TOOL_CALLS:
                output = {"result": "ERROR", "reason": f"도구 호출 한도({MAX_TOOL_CALLS}회) 초과"}
                is_error = True
            else:
                output = lookup_order(block.input.get("order_id"))
                tool_calls.append({"input": block.input, "output": output})
                is_error = False
            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": json.dumps(output, ensure_ascii=False),
                "is_error": is_error,
            })
        messages.append({"role": "user", "content": results})
    else:
        hit_limit = True

    return {
        "inquiry_id": inquiry["inquiry_id"],
        "inquiry_text": inquiry["text"],
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        "final_text": final_text,
        "hit_limit": hit_limit,
    }


def policy_checks(inquiry_text: str, tool_calls: list[dict], final_text: str, hit_limit: bool) -> list[str]:
    flags = []
    has_order_in_text = bool(ORDER_PATTERN.search(inquiry_text))

    if tool_calls and not has_order_in_text:
        flags.append("주문번호가 없는 문의인데 도구를 호출함")
    if not tool_calls and has_order_in_text:
        flags.append("주문번호가 있는데 도구를 호출하지 않음")

    for call in tool_calls:
        order_id = str(call["input"].get("order_id", "")).strip().upper()
        if order_id and order_id not in inquiry_text.upper():
            flags.append(f"조회한 주문번호 '{order_id}'가 원문에 없음 → 환각 의심")
        if call["output"]["result"] == "NOT_FOUND" and "상태: 정보 부족" not in final_text:
            flags.append("NOT_FOUND인데 '상태: 정보 부족'으로 답하지 않음")

    if hit_limit:
        flags.append("도구 호출 한도에서 멈춤 (최종 답 없음)")
    return flags


def print_result(result: dict, flags: list[str]) -> None:
    print("=" * 70)
    print(f"문의 {result['inquiry_id']}")
    print("=" * 70)
    print(f"원문: {result['inquiry_text']}")
    print()

    for i, call in enumerate(result["model_calls"], 1):
        print(f"[API 호출 {i}] stop_reason={call['stop_reason']} / 블록={call['block_types']}")
        print(f"  입력 토큰(캐시 아닌 부분): {call['input_tokens']} / 출력 토큰: {call['output_tokens']}")
        print(f"  캐시 쓰기: {call['cache_creation_input_tokens']} / 캐시 읽기: {call['cache_read_input_tokens']}")
        print(f"  응답 시간: {call['seconds']:.2f}초")

    print()
    if result["tool_calls"]:
        for call in result["tool_calls"]:
            order_id = call["input"].get("order_id")
            print(f'[도구 호출] lookup_order(order_id="{order_id}")')
            print(f"[도구 결과] {json.dumps(call['output'], ensure_ascii=False)}")
    else:
        print("[도구 호출] 없음")
    print()

    print("[최종 답변]")
    print(result["final_text"] if result["final_text"] else "(없음)")
    print()

    total_in = sum(c["input_tokens"] for c in result["model_calls"])
    total_out = sum(c["output_tokens"] for c in result["model_calls"])
    total_w = sum(c["cache_creation_input_tokens"] for c in result["model_calls"])
    total_r = sum(c["cache_read_input_tokens"] for c in result["model_calls"])
    print(f"[합계] 도구 {len(result['tool_calls'])}회 / API {len(result['model_calls'])}회 | "
          f"입력 {total_in} / 출력 {total_out} / 캐시 쓰기 {total_w} / 캐시 읽기 {total_r}")
    print("[정책 검사] " + ("결과: 통과" if not flags else "결과: 문제 있음"))
    for f in flags:
        print(f"  - {f}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="주문 조회 도구 호출 (6단계)")
    parser.add_argument("--id", action="append", required=True, help="문의 번호 (여러 번 쓸 수 있음)")
    args = parser.parse_args()

    load_dotenv(config.ROOT / ".env")
    client = anthropic.Anthropic()
    all_ok = True

    for inquiry_id in args.id:
        inquiry = load_inquiry(inquiry_id)
        if inquiry is None:
            print(f"없음: {inquiry_id}")
            all_ok = False
            continue
        try:
            result = run_one(client, inquiry)
        except anthropic.APIError as e:
            print(f"API 오류 ({inquiry_id}): {e}")
            all_ok = False
            continue
        flags = policy_checks(result["inquiry_text"], result["tool_calls"], result["final_text"], result["hit_limit"])
        print_result(result, flags)
        if flags:
            all_ok = False

    print("OK: 모든 문의에서 정책 위반 없음" if all_ok else "FAIL: 정책 위반 또는 오류 있음")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
