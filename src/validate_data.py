"""1단계 점검: 더미 데이터가 약속한 모양인지 자동으로 확인한다.

사용법:  python -m src.validate_data
        python -m src.validate_data --orders-draft eval\\orders_v4_draft.csv
            # (2026-11-27 추가) 원본 orders.csv는 그대로 두고, 초안 주문을 뒤에 붙인 '임시 사본'으로 같은 검사를 한다.
"""
import argparse
import contextlib
import difflib
import hashlib
import re
import sys
import tempfile
from collections import Counter
from datetime import date
from pathlib import Path

from src import config
from src.data_io import read_csv
from src.order_lookup import lookup_order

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


# v2에서 주문을 확장했다. 확장 전의 주문 30건은 바뀌면 안 되므로 보관본과 비교한다.
ORIGINAL_ORDERS_SNAPSHOT = config.ROOT / "archive" / "snapshot_before_v2" / "data" / "orders.csv"
ORIGINAL_ORDER_COUNT = 30
BOUNDARY_AMOUNT_RANGE = (48000, 52000)  # 5만원 경계 근처 결제금액


def _check_orders(orders: list[dict]) -> tuple[list[str], list[str]]:
    """v2 주문 검사. (오류 목록, 요약 출력 줄 목록)을 돌려준다."""
    errors: list[str] = []
    summary: list[str] = []
    ref = date.fromisoformat(config.REFERENCE_DATE)

    if not 70 <= len(orders) <= 200:  # 평가셋 추가분(v2 45건, v3 37건) 주문을 더해 상한을 80에서 130, 다시 200으로 넓혔다
        errors.append(f"orders는 70~200건이어야 해요 (현재 {len(orders)})")
    if [o["order_id"] for o in orders] != [f"ORD-{1001 + i}" for i in range(len(orders))]:
        errors.append("order_id가 ORD-1001부터 빈틈없이 이어지지 않아요")

    for i, o in enumerate(orders):
        oid = o["order_id"]
        product = config.PRODUCTS.get(o["product_id"])
        discount_text = o.get("discount")
        if discount_text is None:
            errors.append(f"{oid}: discount 열이 없어요")
            continue
        discount = int(discount_text or 0)
        if i < ORIGINAL_ORDER_COUNT and discount != 0:
            errors.append(f"{oid}: 기존 주문의 discount는 0이어야 해요")
        if product is None:
            errors.append(f"{oid}: 알 수 없는 product_id '{o['product_id']}'")
        else:
            name, price = product
            if o["product_name"] != name:
                errors.append(f"{oid}: 상품명이 상품ID와 맞지 않아요 ({o['product_id']} = {name})")
            if int(o["amount"]) + discount != price * int(o["quantity"]):
                errors.append(f"{oid}: 결제금액 {o['amount']} + 할인 {discount} != 단가 {price} x 수량 {o['quantity']}")

        order_date = date.fromisoformat(o["order_date"])
        if order_date > ref:
            errors.append(f"{oid}: 주문일이 기준일({config.REFERENCE_DATE})보다 늦어요")
        expected, delivered = o["expected_delivery"], o["delivered_date"]
        if expected and date.fromisoformat(expected) < order_date:
            errors.append(f"{oid}: 배송 예정일이 주문일보다 빨라요")
        if o["status"] in config.DELIVERED_STATUSES:
            if not delivered:
                errors.append(f"{oid}: {o['status']}인데 수령일(delivered_date)이 없어요")
            else:
                d = date.fromisoformat(delivered)
                if d < order_date or d > ref:
                    errors.append(f"{oid}: 수령일이 주문일 이전이거나 기준일 이후예요")
        elif delivered:
            errors.append(f"{oid}: 아직 받지 않은 상태({o['status']})인데 수령일이 있어요")

    # 기존 주문 30건이 바뀌지 않았는지 보관본과 비교한다.
    if ORIGINAL_ORDERS_SNAPSHOT.exists():
        by_id = {o["order_id"]: o for o in orders}
        old_rows = read_csv(ORIGINAL_ORDERS_SNAPSHOT)
        changed = 0
        for old in old_rows:
            new = by_id.get(old["order_id"])
            if new is None or any(new[k] != v for k, v in old.items()):
                errors.append(f"기존 주문 {old['order_id']}이 바뀌었거나 없어졌어요")
                changed += 1
        if not changed:
            summary.append(f"기존 주문 {len(old_rows)}건: 보관본과 비교해 변경 없음")
    else:
        summary.append("주의: 보관본(archive/snapshot_before_v2)이 없어 기존 주문 변경 여부를 확인하지 못했어요")

    # 분포 요약과 최소 분포 검사
    status_count = Counter(o["status"] for o in orders)
    summary.append("주문 상태: " + ", ".join(f"{s} {status_count[s]}" for s in config.ORDER_STATUSES))
    for s in config.ORDER_STATUSES:
        if status_count[s] < 1:
            errors.append(f"orders에 상태 '{s}'가 없어요")

    delay_count: Counter = Counter()
    delay_value: Counter = Counter()
    for o in orders:
        delay = lookup_order(o["order_id"])["delay_days"]
        if delay:
            bucket = "6+" if delay >= 6 else delay
            delay_count[bucket] += 1
            if delay in (3, 4):
                delay_value[(delay, "고액" if int(o["amount"]) >= HIGH_VALUE_WON else "저액")] += 1
    buckets = [1, 2, 3, 4, 5, "6+"]
    summary.append("지연 일수별 주문 수: " + ", ".join(f"{b}일 {delay_count[b]}" for b in buckets))
    for b in buckets:
        if delay_count[b] < 2:
            errors.append(f"지연 {b}일 주문이 2건 미만이에요 ({delay_count[b]}건)")
    for d in (3, 4):
        for kind in ("고액", "저액"):
            if delay_value[(d, kind)] < 1:
                errors.append(f"지연 {d}일 {kind} 주문이 없어요")

    low, high = BOUNDARY_AMOUNT_RANGE
    boundary = sum(1 for o in orders if low <= int(o["amount"]) <= high)
    summary.append(f"5만원 경계({low:,}~{high:,}원) 주문 수: {boundary}건")
    if boundary < 5:
        errors.append(f"5만원 경계 주문이 5건 미만이에요 ({boundary}건)")
    return errors, summary


@contextlib.contextmanager
def orders_with_draft(draft_path: Path):
    """원본 orders.csv는 건드리지 않고, 초안 주문(draft_path)을 뒤에 붙인 임시 사본을 잠시 config.ORDERS_CSV로 쓴다.

    - 두 파일의 열(헤더)이 같아야 하고, 초안 주문번호가 원본에 이미 있으면 멈춘다(이미 합쳤으면 이 옵션이 필요 없다).
    - 임시 사본은 시스템 임시 폴더에 만들고, 끝나면 원래 경로로 되돌린다(임시 폴더는 자동 정리).
    - 원본 해시를 앞뒤로 재서 바뀌지 않았는지 돌려준다: yield (합친 뒤 주문 수, 초안 주문 수, 원본 해시)
    """
    original = Path(config.ORDERS_CSV)
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    base_text = original.read_text(encoding="utf-8-sig")
    draft_lines = [ln for ln in Path(draft_path).read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    base_lines = [ln for ln in base_text.splitlines() if ln.strip()]
    if not draft_lines or draft_lines[0] != base_lines[0]:
        raise ValueError(f"초안 주문 파일의 열이 orders.csv와 달라요: {draft_path}")
    base_ids = {ln.split(",", 1)[0] for ln in base_lines[1:]}
    dup = [ln.split(",", 1)[0] for ln in draft_lines[1:] if ln.split(",", 1)[0] in base_ids]
    if dup:
        raise ValueError(f"초안 주문번호가 이미 orders.csv에 있어요 ({dup[0]} 등 {len(dup)}건). 이미 합쳤다면 이 옵션 없이 검사하세요.")
    with tempfile.TemporaryDirectory(prefix="orders_draft_") as tmp:
        merged = Path(tmp) / "orders.csv"
        # 원본 바이트는 그대로 두고 초안 데이터 줄만 CRLF로 붙인다 (글자 모드로 쓰면 Windows에서 줄바꿈이 깨진다)
        raw = original.read_bytes()
        extra = "".join(ln + "\r\n" for ln in draft_lines[1:]).encode("utf-8")
        merged.write_bytes(raw + (b"" if raw.endswith((b"\n", b"\r")) else b"\r\n") + extra)
        config.ORDERS_CSV = merged
        try:
            yield len(base_lines) - 1 + len(draft_lines) - 1, len(draft_lines) - 1, before
        finally:
            config.ORDERS_CSV = original
    after = hashlib.sha256(original.read_bytes()).hexdigest()
    if after != before:
        raise RuntimeError("원본 orders.csv의 해시가 검사 중에 바뀌었어요!")


def main() -> int:
    parser = argparse.ArgumentParser(description="더미 데이터 검증")
    parser.add_argument("--orders-draft", help="초안 주문 CSV (원본 orders.csv에 붙인 임시 사본으로 검사, 원본은 수정하지 않음)")
    args = parser.parse_args()
    if not args.orders_draft:
        return _run()
    with orders_with_draft(Path(args.orders_draft)) as (total, n_draft, digest):
        print(f"[임시 사본 검사] 원본 orders.csv {total - n_draft}건 + 초안 {args.orders_draft} {n_draft}건 = {total}건 "
              f"(원본은 수정하지 않음, 원본 sha256 {digest})")
        code = _run()
    print(f"원본 orders.csv 해시 변화 없음: {hashlib.sha256(Path(config.ORDERS_CSV).read_bytes()).hexdigest()}")
    return code


def _run() -> int:
    errors: list[str] = []

    orders = read_csv(config.ORDERS_CSV)
    inquiries = read_csv(config.INQUIRIES_CSV)
    fewshot = read_csv(config.FEWSHOT_CSV)
    golden = read_csv(config.GOLDEN_CSV)

    order_map = {o["order_id"]: o for o in orders}

    # --- 주문 ---
    order_errors, order_summary = _check_orders(orders)
    errors.extend(order_errors)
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
    # v2: 분류 예시에 안전 위험 표시(safety_risk)가 있어야 한다.
    if "safety_risk" not in fewshot[0]:
        errors.append("fewshot.csv에 safety_risk 열이 없어요")
    else:
        for r in fewshot:
            if r["safety_risk"] not in ("Y", "N"):
                errors.append(f"{r['fs_id']}: safety_risk는 Y 또는 N이어야 해요")
        if not any(r["safety_risk"] == "Y" for r in fewshot):
            errors.append("fewshot에 안전 위험 예시(safety_risk=Y)가 없어요")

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
    for line in order_summary:
        print(line)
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
