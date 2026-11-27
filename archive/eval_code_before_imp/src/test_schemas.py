"""2·3단계 점검: JSON Schema가 정상 결과는 통과시키고, 잘못된 결과는 거부하는지 확인한다.

사용법: python -m src.test_schemas

참고: JSON Schema 표준은 항목의 "순서"를 검사하지 못한다.
그래서 reasoning이 score보다 앞에 오는지는 별도의 순서 검사로 확인한다.
"""
import json
import sys

from jsonschema import Draft202012Validator

from src import config

# 스코어에서 반드시 지켜야 하는 항목 순서 (근거 → 점수 → 등급)
SCORE_KEY_ORDER = ["reasoning", "score", "priority_label"]

VALID_SAMPLES = [
    ("classify", "정상 분류 샘플", {
        "category": "배송", "answerable": True, "missing_info": [], "safety_risk": False,
    }),
    ("extract", "정상 추출 샘플", {
        "order_id": "ORD-1002", "product": "스마트워치",
        "issue_summary": "배송이 예정일을 넘겼는데 도착하지 않음",
    }),
    ("score", "정상 스코어 샘플", {
        "reasoning": "예정일보다 8일 지연된 25만원 주문이라 5만원 이상 지연 기준에 해당한다.",
        "score": 5, "priority_label": "상",
    }),
]

INVALID_SAMPLES = [
    ("classify", "잘못된 분류: category에 없는 값", {
        "category": "택배", "answerable": True, "missing_info": [], "safety_risk": False,
    }),
    ("score", "잘못된 스코어: score 범위 밖 (1~5여야 함)", {
        "reasoning": "고액 주문의 지연이라 우선순위가 높다.",
        "score": 7, "priority_label": "상",
    }),
    ("extract", "잘못된 추출: 주문 번호 형식 틀림 (ORD-0000 형식이어야 함)", {
        "order_id": "1002", "product": "스마트워치", "issue_summary": "배송 지연",
    }),
]

# 스키마로는 잡히지 않는 순서 위반 예시. 스키마는 통과시키지만 순서 검사에서 거부돼야 한다.
ORDER_VIOLATION_SAMPLE = {
    "score": 5,
    "reasoning": "예정일보다 8일 지연된 고액 주문이다.",
    "priority_label": "상",
}


def load_schema(name: str) -> dict:
    path = config.SCHEMAS_DIR / f"{name}.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def schema_errors(schema_name: str, data: dict) -> list[str]:
    validator = Draft202012Validator(load_schema(schema_name))
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    result = []
    for e in errors:
        where = "/".join(str(p) for p in e.absolute_path) or "(최상위)"
        result.append(f"{where}: {e.message}")
    return result


def order_errors(schema_name: str, data: dict) -> list[str]:
    if schema_name != "score":
        return []
    keys_in_data = [k for k in data if k in SCORE_KEY_ORDER]
    expected = [k for k in SCORE_KEY_ORDER if k in data]
    if keys_in_data != expected:
        return [f"항목 순서가 틀려요: {keys_in_data} (기대: {expected})"]
    return []


def main() -> int:
    print("== 정상 샘플: 통과해야 함 ==")
    valid_ok = 0
    for schema_name, label, data in VALID_SAMPLES:
        problems = schema_errors(schema_name, data) + order_errors(schema_name, data)
        if problems:
            print(f"[거부됨 - 잘못됨] {label} ({schema_name})")
            for p in problems:
                print(f"    - {p}")
        else:
            valid_ok += 1
            print(f"[통과] {label} ({schema_name})")

    print()
    print("== 잘못된 샘플: 거부해야 함 ==")
    invalid_ok = 0
    for schema_name, label, data in INVALID_SAMPLES:
        problems = schema_errors(schema_name, data) + order_errors(schema_name, data)
        if problems:
            invalid_ok += 1
            print(f"[거부됨 - 기대대로] {label} ({schema_name})")
            for p in problems:
                print(f"    - {p}")
        else:
            print(f"[통과해 버림 - 문제] {label} ({schema_name})")

    print()
    print("== 항목 순서 검사 (reasoning이 score보다 앞에 와야 함) ==")
    score_props = list(load_schema("score")["properties"])
    schema_order_ok = score_props.index("reasoning") < score_props.index("score")
    print(f"스키마에 적힌 순서: {score_props} -> {'OK' if schema_order_ok else 'FAIL'}")
    schema_only = schema_errors("score", ORDER_VIOLATION_SAMPLE)
    order_only = order_errors("score", ORDER_VIOLATION_SAMPLE)
    print(f"순서 위반 샘플 (score가 먼저): 스키마 검사 {'통과' if not schema_only else '거부'}, "
          f"순서 검사 {'거부됨 - 기대대로' if order_only else '통과해 버림 - 문제'}")
    for p in order_only:
        print(f"    - {p}")
    order_ok = schema_order_ok and bool(order_only) and not schema_only

    print()
    print(f"정상 샘플 {valid_ok}/{len(VALID_SAMPLES)} 통과, "
          f"잘못된 샘플 {invalid_ok}/{len(INVALID_SAMPLES)} 거부됨")
    all_ok = valid_ok == len(VALID_SAMPLES) and invalid_ok == len(INVALID_SAMPLES) and order_ok
    print("OK: 스키마 검사 통과" if all_ok else "FAIL: 스키마 검사 실패")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
