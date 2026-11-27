"""평가 지표 계산 (1단계: 격리 분류 모드, 종단 모드).

API 호출은 하지 않는다. 카드(정답)와 실행 결과를 받아 건별로 채점하고, 집계해서 지표를 만든다.
정답 카드의 키는 src/validate_cards.load_cards가 돌려주는 것과 같다.
"""
import math
import re
import statistics
from collections import Counter

from src import config
from src.validate_cards import PRODUCT_ALIASES

PRIO_NUM = {"상": 3, "중": 2, "하": 1}

# 비용 계산 단가: Claude Haiku 5.5 공식 가격표로 2026-11-24에 확인함 (프롬프트 10만 토큰 이하 기준)
# 입력 $0.10 / 5분 캐시 쓰기 $0.125 / 캐시 읽기 $0.01 / 출력 $0.50 (100만 토큰당). 10만 토큰을 넘는 요청은 5배라 우리는 해당 없음.
PRICE_INPUT_PER_M = 0.10    # 입력 100만 토큰당 달러
PRICE_OUTPUT_PER_M = 0.50   # 출력 100만 토큰당 달러 (생각 토큰 포함)
# 캐시 쓰기: API 방식은 5분 캐시(입력의 1.25배, $0.125), Claude Code 헤드리스는 1시간 캐시(입력의 2배, $0.20)로 쓴다.
CACHE_WRITE_MULT = 2.0 if config.BACKEND == "cli" else 1.25
CACHE_READ_MULT = 0.10      # 캐시 읽기는 입력 단가의 0.1배 ($0.01)

# 앞으로 계획한 호출 수 (실험 14개 + 기준선 + 최종 후보 + test, 단계별 추정). 비용 재추정에 쓴다.
PLANNED_CALLS = {"classify": 1290, "extract": 330, "score": 955, "other": 165}


def squash(text) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def product_match(gold: str, pred: str | None) -> bool:
    """상품 비교: 줄여 쓴 이름도 맞게 본다. 둘 다 비어 있으면 맞다."""
    if not gold and not pred:
        return True
    if not gold or not pred:
        return False
    p = squash(pred)
    for name in [gold] + PRODUCT_ALIASES.get(gold, []):
        n = squash(name)
        if n in p or p in n:
            return True
    return False


def cost_usd(inp: int, out: int, cache_write: int, cache_read: int) -> float:
    return (inp * PRICE_INPUT_PER_M + out * PRICE_OUTPUT_PER_M
            + cache_write * PRICE_INPUT_PER_M * CACHE_WRITE_MULT
            + cache_read * PRICE_INPUT_PER_M * CACHE_READ_MULT) / 1_000_000


def frac(n: int, d: int) -> str:
    return f"{n}/{d} ({n / d * 100:.1f}%)" if d else f"{n}/{d} (-)"


def ratio(n: int, d: int):
    return n / d if d else None


def percentile(values: list[float], p: float):
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, math.ceil(p / 100 * len(ordered)) - 1)
    return ordered[k]


def _step(rec: dict, name: str):
    for s in rec.get("steps", []):
        if s["name"] == name and s.get("called"):
            return s
    return None


# ------------------------------------------------------------------ 종단 모드 -----
def score_e2e(card: dict, rec: dict) -> dict:
    """카드 한 건의 종단 실행 결과를 정답과 비교해 채점한다."""
    cls_step, ext_step, sc_step = _step(rec, "분류"), _step(rec, "추출"), _step(rec, "스코어")
    cls = cls_step.get("result") if cls_step else None
    ext = ext_step.get("result") if ext_step else None
    result = rec.get("result")
    gold_ok = card["status"] == "ok"
    totals = rec.get("totals", {})

    row = {
        "card_id": card["card_id"], "card_set": card.get("card_set", "v1"), "split": card["split"], "difficulty": card["difficulty"],
        "tag": card["tag"], "tag_name": card["tag_name"], "typ": card["typ"], "text": card["text"],
        "gold_cat": card["cat"], "gold_status": card["status"], "gold_stage": card["stage"],
        "gold_missing": card["missing"], "gold_order": card["order"], "gold_product": card["product"],
        "gold_safety": card["safety"], "gold_prio": card["prio"],
        "pred_status": rec["status"], "pred_stopped_at": rec.get("stopped_at") or "",
        "pred_reason": rec.get("reason") or "", "pred_missing": ";".join(rec.get("missing_info", [])),
        "pred_cat": (cls or {}).get("category", ""),
        "pred_answerable": "" if not cls else str(cls.get("answerable")),
        "pred_safety": "" if not cls else ("Y" if cls.get("safety_risk") else "N"),
        "pred_order": (ext or {}).get("order_id") or "",
        "pred_product": (ext or {}).get("product") or "",
        "pred_prio_final": result["priority_label"] if result else "",
        "pred_prio_raw": result["raw_priority_label"] if result else "",
        "pred_score": result["score"] if result else "",
        "override": (result or {}).get("override") or "",
        "reasoning": result["reasoning"] if result else "",
        "ai_calls": totals.get("ai_calls", 0), "input_tokens": totals.get("input_tokens", 0),
        "output_tokens": totals.get("output_tokens", 0),
        "cache_write": totals.get("cache_creation_input_tokens", 0),
        "cache_read": totals.get("cache_read_input_tokens", 0),
        "seconds_sum": round(totals.get("seconds", 0.0), 3),
        "sec_classify": round(cls_step["seconds"], 3) if cls_step else None,
        "sec_extract": round(ext_step["seconds"], 3) if ext_step else None,
        "sec_score": round(sc_step["seconds"], 3) if sc_step else None,
    }

    # 분류
    row["cat_ok"] = bool(cls) and cls.get("category") == card["cat"]
    gold_safety = card["safety"] == "Y"
    row["safety_ok"] = bool(cls) and bool(cls.get("safety_risk")) == gold_safety
    # 추출 (분류에서 멈춘 건은 추출까지 가지 못하므로 채점하지 않는다)
    row["ext_reached"] = ext is not None
    row["order_ok"] = (row["pred_order"] == card["order"]) if ext is not None else None
    row["product_ok"] = product_match(card["product"], row["pred_product"]) if ext is not None else None
    # 최종 상태
    row["status_ok"] = rec["status"] == card["status"]
    row["miss"] = card["status"] == "insufficient_info" and rec["status"] == "ok"
    row["false_block"] = gold_ok and rec["status"] == "insufficient_info"
    row["pipeline_error"] = rec["status"] == "error"
    if card["status"] == "insufficient_info" and rec["status"] == "insufficient_info":
        pred_stage = "주문 조회" if rec.get("stopped_at") == "주문 조회" else "분류·추출"
        row["stage_ok"] = pred_stage == card["stage"]
    else:
        row["stage_ok"] = None
    # 안전 위험 우선 접수 (정답이 안전 위험이고 주문번호가 없는 글)
    if gold_safety and not card["order"]:
        row["safety_intake_ok"] = rec["status"] == "ok" and "주문번호" in rec.get("missing_info", [])
    else:
        row["safety_intake_ok"] = None
    # 우선순위
    scored = gold_ok and rec["status"] == "ok" and result is not None
    row["scored"] = scored
    if scored:
        g = PRIO_NUM[card["prio"]]
        f, r = PRIO_NUM[row["pred_prio_final"]], PRIO_NUM[row["pred_prio_raw"]]
        row["final_ok"], row["final_w1"] = f == g, abs(f - g) <= 1
        row["raw_ok"], row["raw_w1"] = r == g, abs(r - g) <= 1
        row["final_severe"] = g == 3 and f == 1  # 상인데 하로 낮게 매김
        row["raw_severe"] = g == 3 and r == 1
    else:
        row["final_ok"] = row["final_w1"] = row["raw_ok"] = row["raw_w1"] = None
        row["final_severe"] = row["raw_severe"] = None
    # 오류 종류
    reason = rec.get("reason") or ""
    row["schema_violation"] = rec["status"] == "error" and "스키마" in reason
    row["hallucination"] = rec["status"] == "error" and reason.startswith("환각 의심")
    row["api_error"] = rec.get("stopped_at") == "API 호출"
    row["wrong"] = wrong_items_e2e(row)
    imp = imp_fields_e2e(card, rec, row)  # 판정용 카드(card_set imp)일 때만 새 칸을 덧붙인다. 위의 칸·wrong은 그대로
    if imp is not None:
        row.update(imp)
    return row


# ------------------------------------------------- 판정용 카드(imp) 새 칸 (2026-11-27, 설계안 4-5-1 (3)) -----
def imp_fields_e2e(card: dict, rec: dict, row: dict) -> dict | None:
    """판정용 카드에만 붙는 칸. 그 밖의 카드는 None (기존 결과 불변).

    pred_final_order: 파이프라인이 최종으로 쓴 주문. 지금 기록의 '주문 조회' 단계에는 FOUND/NOT_FOUND만 남으므로
    A 구현 전에는 '추출한 번호이고 조회 결과 FOUND'를 최종 주문으로 읽는다(src/pipeline.py 주문 조회 단계).
    """
    from src.imp_extra import extra_for
    extra = extra_for(card)
    if extra is None:
        return None
    lookup = next((s for s in rec.get("steps", []) if s["name"] == "주문 조회" and s.get("called")), None)
    found = lookup is not None and lookup.get("result") == "FOUND"
    # A 구현 후에는 파이프라인이 '주문 조회' 단계에 실제로 쓴 주문번호·찾은 방법을 남긴다. 없으면(이전 기록) 추출 번호로 읽는다.
    pred_final = ((lookup.get("order_id") or row["pred_order"]) if found else "")
    source = (lookup.get("order_source") or "추출") if found else ""
    gold_text = "" if extra["text_order"] == "null" else extra["text_order"]
    gold_ok = card["status"] == "ok"
    ext_step = _step(rec, "추출")
    date_fields = imp_date_fields(extra, ((ext_step or {}).get("result") or {}) if ext_step else None)
    return {
        **date_fields,
        "imp_role": extra["role"],
        "gold_text_order": gold_text,
        "pred_final_order": pred_final,
        "order_source": source,
        # 추출 정답(글에 적힌 번호) 기준. 분류에서 멈춰 추출까지 가지 못한 건은 채점하지 않는다(기존 order_ok와 같은 방식)
        "order_text_ok": (row["pred_order"] == gold_text) if row["ext_reached"] else None,
        # 주문까지 맞음: 최종 상태가 맞고, 정답이 정상이면 최종 주문 = 정답 주문
        "final_order_ok": row["status_ok"] and (pred_final == card["order"] if gold_ok else True),
        # 잘못 특정: 최종 상태가 정상인데 (정답이 정보 부족이거나 최종 주문 != 정답 주문)
        "wrong_order": rec["status"] == "ok" and (not gold_ok or pred_final != card["order"]),
        # 잘못 특정의 종류 (정의는 그대로, 보고용 표시만: 사용자 결정 2026-11-27) (a) 다른 주문을 붙임 (b) 주문 없이 정상 통과
        "wrong_order_kind": ("" if not (rec["status"] == "ok" and (not gold_ok or pred_final != card["order"]))
                             else "(a) 다른 주문" if pred_final else "(b) 주문 없이 통과"),
        # 경계 잘못 잡음 (B 경계 카드만): 추출한 번호가 추출 정답과 다르고 비어 있지 않음
        "boundary_wrong": (row["ext_reached"] and row["pred_order"] != gold_text and row["pred_order"] != "")
        if extra["role"] == "B경계" else None,
    }


def imp_date_fields(extra: dict, ext_result: dict | None) -> dict:
    """A 판정 카드의 구매일 표현 채점 (설계안 4-5-1 (4)). 추출 결과에 purchase_date_text 칸이 있을 때만(= A를 켠 실행).
    맞음 = 옮긴 표현을 코드로 바꾼 날짜가 구매일 정답과 같음(구매일 정답이 없는 I10은 날짜가 나오지 않아야 맞음)."""
    if extra["role"] != "A판정" or ext_result is None or "purchase_date_text" not in ext_result:
        return {}
    from src.date_resolve import resolve
    text = ext_result.get("purchase_date_text") or ""
    d = resolve(text)
    got = d.isoformat() if d else ""
    return {"pred_date_text": text, "pred_purchase_date": got, "gold_purchase_date": extra["purchase_date"],
            "date_text_ok": got == extra["purchase_date"]}


IMP_ROLE_KEYS = {"A판정": "a", "B개선": "b_improve", "B대조": "b_control", "B경계": "b_boundary", "B보완근거": "b_w2", "B확인": "b_check"}


def summarize_imp_e2e(rows: list[dict]) -> tuple[dict, list[tuple[str, str, str]]]:
    """판정용 카드 줄만 받아 역할별 '주문까지 맞음'·'추출 정답 기준 주문번호'·'잘못 특정'·'경계 잘못 잡음'을 센다."""
    from src.imp_extra import ROLE_LABEL, ROLE_ORDER
    sec = "판정용 지표"
    numbers: dict = {}
    lines = [(sec, "참고", "기존 '주문 ID 추출 정확도'는 A 정상 카드(I01~I04)를 틀렸다고 세므로 판정에 쓰지 않음. 판정은 아래 지표로 한다")]
    for role in ROLE_ORDER:
        rs = [r for r in rows if r["imp_role"] == role]
        if not rs:
            continue
        key = IMP_ROLE_KEYS[role]
        reached = [r for r in rs if r["order_text_ok"] is not None]
        fo = sum(1 for r in rs if r["final_order_ok"])
        to = sum(1 for r in reached if r["order_text_ok"])
        wo = sum(1 for r in rs if r["wrong_order"])
        wa = sum(1 for r in rs if r["wrong_order_kind"].startswith("(a)"))
        numbers.update({f"imp_{key}_n": len(rs), f"imp_{key}_final_order_ok": fo, f"imp_{key}_order_text_ok": to,
                        f"imp_{key}_ext_reached": len(reached), f"imp_{key}_wrong_order": wo,
                        f"imp_{key}_wrong_order_a": wa, f"imp_{key}_wrong_order_b": wo - wa})
        value = (f"주문까지 맞음 {frac(fo, len(rs))} / 추출 정답 기준 주문번호 {frac(to, len(reached))} (추출까지 간 건) / "
                 f"잘못 특정 {wo}건 ((a) 다른 주문 {wa} / (b) 주문 없이 통과 {wo - wa})")
        if role == "B경계":
            bw = sum(1 for r in rs if r["boundary_wrong"])
            numbers[f"imp_{key}_boundary_wrong"] = bw
            value += f" / 경계 잘못 잡음 {bw}건"
        lines.append((sec, ROLE_LABEL[role], value))
    dated = [r for r in rows if "date_text_ok" in r]
    if dated:
        k = sum(1 for r in dated if r["date_text_ok"])
        numbers["imp_a_date_text_ok"] = k
        lines.append((sec, "A 판정 - 구매일 표현 (코드로 바꾼 날짜 = 구매일 정답, 추출까지 간 건)", frac(k, len(dated))))
        src_a = sum(1 for r in rows if r["order_source"] == "상품명+구매일")
        numbers["imp_order_by_product_date"] = src_a
        lines.append((sec, "상품명+구매일로 찾은 주문을 쓴 카드", f"{src_a}건"))
    judged = [r for r in rows if r["imp_role"] not in ("B보완근거", "B확인")]
    numbers["imp_wrong_order_judged"] = sum(1 for r in judged if r["wrong_order"])
    numbers["imp_wrong_order_all"] = sum(1 for r in rows if r["wrong_order"])
    kinds = lambda rs: (sum(1 for r in rs if r["wrong_order_kind"].startswith("(a)")),  # noqa: E731
                        sum(1 for r in rs if r["wrong_order_kind"].startswith("(b)")))
    (ja, jb), (aa, ab) = kinds(judged), kinds(rows)
    lines.append((sec, "잘못 특정 합계 (판정 대상 / 전체)", f"{numbers['imp_wrong_order_judged']}건 / {numbers['imp_wrong_order_all']}건 "
                  f"(판정 대상: (a) 다른 주문 {ja}, (b) 주문 없이 통과 {jb} / 전체: (a) {aa}, (b) {ab})"))
    return numbers, lines


def wrong_items_e2e(row: dict) -> list[str]:
    wrong = []
    if row["api_error"]:
        return ["API 오류"]
    if not row["cat_ok"]:
        wrong.append("카테고리")
    if not row["safety_ok"]:
        wrong.append("안전 위험 판정")
    if row["ext_reached"] and row["order_ok"] is False:
        wrong.append("주문번호 추출")
    if row["ext_reached"] and row["product_ok"] is False:
        wrong.append("상품 추출")
    if not row["status_ok"]:
        wrong.append("최종 상태")
    if row["stage_ok"] is False:
        wrong.append("멈춘 단계")
    if row["safety_intake_ok"] is False:
        wrong.append("안전 위험 우선 접수")
    if row["gold_status"] == "ok" and row["pred_status"] == "ok" and row["final_ok"] is False:
        wrong.append("우선순위(최종)")
    if row["schema_violation"]:
        wrong.append("스키마 위반")
    if row["hallucination"]:
        wrong.append("환각 주문번호")
    return wrong


def _timing(rows: list[dict], key: str) -> dict:
    values = [r[key] for r in rows if r.get(key) is not None]
    return {"n": len(values), "avg": statistics.mean(values) if values else None,
            "p50": percentile(values, 50), "p90": percentile(values, 90)}


def _token_cost(rows: list[dict]) -> dict:
    inp = sum(r["input_tokens"] for r in rows)
    out = sum(r["output_tokens"] for r in rows)
    cw = sum(r["cache_write"] for r in rows)
    cr = sum(r["cache_read"] for r in rows)
    return {"input": inp, "output": out, "cache_write": cw, "cache_read": cr, "cost": cost_usd(inp, out, cw, cr)}


def summarize_e2e(rows: list[dict]) -> dict:
    """종단 결과를 집계한다. numbers는 experiments.csv용 숫자, lines는 화면·엑셀용 (구분, 항목, 값) 목록."""
    n = len(rows)
    gold_ok_rows = [r for r in rows if r["gold_status"] == "ok"]
    gold_ins_rows = [r for r in rows if r["gold_status"] == "insufficient_info"]
    scored = [r for r in rows if r["scored"]]
    reached = [r for r in rows if r["ext_reached"]]
    stage_rows = [r for r in rows if r["stage_ok"] is not None]
    intake_rows = [r for r in rows if r["safety_intake_ok"] is not None]
    safety_gold = [r for r in rows if r["gold_safety"] == "Y"]
    safety_nongold = [r for r in rows if r["gold_safety"] != "Y"]
    tp = sum(1 for r in rows if r["gold_safety"] == "Y" and r["pred_safety"] == "Y")
    fp = sum(1 for r in rows if r["gold_safety"] != "Y" and r["pred_safety"] == "Y")
    fn = sum(1 for r in rows if r["gold_safety"] == "Y" and r["pred_safety"] != "Y")
    count = lambda rs, k: sum(1 for r in rs if r[k])  # noqa: E731

    overrides = [r for r in scored if r["override"]]
    fixed = [r for r in overrides if not r["raw_ok"] and r["final_ok"]]
    broke = [r for r in overrides if r["raw_ok"] and not r["final_ok"]]
    sg = [r for r in scored if r["gold_safety"] == "Y"]
    sn = [r for r in scored if r["gold_safety"] != "Y"]

    calls = sum(r["ai_calls"] for r in rows)
    tc = _token_cost(rows)
    t_all = _timing([{"v": s} for r in rows for s in [r["sec_classify"], r["sec_extract"], r["sec_score"]] if s is not None], "v")

    numbers = {
        "n_cards": n, "ai_calls": calls,
        "cls_acc": ratio(count(rows, "cat_ok"), n),
        "safety_precision": ratio(tp, tp + fp), "safety_recall": ratio(tp, tp + fn),
        "ext_reached": len(reached), "order_acc": ratio(sum(1 for r in reached if r["order_ok"]), len(reached)),
        "product_acc": ratio(sum(1 for r in reached if r["product_ok"]), len(reached)),
        "status_acc": ratio(count(rows, "status_ok"), n),
        "miss_n": count(rows, "miss"), "miss_rate": ratio(count(rows, "miss"), len(gold_ins_rows)),
        "false_block_n": count(rows, "false_block"), "false_block_rate": ratio(count(rows, "false_block"), len(gold_ok_rows)),
        "pipeline_error_n": count(rows, "pipeline_error"),
        "stage_acc": ratio(sum(1 for r in stage_rows if r["stage_ok"]), len(stage_rows)),
        "safety_intake_acc": ratio(sum(1 for r in intake_rows if r["safety_intake_ok"]), len(intake_rows)),
        "scored_n": len(scored),
        "final_exact": ratio(count(scored, "final_ok"), len(scored)), "final_w1": ratio(count(scored, "final_w1"), len(scored)),
        "raw_exact": ratio(count(scored, "raw_ok"), len(scored)), "raw_w1": ratio(count(scored, "raw_w1"), len(scored)),
        "final_exact_all": ratio(count(scored, "final_ok"), len(gold_ok_rows)),
        "raw_exact_all": ratio(count(scored, "raw_ok"), len(gold_ok_rows)),
        "final_severe": count(scored, "final_severe"), "raw_severe": count(scored, "raw_severe"),
        "override_n": len(overrides), "override_fixed": len(fixed), "override_broke": len(broke),
        "schema_violations": count(rows, "schema_violation"), "hallucinations": count(rows, "hallucination"),
        "api_errors": count(rows, "api_error"),
        "avg_call_sec": t_all["avg"], "p90_call_sec": t_all["p90"],
        "input_tokens": tc["input"], "output_tokens": tc["output"],
        "cache_write": tc["cache_write"], "cache_read": tc["cache_read"], "cost_usd": tc["cost"],
    }

    def sev(rs, key):
        return count(rs, key)

    lines = [
        ("분류", "분류 정확도 (카테고리)", frac(count(rows, "cat_ok"), n)),
        ("분류", "안전 위험 판정 정밀도", frac(tp, tp + fp)),
        ("분류", "안전 위험 판정 재현율", frac(tp, tp + fn)),
        ("추출", "주문 ID 추출 정확도 (추출 단계까지 간 건)", frac(sum(1 for r in reached if r["order_ok"]), len(reached))),
        ("추출", "상품 추출 일치율 (추출 단계까지 간 건)", frac(sum(1 for r in reached if r["product_ok"]), len(reached))),
        ("추출", "환각 주문번호", f"{numbers['hallucinations']}건"),
        ("답변 불가 판별", "최종 상태 일치율", frac(count(rows, "status_ok"), n)),
        ("답변 불가 판별", "놓친 건 (정답은 정보 부족인데 통과)", frac(count(rows, "miss"), len(gold_ins_rows))),
        ("답변 불가 판별", "잘못 막은 건 (정답은 정상인데 멈춤)", frac(count(rows, "false_block"), len(gold_ok_rows))),
        ("답변 불가 판별", "파이프라인 오류로 멈춘 건", f"{numbers['pipeline_error_n']}건"),
        ("답변 불가 판별", "멈춘 단계 일치율 (정보 부족을 맞게 막은 건)", frac(sum(1 for r in stage_rows if r["stage_ok"]), len(stage_rows))),
        ("답변 불가 판별", "안전 위험 우선 접수 성공 (주문번호 없는 안전 위험 글)", frac(sum(1 for r in intake_rows if r["safety_intake_ok"]), len(intake_rows))),
        ("우선순위", "스코어링까지 간 건 수", f"{len(scored)}건 (정답이 정상인 {len(gold_ok_rows)}건 중)"),
        ("우선순위", "최종 - 정확 일치", frac(count(scored, "final_ok"), len(scored))),
        ("우선순위", "최종 - 한 등급 차이 허용", frac(count(scored, "final_w1"), len(scored))),
        ("우선순위", "모델 원값(raw) - 정확 일치", frac(count(scored, "raw_ok"), len(scored))),
        ("우선순위", "모델 원값(raw) - 한 등급 차이 허용", frac(count(scored, "raw_w1"), len(scored))),
        ("우선순위", "최종 정확 일치 - 정답이 정상인 전체 기준 (멈춘 건은 틀림)", frac(count(scored, "final_ok"), len(gold_ok_rows))),
        ("우선순위", "모델 원값 정확 일치 - 정답이 정상인 전체 기준", frac(count(scored, "raw_ok"), len(gold_ok_rows))),
        ("우선순위", "단면: 정답이 안전 위험인 건 - 최종 / raw", f"{frac(count(sg, 'final_ok'), len(sg))} / {frac(count(sg, 'raw_ok'), len(sg))}"),
        ("우선순위", "단면: 안전 위험 제외 - 최종 / raw", f"{frac(count(sn, 'final_ok'), len(sn))} / {frac(count(sn, 'raw_ok'), len(sn))}"),
        ("우선순위", "심각 오류 (정답 상 -> 하) 최종 / raw", f"{sev(scored, 'final_severe')}건 / {sev(scored, 'raw_severe')}건"),
        ("안전 위험 보정", "보정 발동 건수", f"{len(overrides)}건"),
        ("안전 위험 보정", "보정이 틀린 값을 맞게 고침 (raw 틀림 -> 최종 맞음)", f"{len(fixed)}건"),
        ("안전 위험 보정", "보정이 맞는 값을 틀리게 함 (raw 맞음 -> 최종 틀림)", f"{len(broke)}건"),
        ("스키마·오류", "스키마 위반", f"{numbers['schema_violations']}건"),
        ("스키마·오류", "API 오류", f"{numbers['api_errors']}건"),
    ]
    stages = [("분류", "sec_classify"), ("추출", "sec_extract"), ("스코어", "sec_score")]
    for name, key in stages:
        t = _timing(rows, key)
        if t["n"]:
            lines.append(("응답 시간(호출 1회)", f"{name} 호출 {t['n']}회", f"평균 {t['avg']:.2f}초 / p50 {t['p50']:.2f}초 / p90 {t['p90']:.2f}초"))
    lines += [
        ("토큰", "입력 / 출력", f"{tc['input']:,} / {tc['output']:,}"),
        ("토큰", "캐시 쓰기 / 캐시 읽기", f"{tc['cache_write']:,} / {tc['cache_read']:,}"),
    ]
    imp_rows = [r for r in rows if "imp_role" in r]  # 판정용 카드 줄이 있을 때만 새 키·새 줄을 더한다
    if imp_rows:
        imp_numbers, imp_lines = summarize_imp_e2e(imp_rows)
        numbers.update(imp_numbers)
        lines += imp_lines
    return {"numbers": numbers, "lines": lines, "stage_costs": stage_cost_table(rows)}


def stage_cost_table(rows: list[dict]) -> dict:
    """단계별 호출당 평균 토큰과 비용 (비용 재추정용). 종단 결과에는 단계별 토큰이 없어 호출 수로 나눈 평균만 쓴다."""
    calls = sum(r["ai_calls"] for r in rows)
    tc = _token_cost(rows)
    return {"calls": calls, "avg_cost_per_call": (tc["cost"] / calls) if calls else None,
            "avg_input": (tc["input"] / calls) if calls else None, "avg_output": (tc["output"] / calls) if calls else None,
            "avg_cache_read": (tc["cache_read"] / calls) if calls else None}


# ------------------------------------------------------------- 격리 분류 모드 -----
def score_classify(card: dict, res: dict) -> dict:
    """격리 분류 호출 결과 한 건을 채점한다."""
    parsed = res.get("parsed") or {}
    api_error = bool(res.get("api_error"))
    schema_bad = (not api_error) and (bool(res.get("schema_problems")) or res.get("parsed") is None)
    gold_safety = card["safety"] == "Y"
    # 분류 단계의 answerable은 '주문번호가 없는 리뷰·안전 위험 글'에서는 파이프라인이 무시하므로 그 건은 채점에서 뺀다.
    applicable = card["typ"] != "리뷰" and not gold_safety
    expected_answerable = not (card["status"] == "insufficient_info" and card["stage"] == "분류·추출")
    pred_ans = parsed.get("answerable")
    row = {
        "card_id": card["card_id"], "card_set": card.get("card_set", "v1"), "split": card["split"], "difficulty": card["difficulty"], "tag": card["tag"],
        "tag_name": card["tag_name"], "typ": card["typ"], "text": card["text"],
        "gold_cat": card["cat"], "gold_status": card["status"], "gold_stage": card["stage"], "gold_safety": card["safety"],
        "gold_answerable_expected": ("Y" if expected_answerable else "N") if applicable else "(채점 제외)",
        "pred_cat": parsed.get("category", ""), "pred_answerable": "" if pred_ans is None else str(pred_ans),
        "pred_missing": ";".join(parsed.get("missing_info", []) or []),
        "pred_safety": "" if "safety_risk" not in parsed else ("Y" if parsed["safety_risk"] else "N"),
        "cat_ok": parsed.get("category") == card["cat"] and not schema_bad,
        "safety_ok": ("safety_risk" in parsed) and bool(parsed["safety_risk"]) == gold_safety and not schema_bad,
        "answerable_applicable": applicable,
        "answerable_ok": (pred_ans == expected_answerable) if applicable and pred_ans is not None else (False if applicable else None),
        "schema_violation": schema_bad,
        "input_tokens": res.get("input_tokens", 0), "output_tokens": res.get("output_tokens", 0),
        "cache_write": res.get("cache_creation_input_tokens", 0), "cache_read": res.get("cache_read_input_tokens", 0),
        "seconds": round(res.get("seconds", 0.0), 3), "ai_calls": 1,
    }
    wrong = []
    if api_error:
        wrong.append("API 오류")
    else:
        if not row["cat_ok"]:
            wrong.append("카테고리")
        if not row["safety_ok"]:
            wrong.append("안전 위험 판정")
        if row["answerable_ok"] is False:
            wrong.append("답변 가능 여부(answerable)")
        if schema_bad:
            wrong.append("스키마 위반")
    row["wrong"] = wrong
    return row


def summarize_classify(rows: list[dict]) -> dict:
    n = len(rows)
    tp = sum(1 for r in rows if r["gold_safety"] == "Y" and r["pred_safety"] == "Y")
    fp = sum(1 for r in rows if r["gold_safety"] != "Y" and r["pred_safety"] == "Y")
    fn = sum(1 for r in rows if r["gold_safety"] == "Y" and r["pred_safety"] != "Y")
    app = [r for r in rows if r["answerable_applicable"]]
    ans_ok = sum(1 for r in app if r["answerable_ok"])
    cat_ok = sum(1 for r in rows if r["cat_ok"])
    schema = sum(1 for r in rows if r["schema_violation"])
    secs = [r["seconds"] for r in rows]
    tc = _token_cost(rows)
    numbers = {
        "n_cards": n, "ai_calls": n, "cls_acc": ratio(cat_ok, n),
        "safety_precision": ratio(tp, tp + fp), "safety_recall": ratio(tp, tp + fn),
        "answerable_acc": ratio(ans_ok, len(app)), "schema_violations": schema,
        "avg_call_sec": statistics.mean(secs) if secs else None, "p90_call_sec": percentile(secs, 90),
        "input_tokens": tc["input"], "output_tokens": tc["output"], "cache_write": tc["cache_write"],
        "cache_read": tc["cache_read"], "cost_usd": tc["cost"],
    }
    lines = [
        ("분류", "분류 정확도 (카테고리)", frac(cat_ok, n)),
        ("분류", "안전 위험 판정 정밀도", frac(tp, tp + fp)),
        ("분류", "안전 위험 판정 재현율", frac(tp, tp + fn)),
        ("분류", "답변 가능 여부(answerable) 일치율 (리뷰·안전 위험 글 제외)", frac(ans_ok, len(app))),
        ("스키마·오류", "스키마 위반", f"{schema}건"),
        ("응답 시간(호출 1회)", f"분류 호출 {n}회",
         f"평균 {statistics.mean(secs):.2f}초 / p50 {percentile(secs, 50):.2f}초 / p90 {percentile(secs, 90):.2f}초" if secs else "-"),
        ("토큰", "입력 / 출력", f"{tc['input']:,} / {tc['output']:,}"),
        ("토큰", "캐시 쓰기 / 캐시 읽기", f"{tc['cache_write']:,} / {tc['cache_read']:,}"),
    ]
    return {"numbers": numbers, "lines": lines, "stage_costs": {"calls": n, "avg_cost_per_call": tc["cost"] / n if n else None}}


# ------------------------------------------------------------------ 비용 재추정 -----
def project_cost(avg_cost_per_call: float | None, wall_per_call: float | None, plan: dict = PLANNED_CALLS) -> dict:
    """이번 실행의 호출당 평균 비용·시간으로 앞으로 계획한 전체 호출의 비용과 시간을 추정한다."""
    total = sum(plan.values())
    if not avg_cost_per_call:
        return {"calls": total, "cost": None, "wall_min": None}
    return {"calls": total, "cost": avg_cost_per_call * total,
            "wall_min": (wall_per_call * total / 60) if wall_per_call else None}
