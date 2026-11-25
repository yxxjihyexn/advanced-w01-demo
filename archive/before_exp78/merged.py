"""실험 ⑦: 분류와 추출을 한 번의 호출로 합친 호출 (격리 평가 전용, 파이프라인에는 연결하지 않았다).

지시문은 prompts.build_system("merged")가 기존 분류·추출 지시문의 단락을 그대로 이어 붙여 만든다.
출력은 분류 4칸 + 추출 3칸을 한 JSON에 담고, 스키마는 schema_store가 두 스키마를 합쳐 만든다.
"""
import json
import time

from src import config
from src.classify import check_schema
from src.extract import hallucination_flags
from src.prompts import build_system, build_user

MAX_TOKENS = 1024


def merged_one(client, inquiry: dict, full_schema: dict, api_schema: dict) -> dict:
    system_text = build_system("merged")
    user_text = build_user("merged", inquiry)

    started = time.perf_counter()
    response = client.messages.create(
        model=config.MODEL,
        max_tokens=MAX_TOKENS,
        thinking=config.THINKING,
        system=[{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user_text}],
        output_config={"format": {"type": "json_schema", "schema": api_schema}},
    )
    elapsed = time.perf_counter() - started

    raw_text = "\n".join(block.text for block in response.content if block.type == "text")
    parsed = None
    parse_error = None
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as e:
        parse_error = str(e)
    schema_problems = check_schema(full_schema, parsed) if parsed is not None else ["JSON 파싱 실패"]
    usage = response.usage
    return {
        "inquiry_id": inquiry["inquiry_id"],
        "model": response.model,
        "stop_reason": response.stop_reason,
        "raw_text": raw_text,
        "parsed": parsed,
        "parse_error": parse_error,
        "schema_problems": schema_problems,
        "hallucination_flags": hallucination_flags(inquiry["text"], parsed),
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
        "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
        "seconds": elapsed,
    }
