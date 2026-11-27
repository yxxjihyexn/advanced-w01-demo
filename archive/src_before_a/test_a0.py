"""A-0(주문번호만 부족하면 추출 뒤 판단) 단위 검사. 모델을 부르지 않는다 (분류·추출·스코어 호출을 가짜 응답으로 바꿔 끼움).

사용법:
    python -m src.test_a0
"""
import sys

from src import config
from src import pipeline as pl

CALL = {"stop_reason": "end_turn", "input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0, "seconds": 0.0}


def fake(cls: dict, ext: dict):
    calls = []

    def classify_one(client, inquiry, *a):
        calls.append("분류")
        return {**CALL, "parsed": cls, "schema_problems": []}

    def extract_one(client, inquiry, *a):
        calls.append("추출")
        return {**CALL, "parsed": ext, "schema_problems": [], "hallucination_flags": []}

    def score_call(client, inquiry, chain, *a):
        calls.append("스코어")
        return {**CALL, "parsed": {"priority_label": "중", "score": 3, "reasoning": "-"}, "problems": [], "guide_hits": []}

    pl.classify_one, pl.extract_one, pl.score_call = classify_one, extract_one, score_call
    return calls


def run(variant: str, cls: dict, ext: dict, typ: str = "문의") -> tuple[dict, list[str]]:
    config.VARIANT = variant
    calls = fake(cls, ext)
    schemas = {"classify": ({}, {}), "extract": ({}, {}), "score": ({}, {})}
    rec = pl.run_pipeline(None, {"inquiry_id": "T", "type": typ, "text": "테스트 문장"}, schemas)
    return rec, calls


def C(answerable, missing, cat="배송", safety=False):
    return {"category": cat, "answerable": answerable, "missing_info": missing, "safety_risk": safety}


def E(order=None, issue="늦음"):
    return {"order_id": order, "product": "보조배터리", "issue_summary": issue}


CASES = [
    # (설명, 변수, 분류, 추출, 기대 상태, 기대 멈춘 단계, 기대 호출)
    ("꺼짐: 주문번호만 부족 → 분류에서 멈춤", "", C(False, ["주문번호"]), E(), "insufficient_info", "분류", ["분류"]),
    ("켜짐: 주문번호만 부족 + 추출도 번호 없음 → 추출에서 멈춤(부족한 정보 주문번호)", "A0_route_only", C(False, ["주문번호"]), E(),
     "insufficient_info", "추출", ["분류", "추출"]),
    ("켜짐: 주문번호 + 다른 정보 부족 → 지금처럼 분류에서 멈춤", "A0_route_only", C(False, ["주문번호", "문제 내용"]), E(),
     "insufficient_info", "분류", ["분류"]),
    ("켜짐: 다른 정보만 부족 → 분류에서 멈춤", "A0_route_only", C(False, ["문제 내용"]), E(), "insufficient_info", "분류", ["분류"]),
    ("켜짐: 주문번호만 부족인데 추출이 장부에 있는 번호를 찾음 → 조회·스코어까지(정상)", "A0_route_only", C(False, ["주문번호"]),
     E("ORD-1180"), "ok", None, ["분류", "추출", "스코어"]),
    ("켜짐: 주문번호만 부족인데 추출이 장부에 없는 번호 → 주문 조회에서 멈춤", "A0_route_only", C(False, ["주문번호"]),
     E("ORD-9999"), "insufficient_info", "주문 조회", ["분류", "추출"]),
    ("켜짐: 상품설명 카테고리라도 주문번호만 부족이면 추출 뒤 번호 없으면 멈춤(정보 문의 통과로 새지 않음)", "A0_route_only",
     C(False, ["주문번호"], cat="상품설명"), E(), "insufficient_info", "추출", ["분류", "추출"]),
    ("켜짐: 답변 가능 글은 A-0과 무관(지금과 같음)", "A0_route_only", C(True, []), E("ORD-1180"), "ok", None, ["분류", "추출", "스코어"]),
    ("켜짐: 안전 위험 글은 지금처럼 주문번호 없이 우선 접수", "A0_route_only", C(False, ["주문번호"], cat="품질", safety=True), E(),
     "ok", None, ["분류", "추출", "스코어"]),
    ("꺼짐: 안전 위험 글 (비교용, 위와 같아야 함)", "", C(False, ["주문번호"], cat="품질", safety=True), E(), "ok", None,
     ["분류", "추출", "스코어"]),
]


def main() -> int:
    saved = (config.VARIANT, pl.classify_one, pl.extract_one, pl.score_call)
    fails = 0
    try:
        for desc, variant, cls, ext, status, stage, calls_expected in CASES:
            rec, calls = run(variant, cls, ext)
            ok = rec["status"] == status and rec["stopped_at"] == stage and calls == calls_expected
            if stage == "추출" and variant:
                ok = ok and rec["missing_info"] == ["주문번호"] and rec["reason"] == pl.A0_STOP_REASON
            if ok and rec["totals"]["ai_calls"] != len(calls):
                ok = False
            fails += not ok
            print(f"{'OK ' if ok else 'FAIL'} {desc}: 상태 {rec['status']}, 멈춘 단계 {rec['stopped_at']}, 호출 {calls}")
    finally:
        config.VARIANT, pl.classify_one, pl.extract_one, pl.score_call = saved
    print(f"\n{len(CASES) - fails}/{len(CASES)} 통과" + ("" if not fails else f", 실패 {fails}"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
