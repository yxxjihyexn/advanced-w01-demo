"""5단계: 정보 추출 호출. 추출 프롬프트로 Claude를 부르고, 응답을 스키마와 원문으로 검사한다.

사용법:
    python -m src.extract --id Q002 --id Q011 --id Q029

동작:
1) API용 스키마 만들기 (지원되지 않는 키워드 제거, src/classify.py의 make_api_schema 재사용)
2) Structured Outputs(output_config.format)로 호출
3) 응답을 schemas/extract.schema.json 전체로 다시 검사
4) 환각 검사: order_id와 product가 원문 글자 그대로 들어 있는지 확인한다.
   원문에 없으면 '환각 의심'으로 표시한다.
"""
import argparse
import json
import re
import sys
import time

import anthropic
from dotenv import load_dotenv
from jsonschema import Draft202012Validator

from src import config
from src.classify import make_api_schema
from src.intake import load_inquiry
from src.llm import API_ERRORS, make_client
from src.prompts import build_system, build_user

MAX_TOKENS = 512


def load_full_schema() -> dict:
    path = config.SCHEMAS_DIR / "extract.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def check_schema(full_schema: dict, data) -> list[str]:
    validator = Draft202012Validator(full_schema)
    problems = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(최상위)"
        problems.append(f"{where}: {err.message}")
    return problems


def _squash(text: str) -> str:
    """공백을 없애고 소문자로 바꿔서 비교한다 (예: '무선 이어폰' == '무선이어폰')."""
    return re.sub(r"\s+", "", text).lower()


def hallucination_flags(inquiry_text: str, parsed: dict | None) -> list[str]:
    """추출한 값이 원문에 실제로 있는지 확인한다. 없으면 '환각 의심'으로 돌려준다."""
    if parsed is None:
        return []
    source = _squash(inquiry_text)
    flags = []
    for field in ("order_id", "product"):
        value = parsed.get(field)
        if value is None:
            continue
        if field == "order_id":
            # 'ord-1002', 'ORD1002', '주문번호 1002', '주문 1002번' 같은 변형도 인정한다.
            # (LABELING_GUIDE.md의 정규화 기준) 숫자 4자리가 원문에 따로 있으면 원문에 있는 번호로 본다.
            digits = re.sub(r"\D", "", value)
            found = bool(digits) and digits in re.findall(r"\d+", inquiry_text)
        else:
            found = _squash(value) in source
        if not found:
            flags.append(f"{field}='{value}' 는 원문에 없음 → 환각 의심")
    return flags


def extract_one(client: anthropic.Anthropic, inquiry: dict, full_schema: dict, api_schema: dict) -> dict:
    system_text = build_system("extract")
    user_text = build_user("extract", inquiry)

    started = time.perf_counter()
    response = client.messages.create(
        model=config.STAGE_MODELS["extract"],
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
    halluc = hallucination_flags(inquiry["text"], parsed)
    # 고도화 A: 구매일 표현이 원문에 없으면(LLM이 바꿔 쓴 경우) 버리고 조회하지 않는다. 오류로 멈추지 않고 기록만 남긴다(설계안 2-2).
    date_text_dropped = None
    if isinstance(parsed, dict) and parsed.get("purchase_date_text") and not schema_problems:
        if _squash(parsed["purchase_date_text"]) not in _squash(inquiry["text"]):
            date_text_dropped = parsed["purchase_date_text"]
            parsed["purchase_date_text"] = None

    usage = response.usage
    return {
        "inquiry_id": inquiry["inquiry_id"],
        "inquiry_text": inquiry["text"],
        "model": response.model,
        "stop_reason": response.stop_reason,
        "block_types": block_types,
        "raw_text": raw_text,
        "parsed": parsed,
        "parse_error": parse_error,
        "schema_problems": schema_problems,
        "hallucination_flags": halluc,
        "date_text_dropped": date_text_dropped,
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
    print(f"원문: {result['inquiry_text']}")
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
    print("[환각 검사 (추출값이 원문에 있는지)]")
    if result["hallucination_flags"]:
        for f in result["hallucination_flags"]:
            print(f"  - {f}")
        print("  결과: 환각 의심")
    else:
        print("  결과: 통과 (추출한 값이 모두 원문에 있음)")
    print()
    print("[토큰과 시간]")
    print(f"  입력 토큰(캐시 아닌 부분): {result['input_tokens']}")
    print(f"  출력 토큰: {result['output_tokens']}")
    print(f"  캐시 쓰기(cache_creation): {result['cache_creation_input_tokens']}")
    print(f"  캐시 읽기(cache_read): {result['cache_read_input_tokens']}")
    print(f"  응답 시간: {result['seconds']:.2f}초")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="정보 추출 호출 (5단계)")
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
            result = extract_one(client, inquiry, full_schema, api_schema)
        except API_ERRORS as e:
            print(f"API 오류 ({inquiry_id}): {e}")
            all_ok = False
            continue
        print_result(result)
        if result["schema_problems"] or result["hallucination_flags"] or result["stop_reason"] == "max_tokens":
            all_ok = False

    print("OK: 모든 응답이 스키마를 통과하고 환각 의심이 없음" if all_ok else "FAIL: 스키마 실패 또는 환각 의심 있음")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
