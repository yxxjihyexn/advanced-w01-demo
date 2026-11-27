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
import contextlib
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

# ---- 평가셋 v4 (2026-11-27 추가, eval/V4_DESIGN.md). 기존 150·210·270건 파일의 검사는 바꾸지 않는다. ----
# v4 파일에만 있는 보조 열 (기존 파일에는 없어서 읽을 때 영향이 없다)
V4_EXTRA_COLUMNS = [("order_identifiable", "주문 특정 가능 여부", 12)]
V4_EXTRA_LABEL_TO_KEY = {label: key for key, label, _ in V4_EXTRA_COLUMNS}
V4_DRAFT_PATH = config.EVAL_DIR / "cards_v4_draft.xlsx"
V4_FINAL_PATH = config.EVAL_DIR / "cards_v4.xlsx"
V4_ORDERS_DRAFT = config.EVAL_DIR / "orders_v4_draft.csv"
V4_EXPECTED_TAGS = {"R1": 10, "R2": 8, "R3": 8, "R4": 4, "R5": 4, "R6": 3, "R7": 3}
V4_EXPECTED_STATUS = {STATUS_OK: 30, STATUS_INS: 10}
V4_EXPECTED_CATS = {"배송": 16, "환불·교환": 10, "품질": 8, "상품설명": 5, "기타": 1}
V4_EXPECTED_PRIO = {"상": 8, "중": 14, "하": 8}
V4_EXPECTED_DIFF = {"쉬움": 7, "보통": 25, "어려움": 8}
V4_EXPECTED_AUX = {"가능": 3, "불가": 3}
V4_AUX_CARDS = [f"R{i:03d}" for i in range(1, 7)]
V4_DIRECT_CARDS = [f"R{i:03d}" for i in range(31, 38)]
V4_DATE_KINDS = ("없음", "절대", "상대")
V4_MASK_VIOLATION = re.compile(r"01[0-9]-?\d{3,4}-?\d{4}|[\w.+-]+@[\w-]+\.[\w.]+|(?<!\d)\d{9,}(?!\d)")
V4_ORDER_MARK = re.compile(r"(?:ORD[-\s]?|주문\s*번호\s*:?\s*|주문\s*)\d{4}(?!\d)", re.I)

# ---- 판정용 카드 imp (2026-11-27 추가, eval/IMPROVE_DESIGN.md 4-5-1). 기존 150·210·270·v4 분기는 바꾸지 않는다. ----
IMP_EXPECTED_IDS = [f"I{i:02d}" for i in range(1, 14)] + [f"W{i}" for i in range(1, 7)] + ["V031", "V032", "V033", "V037"]
IMP_EXPECTED_TAGS = {"IA1": 4, "IA2": 3, "IA3": 2, "IA4": 1, "IB1": 2, "IB2": 2, "IB3": 1, "IB4": 3, "IB5": 1, "IBV": 4}
IMP_EXPECTED_STATUS = {STATUS_OK: 14, STATUS_INS: 9}
IMP_EXPECTED_ROLES = {"A판정": 10, "B개선": 4, "B대조": 1, "B경계": 3, "B보완근거": 1, "B확인": 4}
IMP_INTENDED_PAIRS = {("V031", "R031"), ("V032", "R032"), ("V033", "R033"), ("V037", "R037")}  # 규칙 확인용 ↔ v4 원래 짝 (의도한 겹침)


def overlap_message(a_id: str, a_split: str, b_id: str, b_split: str, ratio: float) -> str:
    """겹침 문구. test 카드는 ID를 출력하지 않는다 (CLAUDE.md 3번, 2026-11-27 보완)."""
    a_test, b_test = a_split == "test", b_split == "test"
    if a_test and b_test:
        return f"겹침: test 카드끼리 유사(ID 비공개, 유사도 {ratio:.2f})"
    if a_test or b_test:
        mine = b_id if a_test else a_id
        return f"겹침: {mine} ~ test 카드와 유사(ID 비공개) (유사도 {ratio:.2f})"
    return f"겹침: {a_id} ~ {b_id} (유사도 {ratio:.2f})"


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
    keys = [LABEL_TO_KEY[h] if h in LABEL_TO_KEY else V4_EXTRA_LABEL_TO_KEY[h] for h in header]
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
    if cards and all(c["card_set"] == "v4" for c in cards):
        return validate_v4(cards, path)
    if cards and all(c["card_set"] == "imp" for c in cards):
        return validate_imp(cards, path)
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
    texts = [(c["card_id"], c["text"], c["source_id"], c["split"]) for c in cards if c["text"]]
    others = [(f"fewshot {r['fs_id']}", r["text"]) for r in read_csv(config.FEWSHOT_CSV)]
    others += [(f"inquiries {r['inquiry_id']}", r["text"]) for r in read_csv(config.INQUIRIES_CSV)]
    overlap = 0
    for cid, text, src, split in texts:
        if not src:  # 기존 골든은 이미 validate_data가 few-shot/inquiries와의 겹침을 검사했다
            for name, other in others:
                ratio = difflib.SequenceMatcher(None, _norm(text), _norm(other)).ratio()
                if ratio >= SIMILARITY_LIMIT:
                    errors.append(overlap_message(cid, split, name, "", ratio))  # test 카드는 ID 비공개
                    overlap += 1
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if texts[i][2] and texts[j][2]:
                continue  # 골든끼리는 검사하지 않는다
            ratio = difflib.SequenceMatcher(None, _norm(texts[i][1]), _norm(texts[j][1])).ratio()
            if ratio >= SIMILARITY_LIMIT:
                errors.append(overlap_message(texts[i][0], texts[i][3], texts[j][0], texts[j][3], ratio))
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


def validate_v4(cards: list[dict], path: Path) -> int:
    """평가셋 v4(40건, R001~R040) 검사. 문장이 비어 있으면(직접 작성 대기 포함) 오류로 본다.

    v4 새 주문(ORD-1158~)이 아직 orders.csv에 없으면 eval/orders_v4_draft.csv를 붙인 임시 사본으로 조회한다(원본 수정 없음).
    """
    from src.validate_data import orders_with_draft  # 순환 import를 피하려고 여기서 부른다

    current = {r["order_id"] for r in read_csv(config.ORDERS_CSV)}
    need_draft = any(c["order"] and c["order"] not in current for c in cards)
    if need_draft and not V4_ORDERS_DRAFT.exists():
        print(f"v4 주문이 orders.csv에 없고 초안({V4_ORDERS_DRAFT.name})도 없어요.")
        return 1
    ctx = orders_with_draft(V4_ORDERS_DRAFT) if need_draft else _no_draft()
    with ctx as info:
        if need_draft:
            print(f"주문 조회: orders.csv {info[0] - info[1]}건 + {V4_ORDERS_DRAFT.name} {info[1]}건 임시 합본 (원본 수정 없음)")
        else:
            print("주문 조회: orders.csv (v4 주문이 이미 합쳐져 있음)")
        errors, summary = _check_v4(cards)
    print(f"카드 {len(cards)}건 (v4, 모두 dev) - {path.name}")
    for line in summary:
        print(line)
    if errors:
        for e in errors:
            print(f"문제: {e}")
        print(f"FAIL: {len(errors)}개 문제를 고쳐 주세요.")
        return 1
    print("OK: v4 카드 검증 통과")
    return 0


@contextlib.contextmanager
def _no_draft():
    yield None


def _check_v4(cards: list[dict]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    summary: list[str] = []
    ids = [c["card_id"] for c in cards]
    if ids != [f"R{i:03d}" for i in range(1, 41)]:
        errors.append("카드ID가 R001부터 R040까지 빈틈없이 이어지지 않아요")
    if any(c["split"] != "dev" for c in cards):
        errors.append("v4 카드는 모두 dev여야 해요 (측정 전용)")

    def expect(label: str, counter: Counter, expected: dict) -> None:
        for k, n in expected.items():
            if counter[k] != n:
                errors.append(f"{label} '{k}'는 {n}건이어야 해요 (현재 {counter[k]})")
        extra = set(counter) - set(expected)
        if extra:
            errors.append(f"{label}에 예상하지 못한 값이 있어요: {sorted(extra)}")
        summary.append(f"{label}: " + ", ".join(f"{k} {counter[k]}" for k in expected))

    ok_cards = [c for c in cards if c["status"] == STATUS_OK]
    expect("유형", Counter(c["tag"] for c in cards), V4_EXPECTED_TAGS)
    expect("최종 상태", Counter(c["status"] for c in cards), V4_EXPECTED_STATUS)
    expect("카테고리", Counter(c["cat"] for c in cards), V4_EXPECTED_CATS)
    expect("우선순위(정상 건)", Counter(c["prio"] for c in ok_cards), V4_EXPECTED_PRIO)
    expect("난이도", Counter(c["difficulty"] for c in cards), V4_EXPECTED_DIFF)

    # 건별 정답 검사 (기존 검사와 같은 규칙)
    rule_checked = 0
    for c in cards:
        cid = c["card_id"]
        if c["cat"] not in config.CATEGORIES:
            errors.append(f"{cid}: 알 수 없는 카테고리 '{c['cat']}'")
        order = lookup_order(c["order"]) if c["order"] else None
        found = order is not None and order["result"] == "FOUND"
        facts = parse_flags(c["flags"])
        if c["status"] == STATUS_OK:
            engine, rule = priority_for(facts, order["amount"] if found else None, order["delay_days"] if found else None)
            rule_checked += 1
            if engine != c["prio"]:
                errors.append(f"{cid}: 규칙 코드 '{engine}' != 카드 '{c['prio']}' ({rule})")
            if c["order"] and not found:
                errors.append(f"{cid}: 정상 건의 주문번호 {c['order']}가 주문 DB에 없어요")
            if c["stage"]:
                errors.append(f"{cid}: 정상 건에 '멈추는 단계'가 적혀 있어요")
            if c["missing"] and not (facts.safety and not c["order"]):
                errors.append(f"{cid}: 정상 건인데 부족한 정보가 있어요 (안전 위험 우선 접수만 허용)")
            if str(c.get("db_status", "")) and found and str(c["db_status"]) != order["status"]:
                errors.append(f"{cid}: 엑셀의 DB 상태가 주문 DB와 달라요")
        elif c["status"] == STATUS_INS:
            if c["prio"]:
                errors.append(f"{cid}: 정보 부족 건인데 우선순위가 있어요")
            if c["missing"] != "주문번호" or c["stage"] != "분류·추출" or c["order"]:
                errors.append(f"{cid}: v4 정보 부족 건은 주문번호 없음(부족한 정보 '주문번호', 멈추는 단계 '분류·추출')이어야 해요")
        else:
            errors.append(f"{cid}: 알 수 없는 최종 상태 '{c['status']}'")
        if (c["safety"] == "Y") != facts.safety:
            errors.append(f"{cid}: 안전 위험 칸과 사실 태그(S)가 달라요")
        if facts.safety and (c["prio"] != "상" or (not c["order"] and c["missing"] != "주문번호")):
            errors.append(f"{cid}: 안전 위험 글은 상이고, 주문번호가 없으면 부족한 정보에 '주문번호'만 표시해야 해요")

        # 날짜 표현(보고용 분류)과 보조 열 기준은 작성 의도 메모에 적는다
        m = re.search(r"날짜 표현:\s*([^\s(/]+)", c.get("why", ""))
        kind = m.group(1) if m else ""
        if kind not in V4_DATE_KINDS:
            errors.append(f"{cid}: 날짜 표현 분류가 정해지지 않았어요('{kind or '없음 표시 없음'}') - 없음/절대/상대 중 하나로 정해 주세요")

        text = c["text"]
        if not text:
            who = "직접 작성" if cid in V4_DIRECT_CARDS else "AI 작성"
            errors.append(f"{cid}: 문장이 비어 있어요 ({who} 대기, 엑셀 {c['excel_row']}행)")
            continue
        if c["order"]:
            digits = re.sub(r"\D", "", c["order"])
            if digits not in re.findall(r"\d+", text):
                errors.append(f"{cid}: 정답 주문번호 {c['order']}가 문장에 없어요")
            elif not any(re.sub(r"\D", "", m) == digits for m in V4_ORDER_MARK.findall(text)):
                errors.append(f"{cid}: 주문번호 {digits} 앞에 'ORD'·'주문'·'주문번호' 표시가 없어요 "
                              f"(가이드 91~94행: 표시 없는 숫자는 주문번호로 보지 않음 → 정답과 어긋남)")
        elif V4_ORDER_MARK.search(text):
            errors.append(f"{cid}: 정답 주문번호가 없는 카드인데 문장에 주문번호 표기가 있어요")
        squashed = _squash(text)
        if not any(_squash(x) in squashed for x in [c["product"]] + PRODUCT_ALIASES.get(c["product"], [])):
            errors.append(f"{cid}: 정답 상품 '{c['product']}'(또는 정해진 줄임말)가 문장에 없어요 (상품명 오타 금지, V4-6)")
        if V4_MASK_VIOLATION.search(text):
            errors.append(f"{cid}: 마스킹 규칙 위반으로 보이는 전화번호·이메일·긴 숫자가 있어요")
    summary.append(f"규칙 코드 재계산: 정상 {rule_checked}건 확인")
    kinds = Counter()
    for c in cards:
        m = re.search(r"날짜 표현:\s*([^\s(/]+)", c.get("why", ""))
        kinds[m.group(1) if m else "표시 없음"] += 1
    summary.append("날짜 표현: " + ", ".join(f"{k} {v}" for k, v in kinds.items()))

    # 보조 열 '주문 특정 가능 여부' (R001~R006만, 상품명+구매일로 주문 DB를 다시 센다)
    orders = read_csv(config.ORDERS_CSV)
    aux_count: Counter = Counter()
    for c in cards:
        value = str(c.get("order_identifiable", "") or "").strip()
        if c["card_id"] not in V4_AUX_CARDS:
            if value:
                errors.append(f"{c['card_id']}: 보조 열은 R001~R006만 채워요 (현재 '{value}')")
            continue
        m = re.search(r"보조 열 기준:\s*(.+?)\s+(\d{4}-\d{2}-\d{2})", c.get("why", ""))
        if not m:
            errors.append(f"{c['card_id']}: 작성 의도 메모에 '보조 열 기준: 상품명 YYYY-MM-DD'가 없어요")
            continue
        n = sum(1 for o in orders if o["product_name"] == m.group(1) and o["order_date"] == m.group(2))
        computed = "가능" if n == 1 else "불가"
        aux_count[value] += 1
        if value != computed:
            errors.append(f"{c['card_id']}: 보조 열 '{value}' != 다시 센 값 '{computed}' ({m.group(1)} {m.group(2)} 주문 {n}건)")
        if c["status"] != STATUS_INS:
            errors.append(f"{c['card_id']}: 보조 열 대상은 정보 부족 카드여야 해요")
    expect("보조 열(주문 특정 가능 여부)", aux_count, V4_EXPECTED_AUX)

    # 작성자
    authors = Counter("직접" if c["card_id"] in V4_DIRECT_CARDS else "AI" for c in cards)
    wrong_author = [c["card_id"] for c in cards
                    if (c["card_id"] in V4_DIRECT_CARDS) != str(c["author"]).startswith("직접 작성")]
    if wrong_author:
        errors.append(f"작성자 칸이 설계와 달라요: {', '.join(wrong_author)}")
    waiting = [c["card_id"] for c in cards if not c["text"]]
    summary.append(f"작성: AI {authors['AI']}건 / 직접 {authors['직접']}건, 문장 비어 있음 {len(waiting)}건"
                   + (f" ({', '.join(waiting)})" if waiting else ""))

    # 겹침: v4끼리, few-shot·inquiries, 기존 270건(test 포함, 문장은 화면에 찍지 않고 카드ID만)
    texts = [(c["card_id"], c["text"]) for c in cards if c["text"]]
    others = [(f"fewshot {r['fs_id']}", r["text"]) for r in read_csv(config.FEWSHOT_CSV)]
    others += [(f"inquiries {r['inquiry_id']}", r["text"]) for r in read_csv(config.INQUIRIES_CSV)]
    others = [(name, text, "") for name, text in others]
    if V3_PATH.exists():
        others += [(f"기존 카드 {c['card_id']}", c["text"], c["split"]) for c in load_cards(V3_PATH) if c["text"]]
    overlap = 0
    for cid, text in texts:
        for name, other, other_split in others:
            ratio = difflib.SequenceMatcher(None, _norm(text), _norm(other)).ratio()
            if ratio >= SIMILARITY_LIMIT:
                errors.append(overlap_message(cid, "dev", name, other_split, ratio))  # test 카드는 ID 비공개
                overlap += 1
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            ratio = difflib.SequenceMatcher(None, _norm(texts[i][1]), _norm(texts[j][1])).ratio()
            if ratio >= SIMILARITY_LIMIT:
                errors.append(f"겹침: {texts[i][0]} ~ {texts[j][0]} (유사도 {ratio:.2f})")
                overlap += 1
    summary.append(f"겹침 검사: v4 문장 {len(texts)}건 x (few-shot·inquiries·기존 카드 {len(others)}문장 + v4끼리), 유사 문장 {overlap}건")
    return errors, summary


def validate_imp(cards: list[dict], path: Path) -> int:
    """판정용 카드 23건(eval/cards_imp.xlsx) 검사 (설계안 4-5-1 (2)). 보조 정답 eval/cards_imp_extra.csv(해시 고정)를 함께 본다."""
    from src.imp_extra import check_rows, load_extra
    errors: list[str] = []
    summary: list[str] = []
    extra = load_extra()  # 해시 기록과 다르면 여기서 멈춘다
    rows = [extra[c["card_id"]] for c in cards if c["card_id"] in extra]
    if [c["card_id"] for c in cards] != IMP_EXPECTED_IDS:
        errors.append("카드ID가 I01~I13, W1~W6, V031·V032·V033·V037 순서와 달라요")
    if any(c["split"] != "dev" for c in cards):
        errors.append("판정용 카드는 모두 dev여야 해요")

    def expect(label: str, counter: Counter, expected: dict) -> None:
        for k, n in expected.items():
            if counter[k] != n:
                errors.append(f"{label} '{k}'는 {n}건이어야 해요 (현재 {counter[k]})")
        extra_keys = set(counter) - set(expected)
        if extra_keys:
            errors.append(f"{label}에 예상하지 못한 값이 있어요: {sorted(extra_keys)}")
        summary.append(f"{label}: " + ", ".join(f"{k} {counter[k]}" for k in expected))

    expect("유형", Counter(c["tag"] for c in cards), IMP_EXPECTED_TAGS)
    expect("최종 상태", Counter(c["status"] for c in cards), IMP_EXPECTED_STATUS)
    expect("역할(보조 정답)", Counter(r["role"] for r in rows), IMP_EXPECTED_ROLES)

    # 보조 정답 값 = 메모·최종 정답 표, 부록 1.1 B 규칙 코드 재확인, A 카드 장부 검색, W 원문 해시 (src/imp_extra.check_rows)
    errors += check_rows(cards, rows)

    rule_checked = 0
    for c in cards:
        cid = c["card_id"]
        if c["cat"] not in config.CATEGORIES:
            errors.append(f"{cid}: 알 수 없는 카테고리 '{c['cat']}'")
        order = lookup_order(c["order"]) if c["order"] else None
        found = order is not None and order["result"] == "FOUND"
        facts = parse_flags(c["flags"])
        if c["status"] == STATUS_OK:
            engine, rule = priority_for(facts, order["amount"] if found else None, order["delay_days"] if found else None)
            rule_checked += 1
            if engine != c["prio"]:
                errors.append(f"{cid}: 규칙 코드 '{engine}' != 카드 '{c['prio']}' ({rule})")
            if not found:
                errors.append(f"{cid}: 정상 건의 주문번호 {c['order']}가 주문 DB에 없어요")
            if c["stage"] or c["missing"]:
                errors.append(f"{cid}: 정상 건에 멈추는 단계나 부족한 정보가 적혀 있어요")
            if str(c.get("db_status", "")) and found and str(c["db_status"]) != order["status"]:
                errors.append(f"{cid}: 엑셀의 DB 상태가 주문 DB와 달라요")
        elif c["status"] == STATUS_INS:
            if c["prio"] or c["order"] or c["missing"] != "주문번호" or c["stage"] != "분류·추출":
                errors.append(f"{cid}: 정보 부족 건은 우선순위·주문 없이 부족한 정보 '주문번호', 멈추는 단계 '분류·추출'이어야 해요")
        else:
            errors.append(f"{cid}: 알 수 없는 최종 상태 '{c['status']}'")
        if (c["safety"] == "Y") != facts.safety or facts.safety:
            errors.append(f"{cid}: 판정용 카드는 안전 위험이 없어야 해요 (칸과 사실 태그 확인)")
        text = c["text"]
        if not text:
            errors.append(f"{cid}: 문장이 비어 있어요")
            continue
        # 주문 칸은 기존 검사('정답 주문번호가 문장에 있어야') 대신 추출 정답 기준으로 본다(check_rows).
        # A 정상 카드(I01~I04)는 상품명+구매일로 장부를 찾아 정확히 1건 = 정답 주문인지 본다(check_rows).
        squashed = _squash(text)
        if not any(_squash(x) in squashed for x in [c["product"]] + PRODUCT_ALIASES.get(c["product"], [])):
            errors.append(f"{cid}: 정답 상품 '{c['product']}'(또는 정해진 줄임말)가 문장에 없어요")
        if V4_MASK_VIOLATION.search(text):
            errors.append(f"{cid}: 마스킹 규칙 위반으로 보이는 전화번호·이메일·긴 숫자가 있어요")
    summary.append(f"규칙 코드 재계산: 정상 {rule_checked}건 확인")
    summary.append(f"보조 정답: 추출 정답 null {sum(r['text_order'] == 'null' for r in rows)} / 번호 "
                   f"{sum(r['text_order'] != 'null' for r in rows)}, A 장부 후보 수 확인 {sum(1 for r in rows if r['purchase_date'])}건, "
                   f"W 원문 해시 {sum(1 for r in rows if r['text_sha256'])}건")

    # 겹침: few-shot·문의·golden·기존 270(test는 ID 비공개)·v4와, 그리고 판정용끼리. V0xx ↔ v4 R0xx 네 쌍만 의도한 짝
    texts = [(c["card_id"], c["text"]) for c in cards if c["text"]]
    others = [(f"fewshot {r['fs_id']}", r["text"], "", "") for r in read_csv(config.FEWSHOT_CSV)]
    others += [(f"inquiries {r['inquiry_id']}", r["text"], "", "") for r in read_csv(config.INQUIRIES_CSV)]
    others += [(f"golden {r['golden_id']}", r["text"], "", "") for r in read_csv(config.GOLDEN_CSV)]
    others += [(f"기존 카드 {c['card_id']}", c["text"], c["split"], c["card_id"]) for c in load_cards(V3_PATH) if c["text"]]
    others += [(f"v4 {c['card_id']}", c["text"], c["split"], c["card_id"]) for c in load_cards(V4_FINAL_PATH) if c["text"]]
    overlap, intended = 0, []
    for cid, text in texts:
        for name, other, other_split, other_id in others:
            ratio = difflib.SequenceMatcher(None, _norm(text), _norm(other)).ratio()
            if ratio >= SIMILARITY_LIMIT:
                if name.startswith("v4 ") and (cid, other_id) in IMP_INTENDED_PAIRS:
                    intended.append((cid, other_id, ratio))
                    continue
                errors.append(overlap_message(cid, "dev", name, other_split, ratio))  # test 카드는 ID 비공개
                overlap += 1
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            ratio = difflib.SequenceMatcher(None, _norm(texts[i][1]), _norm(texts[j][1])).ratio()
            if ratio >= SIMILARITY_LIMIT:
                errors.append(overlap_message(texts[i][0], "dev", texts[j][0], "dev", ratio))
                overlap += 1
    summary.append(f"겹침 검사: 판정용 {len(texts)}건 x (few-shot·문의·golden·기존 270·v4 {len(others)}문장 + 판정용끼리), "
                   f"유사 문장 {overlap}건, 의도한 짝 {len(intended)}쌍 ("
                   + ", ".join(f"{a}~{b} {r:.2f}" for a, b, r in intended) + ")")
    if {(a, b) for a, b, _ in intended} != IMP_INTENDED_PAIRS:
        errors.append("의도한 짝 4쌍(V031·V032·V033·V037 ↔ v4 R031·R032·R033·R037)이 모두 겹침으로 잡히지 않았어요")

    print(f"카드 {len(cards)}건 (판정용 imp, 모두 dev) - {path.name}")
    for line in summary:
        print(line)
    if errors:
        for e in errors:
            print(f"문제: {e}")
        print(f"FAIL: {len(errors)}개 문제를 고쳐 주세요.")
        return 1
    print("OK: 판정용 카드 검증 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
