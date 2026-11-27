"""평가 지표 2단계: 격리 추출·격리 스코어 채점, 단가 확인, 난이도별·유형별 표.

API 호출은 하지 않는다. eval_metrics.py의 도구(상품 비교, 비용 계산 등)를 가져다 쓴다.
"""
import statistics

from src.eval_metrics import (CACHE_READ_MULT, CACHE_WRITE_MULT, PRICE_INPUT_PER_M, PRICE_OUTPUT_PER_M, PRIO_NUM, _token_cost,
                              frac, percentile, product_match, ratio)


def _base(card: dict, res: dict) -> dict:
    return {
        "card_id": card["card_id"], "card_set": card.get("card_set", "v1"), "split": card["split"], "difficulty": card["difficulty"], "tag": card["tag"],
        "tag_name": card["tag_name"], "typ": card["typ"], "text": card["text"],
        "gold_cat": card["cat"], "gold_status": card["status"], "gold_stage": card["stage"], "gold_safety": card["safety"],
        "gold_order": card["order"], "gold_product": card["product"], "gold_prio": card["prio"], "gold_missing": card["missing"],
        "input_tokens": res.get("input_tokens", 0), "output_tokens": res.get("output_tokens", 0),
        "cache_write": res.get("cache_creation_input_tokens", 0), "cache_read": res.get("cache_read_input_tokens", 0),
        "seconds": round(res.get("seconds", 0.0), 3), "ai_calls": 0 if res.get("api_error") else 1,
    }


def score_extract(card: dict, res: dict) -> dict:
    """격리 추출 한 건 채점. 입력은 문의 원문뿐이고, 정답 카드의 주문번호·상품과 비교한다."""
    parsed = res.get("parsed") or {}
    api_error = bool(res.get("api_error"))
    schema_bad = (not api_error) and (bool(res.get("schema_problems")) or res.get("parsed") is None)
    halluc = (not api_error) and bool(res.get("hallucination_flags"))
    row = _base(card, res)
    pred_order = parsed.get("order_id") or ""
    pred_product = parsed.get("product") or ""
    # 문제 내용 판정: 정답이 '문제 내용 부족'인 글은 issue_summary가 null이어야 한다. (리뷰형은 채점 제외)
    applicable = card["typ"] != "리뷰"
    expected_null = "내용" in card["missing"]  # 정답 카드는 "문의 내용"으로 적는다
    pred_null = parsed.get("issue_summary") is None
    usable = not api_error and not schema_bad
    row.update({
        "pred_order": pred_order, "pred_product": pred_product, "pred_issue": parsed.get("issue_summary") or "",
        "gold_issue_null": ("Y" if expected_null else "N") if applicable else "(채점 제외)",
        "pred_issue_null": "Y" if pred_null else "N",
        "order_ok": usable and pred_order == card["order"],
        "product_ok": usable and product_match(card["product"], pred_product),
        "issue_ok": (usable and pred_null == expected_null) if applicable else None,
        "schema_violation": schema_bad, "hallucination": halluc, "api_error": api_error,
    })
    wrong = []
    if api_error:
        wrong.append("API 오류")
    else:
        if not row["order_ok"]:
            wrong.append("주문번호 추출")
        if not row["product_ok"]:
            wrong.append("상품 추출")
        if row["issue_ok"] is False:
            wrong.append("문제 내용 판정")
        if schema_bad:
            wrong.append("스키마 위반")
        if halluc:
            wrong.append("환각 주문번호·상품")
    row["wrong"] = wrong
    # 판정용 카드(card_set imp)일 때만: 추출 정답(글에 적힌 번호) 기준 채점 칸을 덧붙인다 (설계안 4-5-1 (4)). 위의 칸·wrong은 그대로
    from src.imp_extra import extra_for
    extra = extra_for(card)
    if extra is not None:
        gold_text = "" if extra["text_order"] == "null" else extra["text_order"]
        row.update({"imp_role": extra["role"], "gold_text_order": gold_text, "order_text_ok": usable and pred_order == gold_text})
        from src.eval_metrics import imp_date_fields  # A를 켠 실행(추출에 구매일 표현 칸이 있음)에서만 구매일 표현 채점
        row.update(imp_date_fields(extra, parsed if usable else None))
    return row


def score_score(card: dict, res: dict) -> dict:
    """격리 스코어 한 건 채점. 정답 분류·주문번호·상품과 DB 주문 정보를 넣고 우선순위(모델 원값)만 본다."""
    parsed = res.get("parsed") or {}
    api_error = bool(res.get("api_error"))
    problems = res.get("problems") or []
    schema_bad = (not api_error) and (bool(problems) or res.get("parsed") is None)
    row = _base(card, res)
    pred = parsed.get("priority_label", "")
    row.update({"pred_prio_raw": pred, "pred_score": parsed.get("score", ""), "reasoning": parsed.get("reasoning", ""),
                "schema_violation": schema_bad, "api_error": api_error})
    if pred in PRIO_NUM and not schema_bad:
        g, r = PRIO_NUM[card["prio"]], PRIO_NUM[pred]
        row["raw_ok"], row["raw_w1"], row["raw_severe"] = r == g, abs(r - g) <= 1, (g == 3 and r == 1)
    else:
        row["raw_ok"] = row["raw_w1"] = row["raw_severe"] = False
    wrong = []
    if api_error:
        wrong.append("API 오류")
    else:
        if not row["raw_ok"]:
            wrong.append("우선순위(모델 원값)")
        if schema_bad:
            wrong.append("스키마 위반")
    row["wrong"] = wrong
    return row


def unit_price_lines(rows: list[dict], what: str) -> list[tuple[str, str, str]]:
    """호출 1회의 평균 토큰과 항목별 비용. 응답 usage 숫자에 공식 단가를 곱해 구한다."""
    calls = [r for r in rows if r["ai_calls"]]
    if not calls:
        return []

    def parts(subset):
        n = len(subset)
        i, o, cw, cr = (sum(r[k] for r in subset) / n for k in ("input_tokens", "output_tokens", "cache_write", "cache_read"))
        cost = {"입력": i * PRICE_INPUT_PER_M / 1e6, "출력": o * PRICE_OUTPUT_PER_M / 1e6,
                "캐시 쓰기": cw * PRICE_INPUT_PER_M * CACHE_WRITE_MULT / 1e6, "캐시 읽기": cr * PRICE_INPUT_PER_M * CACHE_READ_MULT / 1e6}
        return (i, o, cw, cr), cost

    sec = "단가 확인"
    (i, o, cw, cr), cost = parts(calls)
    lines = [
        (sec, f"{what} 호출 {len(calls)}회 평균 토큰", f"입력 {i:,.0f} / 출력 {o:,.0f} (생각 포함) / 캐시 쓰기 {cw:,.0f} / 캐시 읽기 {cr:,.0f}"),
        (sec, f"{what} 호출 1회 평균 비용 (전체)", f"${sum(cost.values()):.5f} = " + " + ".join(f"{k} ${v:.5f}" for k, v in cost.items())),
    ]
    steady = [r for r in calls if r["cache_read"] > 0]
    if steady and len(steady) != len(calls):
        (_, so, _, _), sc = parts(steady)
        lines.append((sec, f"{what} 호출 1회 평균 비용 (캐시 읽기가 된 {len(steady)}회)",
                      f"${sum(sc.values()):.5f} (출력 {so:,.0f}토큰, 출력이 비용의 {sc['출력'] / sum(sc.values()) * 100:.0f}%)"))
    longest = max(r["input_tokens"] + r["cache_write"] + r["cache_read"] for r in calls)
    lines.append((sec, "가장 긴 프롬프트 (입력+캐시)",
                  f"{longest:,}토큰 (10만 토큰 초과 구간은 단가 5배인데 해당 없음)" if longest < 100_000 else f"{longest:,}토큰 - 5배 단가 구간!"))
    lines.append((sec, "적용 단가 (100만 토큰당)",
                  f"입력 ${PRICE_INPUT_PER_M:.2f} / 출력 ${PRICE_OUTPUT_PER_M:.2f} / 캐시 쓰기 ${PRICE_INPUT_PER_M * CACHE_WRITE_MULT:.3f} / "
                  f"캐시 읽기 ${PRICE_INPUT_PER_M * CACHE_READ_MULT:.2f} (공식 가격표 2026-11-24 확인)"))
    return lines


def _common(rows: list[dict]):
    secs = [r["seconds"] for r in rows if r["ai_calls"]]
    tc = _token_cost(rows)
    numbers = {"avg_call_sec": statistics.mean(secs) if secs else None, "p90_call_sec": percentile(secs, 90),
               "input_tokens": tc["input"], "output_tokens": tc["output"], "cache_write": tc["cache_write"],
               "cache_read": tc["cache_read"], "cost_usd": tc["cost"]}
    return numbers, secs, tc


def _time_line(label: str, secs: list[float]):
    text = (f"평균 {statistics.mean(secs):.2f}초 / p50 {percentile(secs, 50):.2f}초 / p90 {percentile(secs, 90):.2f}초" if secs else "-")
    return ("응답 시간(호출 1회)", label, text)


def summarize_extract(rows: list[dict]) -> dict:
    n = len(rows)
    common, secs, tc = _common(rows)
    order = sum(1 for r in rows if r["order_ok"])
    prod = sum(1 for r in rows if r["product_ok"])
    iss = [r for r in rows if r["issue_ok"] is not None]
    iss_ok = sum(1 for r in iss if r["issue_ok"])
    with_order = [r for r in rows if r["gold_order"]]
    without = [r for r in rows if not r["gold_order"]]
    halluc = sum(1 for r in rows if r["hallucination"])
    schema = sum(1 for r in rows if r["schema_violation"])
    numbers = {"n_cards": n, "ai_calls": sum(r["ai_calls"] for r in rows), "ext_reached": n,
               "order_acc": ratio(order, n), "product_acc": ratio(prod, n), "issue_acc": ratio(iss_ok, len(iss)),
               "schema_violations": schema, "hallucinations": halluc,
               "api_errors": sum(1 for r in rows if r["api_error"]), **common}
    lines = [
        ("추출", "주문 ID 추출 정확도", frac(order, n)),
        ("추출", "  정답에 주문번호가 있는 글", frac(sum(1 for r in with_order if r["order_ok"]), len(with_order))),
        ("추출", "  정답에 주문번호가 없는 글 (null이어야 함)", frac(sum(1 for r in without if r["order_ok"]), len(without))),
        ("추출", "상품 추출 일치율 (줄임말 허용)", frac(prod, n)),
        ("추출", "문제 내용 판정 일치율 (정보 부족이면 null, 리뷰 제외)", frac(iss_ok, len(iss))),
        ("추출", "환각 (원문에 없는 주문번호·상품)", f"{halluc}건"),
        ("스키마·오류", "스키마 위반", f"{schema}건"),
        ("스키마·오류", "API 오류", f"{numbers['api_errors']}건"),
        _time_line(f"추출 호출 {len(secs)}회", secs),
        ("토큰", "입력 / 출력", f"{tc['input']:,} / {tc['output']:,}"),
        ("토큰", "캐시 쓰기 / 캐시 읽기", f"{tc['cache_write']:,} / {tc['cache_read']:,}"),
    ] + unit_price_lines(rows, "추출")
    imp_rows = [r for r in rows if "imp_role" in r]  # 판정용 실행일 때만 '추출 정답 기준 주문번호' 줄을 더한다
    if imp_rows:
        from src.eval_metrics import IMP_ROLE_KEYS
        from src.imp_extra import ROLE_LABEL, ROLE_ORDER
        ok = sum(1 for r in imp_rows if r["order_text_ok"])
        numbers.update({"imp_order_text_ok": ok, "imp_n": len(imp_rows)})
        lines.append(("판정용 지표", "추출 정답 기준 주문번호 (글에 적힌 번호, 판정용 전체)", frac(ok, len(imp_rows))))
        for role in ROLE_ORDER:
            rs = [r for r in imp_rows if r["imp_role"] == role]
            if rs:
                k = sum(1 for r in rs if r["order_text_ok"])
                numbers[f"imp_{IMP_ROLE_KEYS[role]}_order_text_ok"] = k
                lines.append(("판정용 지표", f"  {ROLE_LABEL[role]}", frac(k, len(rs))))
        dated = [r for r in imp_rows if "date_text_ok" in r]
        if dated:
            k = sum(1 for r in dated if r["date_text_ok"])
            numbers["imp_a_date_text_ok"] = k
            lines.append(("판정용 지표", "A 판정 - 구매일 표현 (코드로 바꾼 날짜 = 구매일 정답)", frac(k, len(dated))))
    return {"numbers": numbers, "lines": lines}


def summarize_score(rows: list[dict]) -> dict:
    n = len(rows)
    common, secs, tc = _common(rows)
    ok = sum(1 for r in rows if r["raw_ok"])
    w1 = sum(1 for r in rows if r["raw_w1"])
    sev = sum(1 for r in rows if r["raw_severe"])
    schema = sum(1 for r in rows if r["schema_violation"])
    numbers = {"n_cards": n, "ai_calls": sum(r["ai_calls"] for r in rows), "scored_n": n,
               "raw_exact": ratio(ok, n), "raw_w1": ratio(w1, n), "raw_severe": sev,
               "schema_violations": schema, "api_errors": sum(1 for r in rows if r["api_error"]), **common}
    by_gold = []
    for label in ("상", "중", "하"):
        sub = [r for r in rows if r["gold_prio"] == label]
        by_gold.append(("우선순위", f"  정답이 '{label}'인 글 - 정확 일치", frac(sum(1 for r in sub if r["raw_ok"]), len(sub))))
    sg = [r for r in rows if r["gold_safety"] == "Y"]
    lines = [
        ("우선순위", "정확 일치 (모델 원값, 정답 입력 사용)", frac(ok, n)),
        ("우선순위", "한 등급 차이 허용", frac(w1, n)),
        ("우선순위", "심각 오류 (정답 상 -> 하)", f"{sev}건"),
        *by_gold,
        ("우선순위", "  안전 위험 글 (보정 전 모델 원값)", frac(sum(1 for r in sg if r["raw_ok"]), len(sg))),
        ("스키마·오류", "스키마·순서 위반", f"{schema}건"),
        ("스키마·오류", "API 오류", f"{numbers['api_errors']}건"),
        _time_line(f"스코어 호출 {len(secs)}회", secs),
        ("토큰", "입력 / 출력", f"{tc['input']:,} / {tc['output']:,}"),
        ("토큰", "캐시 쓰기 / 캐시 읽기", f"{tc['cache_write']:,} / {tc['cache_read']:,}"),
    ] + unit_price_lines(rows, "스코어")
    return {"numbers": numbers, "lines": lines}


# ------------------------------------------------------------ 난이도별·유형별 표 -----
BREAKDOWN_METRICS = {
    "classify": [("분류(카테고리)", "cat_ok"), ("안전 위험 판정", "safety_ok"), ("answerable", "answerable_ok")],
    "extract": [("주문번호", "order_ok"), ("상품", "product_ok"), ("문제 내용 판정", "issue_ok")],
    "score": [("우선순위 정확", "raw_ok"), ("±1등급", "raw_w1")],
    "merged": [("분류(카테고리)", "cat_ok"), ("안전 위험 판정", "safety_ok"), ("answerable", "answerable_ok"),
               ("주문번호", "order_ok"), ("상품", "product_ok"), ("문제 내용 판정", "issue_ok")],
    "e2e": [("분류", "cat_ok"), ("최종 상태", "status_ok"), ("우선순위(최종)", "final_ok")],
}
DIFFICULTY_ORDER = ["쉬움", "보통", "어려움"]


def breakdown(rows: list[dict], mode: str, by: str) -> dict:
    """by='difficulty' 또는 'tag_name'. 칸마다 '맞은 수/채점 대상 수 (비율)'를 담는다. '전부 맞음'은 틀린 항목이 하나도 없는 카드 비율."""
    metrics = BREAKDOWN_METRICS[mode]
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r[by], []).append(r)
    if by == "difficulty":
        keys = sorted(groups, key=lambda k: DIFFICULTY_ORDER.index(k) if k in DIFFICULTY_ORDER else 99)
    else:
        keys = sorted(groups)
    label_of = {"v1": "기존 카드(v1)", "v2": "신규 카드(v2)", "v3": "신규 카드(v3)"}

    def cells(label, rs):
        out = [label, str(len(rs)), frac(sum(1 for r in rs if not r["wrong"]), len(rs))]
        for _, key in metrics:
            app = [r for r in rs if r.get(key) is not None]
            out.append(frac(sum(1 for r in app if r[key]), len(app)) if app else "-")
        return out

    first = {"difficulty": "난이도", "card_set": "카드 세트"}.get(by, "유형")
    header = [first, "카드 수", "전부 맞음"] + [m for m, _ in metrics]
    total_label = "전체" if by == "card_set" else "합계"
    body = [cells(label_of.get(k, k) if by == "card_set" else k, groups[k]) for k in keys] + [cells(total_label, rows)]
    return {"header": header, "rows": body}


def breakdown_tables(rows: list[dict], mode: str, include_tags: bool) -> list[tuple[str, dict]]:
    tables = []
    if len({r.get("card_set", "v1") for r in rows}) > 1:  # 기존 카드(v1)와 신규 카드(v2)가 섞여 있으면 세트별 표를 맨 앞에 둔다
        tables.append(("카드 세트별 (기존 / 신규 / 전체)", breakdown(rows, mode, "card_set")))
    tables.append(("난이도별", breakdown(rows, mode, "difficulty")))
    if include_tags:  # test 실행에서는 유형별(건수가 적어 한 건 단위로 드러남) 표를 만들지 않는다
        tables.append(("유형별", breakdown(rows, mode, "tag_name")))
    return tables


def format_table(table: dict) -> list[str]:
    """터미널용 표. 한글은 두 칸을 차지하므로 폭을 따로 계산한다."""
    def width(s: str) -> int:
        return sum(2 if ord(c) > 0x2E80 else 1 for c in s)

    all_rows = [table["header"]] + table["rows"]
    widths = [max(width(r[i]) for r in all_rows) for i in range(len(table["header"]))]
    out = []
    for k, r in enumerate(all_rows):
        out.append("  " + " | ".join(c + " " * (widths[i] - width(c)) for i, c in enumerate(r)))
        if k == 0:
            out.append("  " + "-+-".join("-" * w for w in widths))
    return out


# ------------------------------------------------------------ 실험 ⑦: 분류+추출을 한 번에 부른 결과 -----
def score_merged(card: dict, res: dict) -> dict:
    """합친 호출 한 건을 분류 채점(eval_metrics.score_classify)과 추출 채점(score_extract)으로 각각 채점해 한 줄로 합친다."""
    from src.eval_metrics import score_classify
    rc = score_classify(card, res)
    re_ = score_extract(card, res)
    row = {**rc, **re_}
    wrong = list(rc["wrong"])
    for w in re_["wrong"]:
        if w not in wrong:
            wrong.append(w)
    row["wrong"] = wrong
    row["schema_violation"] = rc["schema_violation"] or re_["schema_violation"]
    return row


def summarize_merged(rows: list[dict]) -> dict:
    from src.eval_metrics import summarize_classify
    cls = summarize_classify(rows)
    ext = summarize_extract(rows)
    numbers = {**cls["numbers"], **ext["numbers"]}
    lines = [l for l in cls["lines"] if l[0] == "분류"] + [l for l in ext["lines"] if l[0] == "추출"] + \
            [l for l in ext["lines"] if l[0] not in ("추출",)]
    lines = [(a, b.replace("추출 호출", "분류+추출 합친 호출").replace("추출 호출", "합친 호출"), c) for a, b, c in lines]
    return {"numbers": numbers, "lines": lines}
