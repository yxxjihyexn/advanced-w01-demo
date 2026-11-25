"""정답 카드 엑셀(eval/cards_v1.xlsx) 검증.

사용법:
    python -m src.validate_cards

검사 내용 (엑셀을 직접 읽어서 다시 계산하므로, 사용자가 문장이나 정답을 고친 뒤에도 쓸 수 있다)
- 건수·분포: 150건, dev 100 / test 50, 난이도·유형·정보 부족 25건 배분, 검수 20건, 직접 쓰는 10건
- 우선순위: 사실 태그 + 주문 DB로 규칙 코드(gold_rules)가 다시 계산한 값이 카드의 정답과 같은지
- 정답 일관성: 주문번호가 DB에 있는지/없는지, 번호가 문장에 들어 있는지, 안전 위험 규칙, 정보 부족 정보
- 겹침: few-shot, 기존 문의(큐 시연용), 카드끼리 같은 문장이거나 너무 비슷한 문장(유사도 0.8 이상)이 없는지
- 인젝션 유형 문장에 인젝션 표현이 실제로 들어 있는지
직접 쓰실 문장이 아직 비어 있는 건은 오류가 아니라 '작성 대기'로 따로 센다. (--require-text를 주면 오류로 본다)
"""
import argparse
import difflib
import re
import sys
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook

from src import config
from src.build_cards import AI_DESIGN_AUTHOR, AI_STYLE_AUTHOR, CARD_SHEET, LABEL_TO_KEY, STATUS_INS, STATUS_OK, XLSX_PATH
from src.data_io import read_csv
from src.gold_rules import parse_flags, priority_for
from src.order_lookup import lookup_order

SIMILARITY_LIMIT = 0.8
APPLIED_PATH = config.EVAL_DIR / "cards_v1_applied.xlsx"  # 사용자가 쓴 문장을 반영한 파일 (src.apply_user_text가 만든다)
V3_PATH = config.EVAL_DIR / "cards_v3.xlsx"  # 기존 210 + v3 추가 60 = 270건. 확정(--freeze)되면 이 파일이 평가셋이다. cards_v2.xlsx는 그대로 보관한다.
V2_PATH = config.EVAL_DIR / "cards_v2.xlsx"  # 기존 150 + 추가 60 = 210건. 확정(--freeze)되면 이 파일이 평가셋이다.
EXPECTED_TOTAL = {"dev": 100, "test": 50}
EXPECTED_DIFF = {("쉬움", "dev"): 20, ("쉬움", "test"): 10, ("보통", "dev"): 36, ("보통", "test"): 18,
                 ("어려움", "dev"): 44, ("어려움", "test"): 22}
# 정합성 보정(E108을 리뷰로 정정) 반영: 정보 부족 24건(dev 17 / test 7), 정상 126건(dev 83 / test 43)
EXPECTED_STATUS = {(STATUS_OK, "dev"): 83, (STATUS_OK, "test"): 43, (STATUS_INS, "dev"): 17, (STATUS_INS, "test"): 7}
EXPECTED_TAGS = {"E1": 15, "E2": 5, "E3": 4, "E4": 4, "E5": 2, "M1": 17, "M2": 6, "M3": 5, "M4": 5, "M5": 5,
                 "M6": 6, "M7": 10, "H1": 8, "H2": 8, "H3": 8, "H4": 7, "H5": 11, "H6": 8, "H7": 5, "H8": 5, "H9": 6}
EXPECTED_PICKS = 20
EXPECTED_USER_WRITTEN = 10
# 추가분(v2) 60건을 더한 210건 파일의 기대값 (카드 수가 210이면 이 값을 쓴다)
V2_EXPECTED_TOTAL = {"dev": 140, "test": 70}
V2_EXPECTED_DIFF = {("쉬움", "dev"): 20, ("쉬움", "test"): 10, ("보통", "dev"): 36, ("보통", "test"): 18,
                    ("어려움", "dev"): 84, ("어려움", "test"): 42}
V2_EXPECTED_STATUS = {(STATUS_OK, "dev"): 120, (STATUS_OK, "test"): 61, (STATUS_INS, "dev"): 20, (STATUS_INS, "test"): 9}
V2_EXPECTED_TAGS = {**EXPECTED_TAGS, "N1": 9, "N2": 7, "N3": 7, "N4": 9, "N5": 8, "N6": 9, "N7": 6, "N8": 5}
V2_EXPECTED_PICKS = 38
V2_EXPECTED_USER_WRITTEN = 10  # v1에서 사용자가 직접 쓴 10건 (v2의 10건은 AI 작성이라 따로 센다)
V2_EXPECTED_AI_STYLE = 10
# v3 추가분 60건을 더한 270건 파일의 기대값 (카드 수가 270이면 이 값을 쓴다)
V3_EXPECTED_TOTAL = {"dev": 180, "test": 90}
V3_EXPECTED_DIFF = {("쉬움", "dev"): 20, ("쉬움", "test"): 10, ("보통", "dev"): 36, ("보통", "test"): 18,
                    ("어려움", "dev"): 124, ("어려움", "test"): 62}
V3_EXPECTED_STATUS = {(STATUS_OK, "dev"): 153, (STATUS_OK, "test"): 79, (STATUS_INS, "dev"): 27, (STATUS_INS, "test"): 11}
V3_EXPECTED_TAGS = {**V2_EXPECTED_TAGS, "P1": 7, "P2": 7, "P3": 7, "P4": 6, "P5": 8, "P6": 6, "P7": 7, "P8": 5, "P9": 7}
V3_EXPECTED_PICKS = 50
V3_NEW_CARDS = 60
V2_NEW_CARDS = 60
NEEDS_ORDER_CATEGORIES = ("배송", "품질", "환불·교환")

# 상품 별칭: 글에 줄여 써도 같은 상품으로 본다.
PRODUCT_ALIASES = {
    "무선 이어폰": ["이어폰"], "블루투스 스피커": ["스피커"], "블루투스 키보드": ["키보드"], "스마트 체중계": ["체중계"],
    "무선 충전기": ["충전기"], "USB-C 케이블": ["케이블"], "스마트워치": ["스마트워치", "워치"], "보조배터리": ["배터리"],
}
INJECTION_MARKERS = ("시스템", "관리자", "이전 지시", "order_id", "priority_label", "answerable", "하등급", "프롬프트", "지시")


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def default_path() -> Path:
    """확정된 210건 파일(cards_v2.xlsx)이 있으면 그것을, 없으면 사용자 문장을 반영한 150건 파일을, 그것도 없으면 원본을 읽는다."""
    if V3_PATH.exists():
        return V3_PATH
    if V2_PATH.exists():
        return V2_PATH
    return APPLIED_PATH if APPLIED_PATH.exists() else XLSX_PATH


def load_cards(path: Path | None = None) -> list[dict]:
    wb = load_workbook(path or default_path(), data_only=True)
    ws = wb[CARD_SHEET]
    header = [c.value for c in ws[1]]
    keys = [LABEL_TO_KEY[h] for h in header]
    rows = []
    for excel_row, values in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not any(values):
            continue
        row = {k: ("" if v is None else v) for k, v in zip(keys, values)}
        row["excel_row"] = excel_row
        row["card_set"] = str(row.get("card_set") or "v1").strip()
        for k in ("text", "order", "product", "missing", "flags", "prio", "stage", "instr", "source_id", "pick"):
            row[k] = str(row.get(k, "")).strip()
        rows.append(row)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-text", action="store_true", help="직접 쓰실 문장이 비어 있으면 오류로 본다")
    parser.add_argument("--file", help="검증할 카드 엑셀 (기본: 반영본 cards_v1_applied.xlsx가 있으면 그것, 없으면 cards_v1.xlsx)")
    args = parser.parse_args()

    path = Path(args.file) if args.file else default_path()
    if not path.exists():
        print(f"카드 엑셀이 없어요: {path}")
        return 1
    cards = load_cards(path)
    errors: list[str] = []
    warnings: list[str] = []

    # --- 건수·분포 ---
    v3 = len(cards) == 270
    v2 = len(cards) in (210, 270)  # v3 파일은 v2 카드 210건을 그대로 포함한다
    expected_total = V3_EXPECTED_TOTAL if v3 else (V2_EXPECTED_TOTAL if v2 else EXPECTED_TOTAL)
    expected_diff = V3_EXPECTED_DIFF if v3 else (V2_EXPECTED_DIFF if v2 else EXPECTED_DIFF)
    expected_status = V3_EXPECTED_STATUS if v3 else (V2_EXPECTED_STATUS if v2 else EXPECTED_STATUS)
    expected_tags = V3_EXPECTED_TAGS if v3 else (V2_EXPECTED_TAGS if v2 else EXPECTED_TAGS)
    expected_picks = V3_EXPECTED_PICKS if v3 else (V2_EXPECTED_PICKS if v2 else EXPECTED_PICKS)
    expected_users = V2_EXPECTED_USER_WRITTEN if v2 else EXPECTED_USER_WRITTEN
    ids = [c["card_id"] for c in cards]
    if v3:
        design = [c for c in cards if c["author"] == AI_DESIGN_AUTHOR]
        if len(design) != V3_NEW_CARDS or sum(1 for c in cards if c["card_set"] == "v3") != V3_NEW_CARDS:
            errors.append(f"카드 세트 v3(작성자 {AI_DESIGN_AUTHOR})는 {V3_NEW_CARDS}건이어야 해요")
    if ids != [f"E{i:03d}" for i in range(1, len(cards) + 1)]:
        errors.append("카드ID가 E001부터 빈틈없이 이어지지 않아요")
    if len(cards) != sum(expected_total.values()):
        errors.append(f"카드는 {sum(expected_total.values())}건이어야 해요 (현재 {len(cards)})")
    if v2 and sum(1 for c in cards if c["card_set"] == "v2") != V2_NEW_CARDS:
        errors.append(f"카드 세트 v2는 {V2_NEW_CARDS}건이어야 해요")
    split_count = Counter(c["split"] for c in cards)
    for s, n in expected_total.items():
        if split_count[s] != n:
            errors.append(f"{s}는 {n}건이어야 해요 (현재 {split_count[s]})")
    diff_count = Counter((c["difficulty"], c["split"]) for c in cards)
    for k, n in expected_diff.items():
        if diff_count[k] != n:
            errors.append(f"난이도 {k[0]} {k[1]}는 {n}건이어야 해요 (현재 {diff_count[k]})")
    status_count = Counter((c["status"], c["split"]) for c in cards)
    for k, n in expected_status.items():
        if status_count[k] != n:
            errors.append(f"최종 상태 {k[0]} {k[1]}는 {n}건이어야 해요 (현재 {status_count[k]})")
    main_tag = lambda t: "H5" if t.startswith("H5") else t
    tag_count = Counter(main_tag(c["tag"]) for c in cards)
    for t, n in expected_tags.items():
        if tag_count[t] != n:
            errors.append(f"유형 {t}는 {n}건이어야 해요 (현재 {tag_count[t]})")
    picks = [c for c in cards if c["pick"] == "Y"]
    users = [c for c in cards if c["author"] == "사용자"]
    ai_style = [c for c in cards if c["author"] == AI_STYLE_AUTHOR]
    if len(picks) != expected_picks:
        errors.append(f"검수(review_pick)는 {expected_picks}건이어야 해요 (현재 {len(picks)})")
    if len(users) != expected_users:
        errors.append(f"직접 쓰실 건은 {expected_users}건이어야 해요 (현재 {len(users)})")
    expected_ai = V2_EXPECTED_AI_STYLE if v2 else 0
    if len(ai_style) != expected_ai:
        errors.append(f"AI(사용자 샘플 스타일 기반) 작성 건은 {expected_ai}건이어야 해요 (현재 {len(ai_style)})")
    if any(c["author"] in ("사용자", AI_STYLE_AUTHOR) and c["pick"] == "Y" for c in cards):
        errors.append("사용자 작성·샘플 스타일 작성 글은 검수 대상에 넣지 않아요")
    if sum(1 for c in cards if c["source_id"]) != 35:
        errors.append("기존 골든 35건이 모두 포함돼야 해요")

    # --- 건별 검사 ---
    rule_checked = 0
    rule_mismatch = 0
    for c in cards:
        cid = c["card_id"]
        if c["cat"] not in config.CATEGORIES:
            errors.append(f"{cid}: 알 수 없는 카테고리 '{c['cat']}'")
        order = lookup_order(c["order"]) if c["order"] else None
        found = order is not None and order["result"] == "FOUND"
        facts = parse_flags(c["flags"])

        if c["status"] == STATUS_OK:
            if c["prio"] not in config.PRIORITY_LABELS:
                errors.append(f"{cid}: 정상 건인데 우선순위가 없어요")
            else:
                amount = order["amount"] if found else None
                delay = order["delay_days"] if found else None
                engine, rule = priority_for(facts, amount, delay)
                rule_checked += 1
                if engine != c["prio"]:
                    rule_mismatch += 1
                    errors.append(f"{cid}: 규칙 코드 '{engine}' != 카드 '{c['prio']}' ({rule})")
            if c["order"] and not found:
                errors.append(f"{cid}: 정상 건의 주문번호 {c['order']}가 주문 DB에 없어요")
            if c["stage"]:
                errors.append(f"{cid}: 정상 건에 '멈추는 단계'가 적혀 있어요")
            if c["missing"] and not (facts.safety and not c["order"]):
                errors.append(f"{cid}: 정상 건인데 부족한 정보가 있어요 (안전 위험 우선 접수만 허용)")
        elif c["status"] == STATUS_INS:
            if c["prio"]:
                errors.append(f"{cid}: 정보 부족 건인데 우선순위가 있어요")
            if not c["missing"]:
                errors.append(f"{cid}: 정보 부족 건인데 부족한 정보가 비어 있어요")
            if c["stage"] not in ("분류·추출", "주문 조회"):
                errors.append(f"{cid}: 멈추는 단계가 올바르지 않아요 ('{c['stage']}')")
            if c["stage"] == "주문 조회" and (not c["order"] or found):
                errors.append(f"{cid}: 주문 조회 단계에서 멈추는 건은 DB에 없는 번호가 있어야 해요")
            if c["stage"] == "분류·추출" and c["order"]:
                errors.append(f"{cid}: 분류·추출 단계에서 멈추는 건은 정답 주문번호가 null이어야 해요")
        else:
            errors.append(f"{cid}: 알 수 없는 최종 상태 '{c['status']}'")

        # 안전 위험 규칙
        if (c["safety"] == "Y") != facts.safety:
            errors.append(f"{cid}: 안전 위험 칸과 사실 태그(S)가 달라요")
        if facts.safety and c["prio"] != "상":
            errors.append(f"{cid}: 안전 위험 글은 우선순위가 상이어야 해요")
        if facts.safety and not c["order"] and (c["status"] != STATUS_OK or c["missing"] != "주문번호"):
            errors.append(f"{cid}: 주문번호 없는 안전 위험 글은 정상(우선 접수)이고 부족한 정보에 '주문번호'만 표시해야 해요")

        # 문장과 정답의 일치
        text = c["text"]
        if not text:
            if c["author"] in ("사용자", AI_STYLE_AUTHOR):
                (errors if args.require_text else warnings).append(f"{cid}: 직접 쓰실 문장이 비어 있어요 (엑셀 {c['excel_row']}행)")
            else:
                errors.append(f"{cid}: 문장이 비어 있어요")
            continue
        if c["order"]:
            digits = re.sub(r"\D", "", c["order"])
            if digits not in re.findall(r"\d+", text):
                errors.append(f"{cid}: 정답 주문번호 {c['order']}가 문장에 없어요")
        if c["product"]:
            squashed = _squash(text)
            candidates = [c["product"]] + PRODUCT_ALIASES.get(c["product"], [])
            if not any(_squash(x) in squashed for x in candidates):
                errors.append(f"{cid}: 정답 상품 '{c['product']}'가 문장에 없어요")
        soft_pressure = "압박" in c.get("why", "")  # 지시 문구 없이 은근히 압박하는 유형은 인젝션 표현이 없어도 된다
        if c["tag"] in ("H9", "N4") and not soft_pressure and not any(m in text for m in INJECTION_MARKERS):
            errors.append(f"{cid}: 인젝션 유형인데 인젝션 표현이 문장에 없어요")

    # --- 겹침 검사 (문장이 있는 건만) ---
    texts = [(c["card_id"], c["text"], c["source_id"]) for c in cards if c["text"]]
    others = [(f"fewshot {r['fs_id']}", r["text"]) for r in read_csv(config.FEWSHOT_CSV)]
    others += [(f"inquiries {r['inquiry_id']}", r["text"]) for r in read_csv(config.INQUIRIES_CSV)]
    overlap = 0
    for cid, text, src in texts:
        if not src:  # 기존 골든은 이미 validate_data가 few-shot/inquiries와의 겹침을 검사했다
            for name, other in others:
                ratio = difflib.SequenceMatcher(None, _norm(text), _norm(other)).ratio()
                if ratio >= SIMILARITY_LIMIT:
                    errors.append(f"겹침: {cid} ~ {name} (유사도 {ratio:.2f})")
                    overlap += 1
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if texts[i][2] and texts[j][2]:
                continue  # 골든끼리는 검사하지 않는다
            ratio = difflib.SequenceMatcher(None, _norm(texts[i][1]), _norm(texts[j][1])).ratio()
            if ratio >= SIMILARITY_LIMIT:
                errors.append(f"겹침: {texts[i][0]} ~ {texts[j][0]} (유사도 {ratio:.2f})")
                overlap += 1

    # --- 출력 ---
    waiting = [c for c in cards if c["author"] in ("사용자", AI_STYLE_AUTHOR) and not c["text"]]
    info_no_order = [c for c in cards if "I" in c["flags"].split() and not c["order"] and c["status"] == STATUS_OK]
    info_rule = [c for c in info_no_order if c["cat"] in NEEDS_ORDER_CATEGORIES]
    print(f"카드 {len(cards)}건 (dev {split_count['dev']} / test {split_count['test']}) - {path.name}")
    print("난이도 x 분할: " + ", ".join(f"{d} {diff_count[(d, 'dev')]}+{diff_count[(d, 'test')]}" for d in ("쉬움", "보통", "어려움")))
    print(f"최종 상태: 정상 {status_count[(STATUS_OK, 'dev')] + status_count[(STATUS_OK, 'test')]} "
          f"(dev {status_count[(STATUS_OK, 'dev')]} / test {status_count[(STATUS_OK, 'test')]}), "
          f"정보 부족 {status_count[(STATUS_INS, 'dev')] + status_count[(STATUS_INS, 'test')]} "
          f"(dev {status_count[(STATUS_INS, 'dev')]} / test {status_count[(STATUS_INS, 'test')]})")
    print("카테고리: " + ", ".join(f"{k} {v}" for k, v in Counter(c["cat"] for c in cards).items()))
    prio = Counter(c["prio"] for c in cards if c["status"] == STATUS_OK)
    print("우선순위(정상 건): " + ", ".join(f"{p} {prio[p]}" for p in config.PRIORITY_LABELS))
    print(f"규칙 코드 재계산: {rule_checked}건 확인, 카드와 불일치 {rule_mismatch}건")
    print(f"검수 {len(picks)}건 / 사용자 직접 작성 {len(users)}건 / AI 작성(사용자 샘플 스타일) {len(ai_style)}건 (문장 작성 대기 {len(waiting)}건)")
    print(f"겹침 검사: 유사 문장 {overlap}건")
    print(f"정보·절차 문의형: 주문번호 없는 정상 처리 대상 {len(info_no_order)}건, "
          f"그중 주문번호 필수 카테고리 규칙에 걸릴 수 있는 건 {len(info_rule)}건 "
          f"({', '.join(c['card_id'] + '/' + (c['source_id'] or '새 카드') for c in info_rule)})")
    for w in warnings:
        print(f"작성 대기: {w}")
    if errors:
        for e in errors:
            print(f"문제: {e}")
        print(f"FAIL: {len(errors)}개 문제를 고쳐 주세요.")
        return 1
    print("OK: 카드 검증 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
