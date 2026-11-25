"""1단계 점검: 더미 데이터가 약속한 모양인지 자동으로 확인한다.

사용법:  python -m src.validate_data
"""
import difflib
import re
import sys
from collections import Counter
from datetime import date

from src import config
from src.data_io import read_csv

SIMILARITY_LIMIT = 0.8  # 이 값 이상으로 비슷한 문장은 "겹친다"고 본다
HIGH_VALUE_WON = 50000  # 고액 기준: 5만원 이상 (LABELING_GUIDE.md)
# 저액 하자라도 '상'이 될 수 있는 사유(안전 위험, 외부 신고, 반복 문의)를 golden note에서 찾는 말
SERIOUS_WORDS = r"안전|신고|반복|소비자원|분쟁|화상|화재|과열|연기|타는"


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text)


def _overlap(rows_a, key_a, id_a, rows_b, key_b, id_b):
    """두 데이터 묶음 사이에 같은 ID, 같은 문장, 비슷한 문장이 있는지 찾는다."""
    found = []
    ids_b = {r[id_b] for r in rows_b}
    for a in rows_a:
        if a[id_a] in ids_b:
            found.append(f"ID 중복: {a[id_a]}")
        for b in rows_b:
            ratio = difflib.SequenceMatcher(None, _norm(a[key_a]), _norm(b[key_b])).ratio()
            if ratio >= SIMILARITY_LIMIT:
                found.append(f"비슷한 문장({ratio:.2f}): {a[id_a]} ~ {b[id_b]}")
    return found


def main() -> int:
    errors: list[str] = []

    orders = read_csv(config.ORDERS_CSV)
    inquiries = read_csv(config.INQUIRIES_CSV)
    fewshot = read_csv(config.FEWSHOT_CSV)
    golden = read_csv(config.GOLDEN_CSV)

    order_map = {o["order_id"]: o for o in orders}

    # --- 주문 ---
    if len(orders) != 30:
        errors.append(f"orders는 30건이어야 해요 (현재 {len(orders)})")
    if len(order_map) != len(orders):
        errors.append("orders에 중복된 order_id가 있어요")
    for o in orders:
        if o["status"] not in config.ORDER_STATUSES:
            errors.append(f"{o['order_id']}: 알 수 없는 status '{o['status']}'")

    # --- 문의 (원본 seed만 센다. 2단계 접수로 추가된 건은 제외) ---
    seed = [q for q in inquiries if q["source"] == "seed"]
    reviews = [q for q in seed if q["type"] == "리뷰"]
    if len(seed) != 40:
        errors.append(f"inquiries(seed)는 40건이어야 해요 (현재 {len(seed)})")
    if not 5 <= len(reviews) <= 10:
        errors.append(f"리뷰형은 5~10건이어야 해요 (현재 {len(reviews)})")
    if len({q["inquiry_id"] for q in inquiries}) != len(inquiries):
        errors.append("inquiries에 중복된 ID가 있어요")
    if any(not q["text"].strip() for q in inquiries):
        errors.append("inquiries에 빈 문장이 있어요")

    # --- few-shot ---
    if not 8 <= len(fewshot) <= 12:
        errors.append(f"fewshot은 약 10건이어야 해요 (현재 {len(fewshot)})")
    fs_cats = {r["category"] for r in fewshot}
    for c in config.CATEGORIES:
        if c not in fs_cats:
            errors.append(f"fewshot에 '{c}' 예시가 없어요")
    fs_prios = {r["priority_label"] for r in fewshot if r["answerable"] == "Y"}
    for p in config.PRIORITY_LABELS:
        if p not in fs_prios:
            errors.append(f"fewshot에 우선순위 '{p}' 예시가 없어요")
    if not any(r["answerable"] == "N" for r in fewshot):
        errors.append("fewshot에 답변 불가 예시가 없어요")
    for r in fewshot:
        if r["order_id"] in order_map:
            errors.append(f"{r['fs_id']}: few-shot 주문번호가 실제 주문 데이터와 같아요 ({r['order_id']})")

    # --- golden ---
    if not 30 <= len(golden) <= 40:
        errors.append(f"golden은 약 35건이어야 해요 (현재 {len(golden)})")
    cat_count = Counter(g["gold_category"] for g in golden)
    for c in config.CATEGORIES:
        if cat_count[c] < 5:
            errors.append(f"golden의 '{c}'가 5건 미만이에요 ({cat_count[c]}건)")
    unanswerable = [g for g in golden if g["gold_answerable"] == "N"]
    if len(unanswerable) < 5:
        errors.append(f"golden의 답변 불가 케이스가 5건 미만이에요 ({len(unanswerable)}건)")
    ref = date.fromisoformat(config.REFERENCE_DATE)
    for g in golden:
        gid, oid = g["golden_id"], g["gold_order_id"]
        if g["gold_category"] not in config.CATEGORIES:
            errors.append(f"{gid}: 알 수 없는 카테고리 '{g['gold_category']}'")
        if g["gold_answerable"] == "Y":
            if g["gold_priority"] not in config.PRIORITY_LABELS:
                errors.append(f"{gid}: 답변 가능인데 우선순위가 없어요")
            if oid and oid not in order_map:
                errors.append(f"{gid}: 주문번호 {oid}가 orders.csv에 없어요")
            # 배송중인데 예정일보다 5일 이상 늦었다면 반드시 '상'
            o = order_map.get(oid)
            if o and o["status"] == "배송중" and o["expected_delivery"]:
                late = (ref - date.fromisoformat(o["expected_delivery"])).days
                if late >= 5 and g["gold_priority"] != "상":
                    errors.append(f"{gid}: {late}일 지연인데 우선순위가 '상'이 아니에요")
        else:
            if g["gold_priority"]:
                errors.append(f"{gid}: 답변 불가인데 우선순위가 채워져 있어요")
            if not g["gold_missing_info"]:
                errors.append(f"{gid}: 답변 불가인데 missing_info가 비어 있어요")
            if oid and oid in order_map:
                errors.append(f"{gid}: 답변 불가(주문 조회 실패)인데 주문번호가 실제로 존재해요")
        if oid and oid not in g["text"]:
            errors.append(f"{gid}: 정답 주문번호가 문장 안에 없어요")

    # --- 고액 규칙 검사 (LABELING_GUIDE.md 우선순위 기준과 정답이 맞는지) ---
    rule_checked = 0
    rule_hits: list[str] = []
    for g in golden:
        if g["gold_answerable"] != "Y" or not g["gold_order_id"]:
            continue
        o = order_map.get(g["gold_order_id"])
        if not o:
            continue
        rule_checked += 1
        amount = int(o["amount"])
        pri = g["gold_priority"]
        late = None
        if o["status"] == "배송중" and o["expected_delivery"]:
            late = (ref - date.fromisoformat(o["expected_delivery"])).days

        reasons = []
        if g["gold_category"] == "품질":
            if amount >= HIGH_VALUE_WON and pri != "상":
                reasons.append(f"5만원 이상 하자는 '상'이어야 함")
            if amount < HIGH_VALUE_WON and pri == "상" and not re.search(SERIOUS_WORDS, g["note"]):
                reasons.append(f"5만원 미만 하자인데 '상' (상 사유 없음)")
            if amount < HIGH_VALUE_WON and pri == "하":
                reasons.append(f"하자는 최소 '중'이어야 함")
        if g["gold_category"] == "배송" and late is not None:
            if amount >= HIGH_VALUE_WON and late >= 3 and pri != "상":
                reasons.append(f"5만원 이상 {late}일 지연은 '상'이어야 함")
            elif 1 <= late <= 4 and not (amount >= HIGH_VALUE_WON and late >= 3) and pri != "중":
                reasons.append(f"{late}일 지연은 '중'이어야 함")

        for r in reasons:
            rule_hits.append(f"{g['golden_id']} [{g['gold_category']}, 주문 {amount:,}원, 정답 '{pri}']: {r}")

    print(f"고액 규칙 검사: {rule_checked}건 확인, 불일치 {len(rule_hits)}건")
    for h in rule_hits:
        errors.append(f"고액 규칙 불일치: {h}")

    # --- 겹침 검사 ---
    ov_fg = _overlap(fewshot, "text", "fs_id", golden, "text", "golden_id")
    ov_ig = _overlap(seed, "text", "inquiry_id", golden, "text", "golden_id")
    ov_if = _overlap(seed, "text", "inquiry_id", fewshot, "text", "fs_id")
    for label, ov in [("fewshot↔golden", ov_fg), ("inquiries↔golden", ov_ig), ("inquiries↔fewshot", ov_if)]:
        for item in ov:
            errors.append(f"겹침 {label}: {item}")

    # --- 결과 출력 ---
    print(f"orders: {len(orders)}건 / inquiries: {len(seed)}건(리뷰 {len(reviews)}) / "
          f"fewshot: {len(fewshot)}건 / golden: {len(golden)}건")
    print("golden 카테고리: " + ", ".join(f"{c} {cat_count[c]}" for c in config.CATEGORIES))
    prio_count = Counter(g["gold_priority"] for g in golden if g["gold_answerable"] == "Y")
    print("golden 우선순위: " + ", ".join(f"{p} {prio_count[p]}" for p in config.PRIORITY_LABELS)
          + f" / 답변불가 {len(unanswerable)}건")
    print(f"겹침 검사: fewshot↔golden {len(ov_fg)}건, inquiries↔golden {len(ov_ig)}건, "
          f"inquiries↔fewshot {len(ov_if)}건")

    if errors:
        for e in errors:
            print(f"문제: {e}")
        print(f"FAIL: {len(errors)}개 문제를 고쳐 주세요.")
        return 1
    print("OK: 데이터 검증 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
