"""판정용 카드(eval/cards_imp.xlsx) 보조 정답 파일 eval/cards_imp_extra.csv (설계안 4-5-1 (1), 2026-11-27 추가).

동결 카드에는 열을 더할 수 없어서, 채점에 필요한 값을 별도 파일에 둔다. 값은 새로 판단하지 않는다.
동결 카드의 '작성 의도 메모'(why 칸)에 이미 적힌 값과 유형(tag)을 코드로 옮긴다.

열
- card_id
- role              : 역할 (A판정 / B개선 / B대조 / B보완근거 / B경계 / B확인) - 유형 tag에서 옮긴다
- text_order        : 추출 정답 = 글에 적힌 주문번호 (메모 "추출 정답(글에 적힌 번호): …"). 없으면 null
- purchase_date     : 구매일 정답 (A 카드 중 메모에 'A-5(…)'가 있는 카드만, 예: 2026-11-19)
- ledger_candidates : 상품명+구매일로 주문 장부를 센 후보 수 (purchase_date가 있는 카드만)
- text_sha256       : W1~W6 문장의 sha256 (원문 고정 확인용, W 카드만)

사용법 (프로젝트 폴더에서)
    python -m src.imp_extra --build         # 메모에서 값을 옮겨 파일을 만든다 (이미 있으면 멈춤)
    python -m src.imp_extra --check         # 파일 값이 메모·최종 정답 표·장부와 같은지 검사 (해시 기록 전에도 가능)
    python -m src.imp_extra --record-hash   # 검사 통과 후 해시를 기록해 고정한다 (이미 기록이 있으면 멈춤)
채점 코드는 load_extra()로 읽는다. 해시 기록이 없거나 파일 해시가 기록과 다르면 멈춘다.
"""
import argparse
import csv
import hashlib
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from src import config
from src.data_io import read_csv

EXTRA_PATH = config.EVAL_DIR / "cards_imp_extra.csv"
EXTRA_SHA_PATH = config.EVAL_DIR / "cards_imp_extra.sha256.txt"
CARDS_IMP_PATH = config.EVAL_DIR / "cards_imp.xlsx"
TEXT_DRAFT_PATH = config.EVAL_DIR / "IMP_TEXT_DRAFT.md"
COLUMNS = ["card_id", "role", "text_order", "purchase_date", "ledger_candidates", "text_sha256"]

ROLE_BY_TAG = {"IA1": "A판정", "IA2": "A판정", "IA3": "A판정", "IA4": "A판정", "IB1": "B개선", "IB2": "B개선",
               "IB3": "B대조", "IB4": "B경계", "IB5": "B보완근거", "IBV": "B확인"}
ROLE_ORDER = ["A판정", "B개선", "B대조", "B경계", "B보완근거", "B확인"]
ROLE_LABEL = {"A판정": "A 판정(10)", "B개선": "B 개선 가능(4: W1·W3·W4·W5)", "B대조": "B 대조(W6)", "B경계": "B 경계(I11~I13)",
              "B보완근거": "B 보완 근거(W2, 판정 제외)", "B확인": "B 규칙 확인용(4, 판정 제외)"}
WEEKDAYS = "월화수목금토일"


# ------------------------------------------------------------------ 메모에서 값 옮기기 -----
def memo_text_order(why: str) -> str | None:
    m = re.search(r"추출 정답\(글에 적힌 번호\):\s*(null|ORD-\d{4})", why)
    return m.group(1) if m else None


def resolve_a5(expr: str, ref: date | None = None) -> date | None:
    """부록 A-5 날짜 표현 → 실제 날짜 (기준일 config.REFERENCE_DATE). 메모의 값을 다시 확인하는 데만 쓴다."""
    ref = ref or date.fromisoformat(config.REFERENCE_DATE)
    expr = expr.strip()
    m = re.fullmatch(r"(\d{1,2})월\s*(\d{1,2})일", expr) or re.fullmatch(r"(\d{1,2})[/.](\d{1,2})", expr)
    if m:
        return date(ref.year, int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r"(?:이번\s*달\s*)?(\d{1,2})일", expr)
    if m:
        d = int(m.group(1))
        return date(ref.year, ref.month, d) if d <= ref.day else None
    m = re.fullmatch(r"지난달\s*(\d{1,2})일", expr)
    if m:
        return date(ref.year, ref.month - 1, int(m.group(1)))
    if expr == "어제":
        return ref - timedelta(days=1)
    if expr in ("그저께", "그제"):
        return ref - timedelta(days=2)
    m = re.fullmatch(r"(\d+)일\s*전", expr)
    if m:
        return ref - timedelta(days=int(m.group(1)))
    m = re.fullmatch(r"(지난주|이번\s*주)\s*([월화수목금토일])요일", expr)
    if m:
        this_monday = ref - timedelta(days=ref.weekday())
        monday = this_monday - timedelta(days=7) if m.group(1) == "지난주" else this_monday
        d = monday + timedelta(days=WEEKDAYS.index(m.group(2)))
        return d if d <= ref else None
    return None


def memo_purchase_date(why: str) -> tuple[str | None, str | None]:
    """(메모에서 읽은 구매일, 메모의 날짜 표현을 A-5로 다시 계산한 날짜). A-5 표시가 없으면 (None, None)."""
    m = re.search(r"A-5\(([^)]*)\)", why)
    if not m:
        return None, None
    inner = m.group(1)
    expr = re.split(r"[=,]", inner)[0].strip()
    resolved = resolve_a5(expr)
    eq = re.search(r"=(\d{2})-(\d{2})", inner)
    year = config.REFERENCE_DATE[:4]
    written = f"{year}-{eq.group(1)}-{eq.group(2)}" if eq else (resolved.isoformat() if resolved else None)
    return written, (resolved.isoformat() if resolved else None)


def memo_candidates(why: str) -> int | None:
    if re.search(r"→A-1", why):
        return 1
    m = re.search(r"A-2\(후보 (\d+)건\)", why)
    return int(m.group(1)) if m else None


def ledger_matches(product: str, purchase_date: str) -> list[str]:
    return [o["order_id"] for o in read_csv(config.ORDERS_CSV)
            if o["product_name"] == product and o["order_date"] == purchase_date]


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_rows(cards: list[dict]) -> list[dict]:
    rows = []
    for c in cards:
        why = c.get("why", "")
        text_order = memo_text_order(why)
        pdate, _ = memo_purchase_date(why) if c["tag"].startswith("IA") else (None, None)
        rows.append({
            "card_id": c["card_id"], "role": ROLE_BY_TAG.get(c["tag"], ""),
            "text_order": text_order or "",
            "purchase_date": pdate or "",
            "ledger_candidates": str(len(ledger_matches(c["product"], pdate))) if pdate else "",
            "text_sha256": text_sha(c["text"]) if c["card_id"].startswith("W") else "",
        })
    return rows


# ------------------------------------------------------------- 부록 1.1 B 규칙 (코드 재확인) -----
V2_MARK = re.compile(r"(?:ORD[-\s]?|주문\s*번호\s*:?\s*|주문\s*)(\d{4})(?!\d)", re.I)
EXCLUDED_WORDS = {"주민번호", "주민", "주소", "주차", "주차번호", "주택", "주말", "주간", "주일", "주기", "주가", "주식", "주유", "주행",
                  "질문", "방문", "공문", "논문", "신문", "영문", "전문",
                  "주변", "주의", "주인", "주제", "주요", "주로", "주방", "주연", "주장", "주사", "주석", "주어", "주스",
                  "소문", "정문", "후문", "대문", "창문", "한문", "성문"}
UNITS = ("원", "개", "일", "시", "분", "년", "월", "mah", "%", "kg", "g", "번째", "차")
PRODUCT_WORDS = sorted({p for p, _ in config.PRODUCTS.values()} | {"이어폰", "스피커", "키보드", "체중계", "충전기", "케이블", "워치",
                                                                   "배터리", "스마트워치", "보조배터리"}, key=len, reverse=True)


def _typo_mark(word: str) -> bool:
    """부록 B-2 ㉮·㉯: '주문번호'에서 한 음절이 바뀌었거나 빠진 말, '주문'에서 한 음절이 바뀐 말. 실제 낱말은 제외."""
    w = re.sub(r"\s+", "", word)
    if w in EXCLUDED_WORDS or w in ("주문번호", "주문"):
        return False
    base = "주문번호"
    if len(w) == 4 and sum(a != b for a, b in zip(w, base)) == 1:
        return True
    if len(w) == 3 and any(base[:i] + base[i + 1:] == w for i in range(4)):
        return True
    return len(w) == 2 and sum(a != b for a, b in zip(w, "주문")) == 1


def addendum_b_order(text: str) -> str | None:
    """부록 1.1 B 규칙을 코드로 다시 적용해 '글에 적힌 주문번호'(추출 정답)를 구한다. 판정용 카드 검증에만 쓴다."""
    marked = [m.group(1) for m in V2_MARK.finditer(text)]
    if not ("주민번호" in text or "주민" in text):  # B-2 표의 주민번호: 이 말이 있으면 어떤 숫자도 B-2로 잡지 않는다
        for m in re.finditer(r"([가-힣]+)\s?(\d{4})(?!\d)", text):
            if _typo_mark(m.group(1)):
                marked.append(m.group(2))
    if marked:  # B-1 ④: 표시가 붙은 번호가 있으면 그것이 정답
        return f"ORD-{marked[0]}"
    for m in re.finditer(r"(?<![\d])(\d{4})(?!\d)", text):
        start, end = m.span()
        before, after = text[:start], text[end:]
        # ③ 단위·날짜·시각 모양·모델명 일부
        if re.match(r"\s?(" + "|".join(re.escape(u) for u in UNITS) + r")", after, re.I) and not re.match(r"\s?(" + "|".join(PRODUCT_WORDS) + ")", after, re.I):
            continue
        if re.search(r"\d[/.:\-]$", before) or re.match(r"[/.:\-]\d", after):
            continue
        if re.search(r"[A-Za-z]$", before) or re.match(r"[A-Za-z]", after):
            continue
        # ⑤ 제외 낱말 바로 뒤
        prev = re.search(r"([가-힣]+)\s?$", before)
        if prev and prev.group(1) in EXCLUDED_WORDS:
            continue
        # ② 글 맨 앞 또는 상품명 바로 앞
        at_start = before.strip() == ""
        before_product = bool(re.match(r"\s?(" + "|".join(re.escape(p) for p in PRODUCT_WORDS) + ")", after, re.I))
        if at_start or before_product:
            return f"ORD-{m.group(1)}"
    return None


# ------------------------------------------------------------------ 검사 -----
def draft_table() -> dict[str, dict]:
    """eval/IMP_TEXT_DRAFT.md 최종 정답 표(추출 정답 칸)와 W 원문 표를 읽는다."""
    out: dict[str, dict] = {}
    for line in TEXT_DRAFT_PATH.read_text(encoding="utf-8").splitlines():
        cells = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(cells) >= 11 and re.fullmatch(r"I\d{2}|W\d|확인-R\d{3}", cells[0]):
            cid = cells[0].replace("확인-R", "V")
            out.setdefault(cid, {}).setdefault("text_order", cells[7])  # 맨 앞의 최종 정답 표만 쓴다
        elif len(cells) >= 3 and re.fullmatch(r"W\d", cells[0]) and "text_order" in out.get(cells[0], {}) and "text" not in out[cells[0]]:
            out[cells[0]]["text"] = cells[1]
    return out


def check_rows(cards: list[dict], rows: list[dict]) -> list[str]:
    """보조 정답 파일의 값이 메모·최종 정답 표·장부·원문과 같은지 검사한다. 문제 목록을 돌려준다."""
    errors = []
    by_id = {r["card_id"]: r for r in rows}
    if [r["card_id"] for r in rows] != [c["card_id"] for c in cards]:
        errors.append("보조 정답 파일의 카드ID 순서가 카드 파일과 달라요")
    table = draft_table()
    for c in cards:
        cid, why = c["card_id"], c.get("why", "")
        r = by_id.get(cid)
        if r is None:
            errors.append(f"{cid}: 보조 정답 파일에 없어요")
            continue
        if r["role"] != ROLE_BY_TAG.get(c["tag"]):
            errors.append(f"{cid}: 역할 '{r['role']}' != 유형 {c['tag']}의 역할")
        memo = memo_text_order(why)
        if memo is None or r["text_order"] != memo:
            errors.append(f"{cid}: 추출 정답 '{r['text_order']}' != 메모 '{memo}'")
        if table.get(cid, {}).get("text_order") != r["text_order"]:
            errors.append(f"{cid}: 추출 정답 '{r['text_order']}' != 최종 정답 표 '{table.get(cid, {}).get('text_order')}'")
        b = addendum_b_order(c["text"]) or "null"
        if b != r["text_order"]:
            errors.append(f"{cid}: 부록 1.1 B 규칙 코드 재확인 '{b}' != 추출 정답 '{r['text_order']}'")
        if r["text_order"] != "null":
            if r["text_order"][4:] not in re.findall(r"\d+", c["text"]):
                errors.append(f"{cid}: 추출 정답 {r['text_order']}의 숫자가 문장에 없어요")
            if c["status"] == "ok" and r["text_order"] != c["order"]:
                errors.append(f"{cid}: 추출 정답 {r['text_order']} != 정답 주문 {c['order']}")
        written, resolved = memo_purchase_date(why) if c["tag"].startswith("IA") else (None, None)
        if (written or "") != r["purchase_date"]:
            errors.append(f"{cid}: 구매일 '{r['purchase_date']}' != 메모 '{written}'")
        if written and resolved != written:
            errors.append(f"{cid}: 메모의 구매일 {written}이 날짜 표현을 A-5로 다시 계산한 값 {resolved}과 달라요")
        if r["purchase_date"]:
            found = ledger_matches(c["product"], r["purchase_date"])
            if str(len(found)) != r["ledger_candidates"] or memo_candidates(why) != len(found):
                errors.append(f"{cid}: 장부 후보 수 {len(found)} / 파일 {r['ledger_candidates']} / 메모 {memo_candidates(why)} 불일치")
            if c["tag"] == "IA1" and found != [c["order"]]:
                errors.append(f"{cid}: 상품명+구매일로 찾은 주문 {found} != 정답 주문 {c['order']} (정확히 1건이어야 함)")
        elif c["tag"] in ("IA1", "IA2", "IA3"):
            errors.append(f"{cid}: A 카드인데 구매일이 없어요")
        if cid.startswith("W"):
            if r["text_sha256"] != text_sha(c["text"]):
                errors.append(f"{cid}: 문장 해시가 기록과 달라요 (원문이 바뀜)")
            if table.get(cid, {}).get("text") != c["text"]:
                errors.append(f"{cid}: 문장이 수신 원문(IMP_TEXT_DRAFT.md W 표)과 달라요")
        elif r["text_sha256"]:
            errors.append(f"{cid}: W 카드가 아닌데 문장 해시가 있어요")
    return errors


# ------------------------------------------------------------------ 파일 읽기·쓰기 -----
def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_rows(path: Path = EXTRA_PATH) -> list[dict]:
    return read_csv(path)


def recorded_sha() -> str | None:
    if not EXTRA_SHA_PATH.exists():
        return None
    for line in EXTRA_SHA_PATH.read_text(encoding="utf-8").splitlines():
        m = re.match(r"([0-9a-f]{64})\s+cards_imp_extra\.csv", line)
        if m:
            return m.group(1)
    return None


_CACHE: dict[str, dict] | None = None


def load_extra() -> dict[str, dict]:
    """채점용. 해시 기록과 파일 해시가 같을 때만 읽는다(다르면 멈춘다)."""
    global _CACHE
    if _CACHE is None:
        rec = recorded_sha()
        if rec is None:
            raise RuntimeError(f"{EXTRA_SHA_PATH.name}에 해시 기록이 없어요. 보조 정답 파일은 해시를 기록(고정)한 뒤에만 씁니다.")
        actual = file_sha(EXTRA_PATH)
        if actual != rec:
            raise RuntimeError(f"{EXTRA_PATH.name} 해시 {actual[:12]}…가 기록 {rec[:12]}…와 달라요. 채점을 멈춥니다.")
        _CACHE = {r["card_id"]: r for r in read_rows()}
    return _CACHE


def extra_for(card: dict) -> dict | None:
    """판정용 카드(card_set imp)일 때만 보조 정답을 돌려준다. 그 밖의 카드는 None (기존 채점 그대로)."""
    if card.get("card_set") != "imp":
        return None
    row = load_extra().get(card["card_id"])
    if row is None:
        raise RuntimeError(f"{card['card_id']}: 보조 정답 파일에 없는 판정용 카드예요")
    return row


def main() -> int:
    from src.validate_cards import load_cards
    parser = argparse.ArgumentParser()
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--build", action="store_true")
    g.add_argument("--check", action="store_true")
    g.add_argument("--record-hash", action="store_true")
    args = parser.parse_args()
    cards = load_cards(CARDS_IMP_PATH)
    if args.build:
        if EXTRA_PATH.exists():
            print(f"{EXTRA_PATH.name}이 이미 있어요. 덮어쓰지 않습니다.")
            return 1
        rows = build_rows(cards)
        with open(EXTRA_PATH, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(rows)
        print(f"만듦: {EXTRA_PATH} ({len(rows)}줄)")
        return 0
    rows = read_rows()
    errors = check_rows(cards, rows)
    roles = {}
    for r in rows:
        roles[r["role"]] = roles.get(r["role"], 0) + 1
    print(f"보조 정답 {len(rows)}줄, 역할: " + ", ".join(f"{k} {roles.get(k, 0)}" for k in ROLE_ORDER))
    print(f"추출 정답 null {sum(r['text_order'] == 'null' for r in rows)} / 번호 {sum(r['text_order'] != 'null' for r in rows)}, "
          f"구매일 있는 카드 {sum(bool(r['purchase_date']) for r in rows)}, W 문장 해시 {sum(bool(r['text_sha256']) for r in rows)}")
    print(f"파일 sha256 {file_sha(EXTRA_PATH)}")
    for e in errors:
        print(f"문제: {e}")
    if errors:
        print(f"FAIL: {len(errors)}개")
        return 1
    print("OK: 메모·최종 정답 표·부록 1.1 B 규칙 재확인·장부·W 원문과 모두 같음")
    if args.record_hash:
        if EXTRA_SHA_PATH.exists():
            print(f"{EXTRA_SHA_PATH.name}이 이미 있어요. 덮어쓰지 않습니다.")
            return 1
        EXTRA_SHA_PATH.write_text(
            "# 판정용 보조 정답(cards_imp_extra.csv) 고정 기록 2026-11-27 (사용자 승인: 평가 코드 보완 4-5-1). 이후 수정 금지\n"
            f"{file_sha(EXTRA_PATH)}  cards_imp_extra.csv\n"
            f"{file_sha(CARDS_IMP_PATH)}  cards_imp.xlsx (값을 옮겨 온 동결 카드)\n", encoding="utf-8")
        print(f"해시 기록: {EXTRA_SHA_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
