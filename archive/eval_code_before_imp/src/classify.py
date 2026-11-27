"""4단계: 분류 호출. 분류 프롬프트로 Claude를 부르고, 응답이 schemas/classify.schema.json 모양인지 검사한다.

사용법:
    python -m src.classify --id Q001 --id Q011

동작:
1) 스키마에서 API가 지원하지 않는 키워드를 뺀 "API용 스키마"를 만든다 (claude-api 스킬 문서 기준).
2) Structured Outputs(output_config.format)로 호출한다.
3) 받은 응답을 "원래 스키마 전체"로 코드에서 다시 검사한다. (빠진 제약은 여기서 잡는다)
"""
import argparse
import json
import sys
import time

import anthropic
from dotenv import load_dotenv
from jsonschema import Draft202012Validator

from src import config
from src.intake import load_inquiry
from src.llm import API_ERRORS, make_client
from src.prompts import build_system, build_user

# 이번 모델(claude-haiku-5-5)의 Structured Outputs 문서에서 지원하지 않는다고 나온 키워드와,
# 문서에 지원 여부가 없어서 안전하게 뺀 키워드.
# if/then/else, pattern은 지원 목록에 없어서 API에 보내지 않고 코드에서 검사한다.
UNSUPPORTED_KEYS = {
    "if", "then", "else",            # 조건부 규칙 (지원 목록에 없음)
    "minimum", "maximum",            # 숫자 범위 (지원하지 않음)
    "minLength", "maxLength",        # 문자열 길이 (지원하지 않음)
    "minItems", "maxItems",          # 배열 개수 (복잡한 배열 제약으로 분류됨)
    "pattern",                       # 정규식 (지원 목록에 없음)
    "$schema",                       # 메타 정보라 불필요
}

MAX_TOKENS = 1024


def load_full_schema() -> dict:
    path = config.SCHEMAS_DIR / "classify.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def make_api_schema(schema: dict) -> tuple[dict, list[str]]:
    """API가 받을 수 있는 모양으로 줄인 스키마와, 빼낸 키워드 목록을 돌려준다."""
    removed: set[str] = set()

    def clean(node):
        if isinstance(node, dict):
            out = {}
            for key, value in node.items():
                if key in UNSUPPORTED_KEYS:
                    removed.add(key)
                    continue
                out[key] = clean(value)
            return out
        if isinstance(node, list):
            return [clean(item) for item in node]
        return node

    return clean(schema), sorted(removed)


def check_schema(full_schema: dict, data) -> list[str]:
    """원래 스키마 전체로 검사하고, 문제가 있으면 설명 목록을 돌려준다."""
    validator = Draft202012Validator(full_schema)
    problems = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(최상위)"
        problems.append(f"{where}: {err.message}")
    return problems


def classify_one(client: anthropic.Anthropic, inquiry: dict, full_schema: dict, api_schema: dict) -> dict:
    system_text = build_system("classify")
    user_text = build_user("classify", inquiry)

    started = time.perf_counter()
    response = client.messages.create(
        model=config.STAGE_MODELS["classify"],
        max_tokens=MAX_TOKENS,
        thinking=config.THINKING,
        system=[{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user_text}],
        output_config={"format": {"type": "json_schema", "schema": api_schema}},
    )
    elapsed = time.perf_counter() - started

    block_types = [block.type for block in response.content]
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
        "block_types": block_types,
        "raw_text": raw_text,
        "parsed": parsed,
        "parse_error": parse_error,
        "schema_problems": schema_problems,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
        "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
        "seconds": elapsed,
    }


def print_result(result: dict) -> None:
    print("=" * 70)
    print(f"문의 {result['inquiry_id']}")
    print("=" * 70)
    print(f"모델: {result['model']}")
    print(f"stop_reason: {result['stop_reason']}")
    print(f"응답 블록 종류: {result['block_types']}")
    print()
    print("[원본 응답 텍스트]")
    print(result["raw_text"])
    print()
    print("[파싱 결과]")
    if result["parsed"] is not None:
        print(json.dumps(result["parsed"], ensure_ascii=False, indent=2))
    else:
        print(f"파싱 실패: {result['parse_error']}")
    print()
    print("[스키마 검사 (원래 스키마 전체)]")
    if result["schema_problems"]:
        for p in result["schema_problems"]:
            print(f"  - {p}")
        print("  결과: FAIL")
    else:
        print("  결과: 통과")
    print()
    print("[토큰과 시간]")
    print(f"  입력 토큰(캐시 아닌 부분): {result['input_tokens']}")
    print(f"  출력 토큰: {result['output_tokens']}")
    print(f"  캐시 쓰기(cache_creation): {result['cache_creation_input_tokens']}")
    print(f"  캐시 읽기(cache_read): {result['cache_read_input_tokens']}")
    print(f"  응답 시간: {result['seconds']:.2f}초")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="분류 호출 (4단계)")
    parser.add_argument("--id", action="append", required=True, help="문의 번호 (여러 번 쓸 수 있음)")
    args = parser.parse_args()

    load_dotenv(config.ROOT / ".env")
    full_schema = load_full_schema()
    api_schema, removed = make_api_schema(full_schema)
    print(f"API에 보낸 스키마에서 뺀 키워드: {removed}")
    print()

    client = make_client()
    all_ok = True
    for inquiry_id in args.id:
        inquiry = load_inquiry(inquiry_id)
        if inquiry is None:
            print(f"없음: {inquiry_id}")
            all_ok = False
            continue
        try:
            result = classify_one(client, inquiry, full_schema, api_schema)
        except API_ERRORS as e:
            print(f"API 오류 ({inquiry_id}): {e}")
            all_ok = False
            continue
        print_result(result)
        if result["schema_problems"] or result["stop_reason"] == "max_tokens":
            all_ok = False

    print("OK: 모든 응답이 스키마를 통과함" if all_ok else "FAIL: 일부 응답이 스키마를 통과하지 못함")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
