"""체이닝: 분류 → 추출 → 주문 조회 → 스코어를 하나로 묶는다.

사용법:
    python -m src.pipeline --id Q002 --id Q011 --id Q013

규칙:
- 어느 단계에서든 정보가 부족하면 그 뒤 단계를 호출하지 않고 멈춘다.
  멈춘 단계, 이유, missing_info를 결과에 남긴다.
- 리뷰형 글(type이 '리뷰')은 LABELING_GUIDE.md 기준에 따라 주문번호가 없어도, 칭찬만 있어도 멈추지 않고
  내용만으로 스코어링까지 간다. 문의형 글의 규칙(주문이 필요한 카테고리에서 주문번호 없으면 정보 부족)은 그대로다.
- 안전 위험이 의심되는 글(분류 결과 safety_risk=true)은 문의형이어도 주문번호가 없다고 멈추지 않고 우선 접수한다.
  주문번호는 missing_info로 표시만 하고, 우선순위는 상으로 맞춘다. (LABELING_GUIDE.md v2)
  모델이 상보다 낮게 매기면 상으로 올리고, 원래 값은 raw_priority_label에 남긴다.
- 스키마 검사 실패나 환각 의심은 '오류'로 멈춘다 (정보 부족과 구분).
- AI 호출이 있는 단계(분류, 추출, 스코어)와 코드만 쓰는 단계(주문 조회)를 따로 기록한다.
"""
import argparse
import json
import re
import sys
import time

import anthropic
from dotenv import load_dotenv

from src import config
from src.classify import classify_one
from src.extract import extract_one
from src.merged import CLS_KEYS, EXT_KEYS, merged_one
from src.intake import load_inquiry
from src.llm import API_ERRORS, make_client
from src.date_resolve import resolve as resolve_date
from src.order_lookup import canonical_product, find_by_product_date, lookup_order
from src.schema_store import load_stage_schemas
from src.score import order_info_text, score_call

# 이 카테고리는 주문 확인이 필요하므로 주문번호가 없으면 추출 단계에서 멈춘다.
NEEDS_ORDER = {"배송", "품질", "환불·교환"}

# 글에 주문번호를 말하려던 흔적이 있는지(ORD 표기, '주문번호', '주문 1234'). 흔적이 있는데 읽을 수 없으면 정보 부족으로 계속 멈춘다.
ORDER_HINT = re.compile(r"(?<![A-Za-z])ord(?![A-Za-z])|주문\s*번호|주문\s*\d", re.I)

# 고도화 A-0 (eval/IMPROVE_DESIGN.md 5-1, 2026-11-27): 실험 변수 EXP_VARIANT에 'A0_route_only'가 있을 때만 켠다(기본은 꺼짐).
# 분류가 '주문번호만 부족'이라고 한 글을 분류에서 멈추지 않고 추출까지 보낸다. 상품명+구매일 검색은 없다(A에서 붙일 자리).
# 추출도 주문번호를 못 찾으면 지금처럼 정보 부족(부족한 정보: 주문번호)으로 멈춘다. 바뀌는 것은 멈춘 단계(분류→추출)와 호출 수뿐이어야 한다.
A0_VARIANT = "A0_route_only"
A0_STOP_REASON = "A-0: 주문번호만 부족해 추출 뒤 판단, 추출에서도 주문번호 없음"


def a0_enabled() -> bool:
    """A-0 구조(주문번호만 부족 → 추출 뒤 판단). A를 켜면 A-0 구조도 함께 켜진다(설계안 5장: A = A-0 + 조회)."""
    tokens = {t.strip() for t in config.VARIANT.split(",") if t.strip()}
    return A0_VARIANT in tokens or A_VARIANT in tokens


# 고도화 A (설계안 2장, 2026-11-27): 변수 'A_product_date'일 때만. A-0으로 추출까지 온 글에 주문번호가 없으면
# 추출이 옮긴 상품명 + 구매일 표현(purchase_date_text)을 코드가 날짜로 바꾸고(src/date_resolve) 장부에서 찾는다.
# 후보 1건이면 그 주문으로 진행(주문 추정, 고객 확인 필요), 0건·2건 이상·못 읽음이면 정보 부족(부족한 정보: 주문번호).
A_VARIANT = "A_product_date"
A_SOURCE = "상품명+구매일"


def a_enabled() -> bool:
    return A_VARIANT in {t.strip() for t in config.VARIANT.split(",") if t.strip()}


class Stop(Exception):
    """파이프라인을 여기서 멈춘다는 신호. kind는 'insufficient'(정보 부족) 또는 'error'(오류)."""

    def __init__(self, stage: str, reason: str, missing_info: list[str], kind: str):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason
        self.missing_info = missing_info
        self.kind = kind


def _ai_step(name: str, call: dict) -> dict:
    return {
        "name": name,
        "kind": "AI",
        "called": True,
        "stop_reason": call["stop_reason"],
        "input_tokens": call["input_tokens"],
        "output_tokens": call["output_tokens"],
        "cache_creation_input_tokens": call["cache_creation_input_tokens"],
        "cache_read_input_tokens": call["cache_read_input_tokens"],
        "seconds": call["seconds"],
    }


def run_pipeline(client: anthropic.Anthropic, inquiry: dict, schemas: dict) -> dict:
    steps: list[dict] = []
    record = {
        "inquiry_id": inquiry["inquiry_id"],
        "inquiry_text": inquiry["text"],
        "steps": steps,
        "status": "ok",
        "stopped_at": None,
        "reason": None,
        "missing_info": [],
        "notes": [],
        "safety_risk": False,
        "result": None,
    }

    try:
        # 1) 분류
        merged = None
        if config.MERGED_CALL:
            # 실험 ⑦: 분류와 추출을 한 번의 호출로 한다. 분류 부분은 아래에서 예전과 똑같이 검사한다.
            merged = merged_one(client, inquiry, *schemas["merged"])
            cls = {**merged, "parsed": ({k: merged["parsed"][k] for k in CLS_KEYS} if merged["parsed"] and all(k in merged["parsed"] for k in CLS_KEYS) else None)}
        else:
            cls_full, cls_api = schemas["classify"]
            cls = classify_one(client, inquiry, cls_full, cls_api)
        steps.append({**_ai_step("분류", cls), "result": cls["parsed"]})
        if cls["schema_problems"] or cls["parsed"] is None:
            raise Stop("분류", "스키마 검사 실패", [], "error")
        # 주문번호가 없어도 멈추지 않는 글: 리뷰형, 안전 위험이 의심되는 글 (LABELING_GUIDE.md v2)
        # 주문번호 말고 다른 정보도 부족하다고 하면 그때는 멈춘다.
        is_review = inquiry.get("type") == "리뷰"
        safety_risk = bool(cls["parsed"].get("safety_risk"))
        record["safety_risk"] = safety_risk
        skip_order_check = is_review or safety_risk
        a0_routed = False
        if cls["parsed"]["answerable"] is False:
            missing = cls["parsed"]["missing_info"]
            remaining = [m for m in missing if "주문번호" not in m] if skip_order_check else missing
            if remaining and a0_enabled() and not skip_order_check and all("주문번호" in m for m in missing):
                a0_routed = True  # A-0: 주문번호만 부족 → 분류에서 멈추지 않고 추출 뒤 판단
                record["notes"].append("A-0: 분류가 주문번호만 부족하다고 해 추출까지 보냄")
            elif remaining:
                raise Stop("분류", "답변 불가 (정보 부족)", remaining, "insufficient")
        category = cls["parsed"]["category"]

        # 2) 추출
        if merged is not None:
            ext = {"parsed": {k: merged["parsed"][k] for k in EXT_KEYS}, "schema_problems": [], "hallucination_flags": merged["hallucination_flags"]}
            # 합친 호출에 이미 들어 있는 단계: AI 호출 수에 다시 세지 않도록 kind를 '합침'으로 둔다.
            steps.append({"name": "추출", "kind": "합침", "called": True, "stop_reason": "합친 호출에 포함", "input_tokens": 0,
                          "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "seconds": 0.0,
                          "result": ext["parsed"]})
        else:
            ext_full, ext_api = schemas["extract"]
            ext = extract_one(client, inquiry, ext_full, ext_api)
            steps.append({**_ai_step("추출", ext), "result": ext["parsed"]})
        if ext["schema_problems"] or ext["parsed"] is None:
            raise Stop("추출", "스키마 검사 실패", [], "error")
        if ext["hallucination_flags"]:
            raise Stop("추출", "환각 의심: " + "; ".join(ext["hallucination_flags"]), [], "error")
        ext_p = ext["parsed"]
        order_id = ext_p["order_id"]
        order_source = "추출" if order_id else None
        if a0_routed and order_id is None and a_enabled():  # A: 상품명+구매일로 장부 검색 (코드)
            product_name = canonical_product(ext_p.get("product"))
            date_text = ext_p.get("purchase_date_text")
            resolved = resolve_date(date_text)
            candidates = find_by_product_date(product_name, resolved.isoformat()) if product_name and resolved else []
            record["order_search"] = {"product": product_name, "purchase_date_text": date_text,
                                      "purchase_date": resolved.isoformat() if resolved else None, "candidates": candidates}
            if not product_name:
                raise Stop("추출", "A: 상품명을 읽을 수 없음", ["주문번호"], "insufficient")
            if resolved is None:
                raise Stop("추출", "A: 구매일을 읽을 수 없음", ["주문번호"], "insufficient")
            if len(candidates) != 1:
                raise Stop("추출", f"A: 상품명+구매일로 찾은 주문 {len(candidates)}건", ["주문번호"], "insufficient")
            order_id, order_source = candidates[0], A_SOURCE
            record["notes"].append(f"주문 추정(상품명+구매일 {resolved.isoformat()} → {order_id}), 고객 확인 필요")
        if a0_routed and order_id is None:  # A-0: 검색 기능이 없으니 지금처럼 정보 부족으로 멈춘다 (A에서는 위에서 상품명+구매일로 찾음)
            raise Stop("추출", A0_STOP_REASON, ["주문번호"], "insufficient")
        record["order_source"] = order_source
        # 리뷰형 글과 안전 위험 글은 주문번호가 없어도 멈추지 않는다.
        # 리뷰형은 문제 내용이 없어도(칭찬만 있어도) 멈추지 않는다. (LABELING_GUIDE.md v2)
        # 정보·절차 문의(주문 확인이 필요 없는 문의)는 주문번호·문제 내용이 없어도 정상 처리한다. (LABELING_GUIDE.md v2 '답변 가능 여부')
        # 조건: 분류가 답변 가능이라 했고, 주문번호가 없고, 글에 주문번호를 말하려던 흔적도 없을 때. 흔적이 있으면 예전처럼 멈춘다.
        info_pass = (config.PASS_INFO_INQUIRIES and cls["parsed"]["answerable"] is True and order_id is None
                     and not ORDER_HINT.search(inquiry["text"]))
        would_stop = ((not skip_order_check and category in NEEDS_ORDER and order_id is None)
                      or (not is_review and ext_p["issue_summary"] is None))
        if info_pass and would_stop:
            record["notes"].append("정보·절차 문의: 주문번호·문제 내용 없이 정상 처리")
        # ①-b: 주문번호가 있어도 정보·절차 문의(답변 가능, 카테고리가 주문 확인이 필요 없는 상품설명·기타)면 문제 내용 없이 통과
        info_pass_b = (config.PASS_INFO_INQUIRIES and config.PASS_INFO_WITH_ORDER and cls["parsed"]["answerable"] is True
                       and order_id is not None and category not in NEEDS_ORDER)
        if info_pass_b and not is_review and ext_p["issue_summary"] is None:
            record["notes"].append("정보·절차 문의: 문제 내용 없이 정상 처리 (주문번호 있음)")
        if not info_pass and not skip_order_check and category in NEEDS_ORDER and order_id is None:
            raise Stop("추출", f"{category} 문의인데 주문번호가 없음", ["주문번호"], "insufficient")
        if not info_pass and not info_pass_b and not is_review and ext_p["issue_summary"] is None:
            raise Stop("추출", "문제 내용을 알 수 없음", ["문제 내용"], "insufficient")
        if safety_risk and order_id is None:
            # 안전 위험 우선 접수: 멈추지 않고, 주문번호는 부족한 정보로 표시만 한다.
            record["missing_info"] = ["주문번호"]
            record["notes"].append("안전 위험 의심: 주문번호 없이 우선 접수 (주문번호 확인 필요)")

        # 3) 주문 조회 (코드, AI 호출 없음)
        order = None
        if order_id:
            started = time.perf_counter()
            order = lookup_order(order_id)
            steps.append({
                "name": "주문 조회", "kind": "코드", "called": True,
                "seconds": time.perf_counter() - started,
                "result": order["result"],
                "order_id": order_id,  # 실제로 조회·사용한 주문번호와 찾은 방법 (설계안 4-5-1, A 구현 때 추가)
                "order_source": order_source,
            })
            if order["result"] == "NOT_FOUND":
                raise Stop("주문 조회", f"주문번호 {order_id}가 주문 목록에 없음",
                           ["확인 가능한 주문번호"], "insufficient")
        else:
            steps.append({"name": "주문 조회", "kind": "코드", "called": False,
                          "note": "주문번호 없음 → 조회 안 함"})

        # 4) 스코어
        chain = {
            "category": category,
            "order_id": order_id or "없음",
            "product": ext_p["product"] or "없음",
            "issue": ext_p["issue_summary"] or ("없음 (칭찬 위주 리뷰)" if is_review else "없음"),
            "order_info": order_info_text(order),
        }
        sc_full, sc_api = schemas["score"]
        sc = score_call(client, inquiry, chain, sc_full, sc_api)
        steps.append({**_ai_step("스코어", sc), "result": sc["parsed"]})
        if sc["problems"]:
            raise Stop("스코어", "스키마/순서 검사 실패: " + "; ".join(sc["problems"]), [], "error")
        raw_label = sc["parsed"]["priority_label"]
        raw_score = sc["parsed"]["score"]
        final_label, final_score, override = raw_label, raw_score, None
        if safety_risk and raw_label != "상":
            # 안전 위험은 금액과 상관없이 상 (LABELING_GUIDE.md v2). 모델이 낮게 매기면 상으로 올린다.
            final_label, final_score = "상", max(raw_score, 4)
            override = f"안전 위험 우선 접수: {raw_label}({raw_score}점) → 상({final_score}점)"
        record["result"] = {
            "reasoning": sc["parsed"].get("reasoning", ""),
            "score": final_score,
            "priority_label": final_label,
            "raw_score": raw_score,
            "raw_priority_label": raw_label,
            "override": override,
            "safety_risk": safety_risk,
            "guide_hits": sc["guide_hits"],
        }

    except Stop as s:
        record["status"] = "insufficient_info" if s.kind == "insufficient" else "error"
        record["stopped_at"] = s.stage
        record["reason"] = s.reason
        record["missing_info"] = s.missing_info

    # 호출되지 않은 단계도 표시하려고 전체 목록을 맞춘다.
    called_names = {s["name"] for s in steps}
    for name in ["분류", "추출", "주문 조회", "스코어"]:
        if name not in called_names:
            steps.append({"name": name, "kind": "AI" if name != "주문 조회" else "코드",
                          "called": False, "note": "앞 단계에서 멈춰 호출 안 함"})
    order_map = {"분류": 0, "추출": 1, "주문 조회": 2, "스코어": 3}
    steps.sort(key=lambda s: order_map[s["name"]])

    ai_calls = [s for s in steps if s["kind"] == "AI" and s["called"]]
    record["totals"] = {
        "ai_calls": len(ai_calls),
        "input_tokens": sum(s["input_tokens"] for s in ai_calls),
        "output_tokens": sum(s["output_tokens"] for s in ai_calls),
        "cache_creation_input_tokens": sum(s["cache_creation_input_tokens"] for s in ai_calls),
        "cache_read_input_tokens": sum(s["cache_read_input_tokens"] for s in ai_calls),
        "seconds": sum(s["seconds"] for s in ai_calls),
    }
    return record


def print_record(rec: dict) -> None:
    print("=" * 70)
    print(f"문의 {rec['inquiry_id']}")
    print("=" * 70)
    print(f"원문: {rec['inquiry_text']}")
    print()
    print("[단계별 호출]")
    for i, s in enumerate(rec["steps"], 1):
        if not s["called"]:
            print(f"  {i}. {s['name']:<6} [{s['kind']}] 호출 안 함 - {s['note']}")
            continue
        if s["kind"] == "코드":
            print(f"  {i}. {s['name']:<6} [코드] 호출함 - 결과: {s['result']} / 응답 시간 {s['seconds']:.4f}초 (AI 호출 없음)")
            continue
        print(f"  {i}. {s['name']:<6} [AI] 호출함 - stop_reason={s['stop_reason']}")
        print(f"       토큰: 입력 {s['input_tokens']} / 출력 {s['output_tokens']} / "
              f"캐시 쓰기 {s['cache_creation_input_tokens']} / 캐시 읽기 {s['cache_read_input_tokens']}")
        print(f"       응답 시간: {s['seconds']:.2f}초")
        print(f"       결과: {json.dumps(s['result'], ensure_ascii=False)}")
    print()

    if rec["status"] == "ok":
        r = rec["result"]
        print(f"[최종 상태] ok - 점수 {r['score']}점 ({r['priority_label']})")
        print(f"  reasoning: {r['reasoning']}")
        print(f"  LABELING_GUIDE 언급: {', '.join(r['guide_hits']) if r['guide_hits'] else '없음'}")
        if r.get("override"):
            print(f"  보정: {r['override']}")
        for note in rec.get("notes", []):
            print(f"  참고: {note}")
        if rec["missing_info"]:
            print(f"  부족한 정보(표시만): {rec['missing_info']}")
    else:
        print(f"[최종 상태] {rec['status']} - 멈춘 단계: {rec['stopped_at']}")
        print(f"  이유: {rec['reason']}")
        print(f"  missing_info: {rec['missing_info']}")
    print()

    t = rec["totals"]
    print(f"[총합] AI 호출 {t['ai_calls']}회 | 입력 {t['input_tokens']} / 출력 {t['output_tokens']} / "
          f"캐시 쓰기 {t['cache_creation_input_tokens']} / 캐시 읽기 {t['cache_read_input_tokens']}")
    print(f"       총 응답 시간(AI 호출 합계): {t['seconds']:.2f}초")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="분류→추출→주문조회→스코어 체이닝")
    parser.add_argument("--id", action="append", required=True, help="문의 번호 (여러 번 쓸 수 있음)")
    args = parser.parse_args()

    load_dotenv(config.ROOT / ".env")
    schemas = load_stage_schemas()
    client = make_client()

    all_ok = True
    for inquiry_id in args.id:
        inquiry = load_inquiry(inquiry_id)
        if inquiry is None:
            print(f"없음: {inquiry_id}")
            all_ok = False
            continue
        try:
            rec = run_pipeline(client, inquiry, schemas)
        except API_ERRORS as e:
            print(f"API 오류 ({inquiry_id}): {e}")
            all_ok = False
            continue
        print_record(rec)
        if rec["status"] == "error":
            all_ok = False

    print("OK: 모든 문의가 정상 종료 또는 정보 부족으로 정리됨" if all_ok else "FAIL: 오류로 멈춘 문의 있음")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
