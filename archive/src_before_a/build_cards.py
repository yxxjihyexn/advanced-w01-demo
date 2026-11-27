"""정답 카드 150행을 엑셀(eval/cards_v1.xlsx)로 만든다.

사용법:
    python -m src.build_cards            # 엑셀 생성. 이미 파일이 있으면 덮어쓰지 않고 멈춘다.
    python -m src.build_cards --force    # 덮어쓰기 (엑셀에 직접 쓴 문장이 사라지므로 주의)

만들기 전에 규칙 코드(gold_rules)로 우선순위를 따로 계산해서, 카드에 적은 우선순위와 다르면 파일을 만들지 않는다.
"""
import argparse
import sys
from collections import Counter

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from src import config
from src.cards_spec import TAG_ORDER, TAGS, build_cards
from src.gold_rules import parse_flags, priority_for
from src.order_lookup import lookup_order

XLSX_PATH = config.EVAL_DIR / "cards_v1.xlsx"
CARD_SHEET = "카드"

# (키, 엑셀 헤더, 너비)
COLUMNS = [
    ("card_id", "카드ID", 9),
    ("write_status", "작성 상태", 13),
    ("split", "분할", 7),
    ("difficulty", "난이도", 8),
    ("tag", "유형코드", 8),
    ("tag_name", "유형", 24),
    ("typ", "글 종류", 8),
    ("ch", "채널", 9),
    ("text", "문장 (여기에 쓰세요)", 62),
    ("instr", "★ 작성 지시 (직접 쓰실 건)", 58),
    ("why", "작성 의도 메모", 40),
    ("cat", "정답 카테고리", 11),
    ("status", "정답 최종 상태", 16),
    ("stage", "멈추는 단계", 11),
    ("missing", "부족한 정보", 18),
    ("order", "정답 주문번호", 11),
    ("product", "정답 상품", 14),
    ("safety", "안전 위험", 8),
    ("prio", "정답 우선순위", 9),
    ("prio_rule", "우선순위 규칙(코드 계산)", 32),
    ("flags", "사실 태그", 13),
    ("db_status", "DB 상태", 10),
    ("db_amount", "DB 결제금액", 11),
    ("db_delay", "DB 지연일", 8),
    ("engine", "코드 계산 우선순위", 11),
    ("pick", "검수(review_pick)", 10),
    ("source_id", "원래 골든 ID", 10),
    ("author", "작성자", 9),
    ("card_set", "카드 세트", 8),   # v1 = 기존 150건, v2 = 추가 60건 (v1 파일에는 이 열이 없고, 읽을 때 v1로 본다)
]
LABEL_TO_KEY = {label: key for key, label, _ in COLUMNS}

STATUS_OK = "ok"
AI_DESIGN_AUTHOR = "AI(유형 설계 기반)"  # v3 카드 60건의 작성자 표기
AI_STYLE_AUTHOR = "AI(사용자 샘플 스타일 기반)"  # v2 카드 중 사용자가 준 스타일 샘플을 보고 AI가 쓴 10건의 작성자 표기
STATUS_INS = "insufficient_info"

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
USER_FILL = PatternFill("solid", fgColor="FFF2CC")
USER_INSTR_FILL = PatternFill("solid", fgColor="FFD966")
PICK_FILL = PatternFill("solid", fgColor="DDEBF7")
RED_SIDE = Side(style="thick", color="C00000")
THIN_SIDE = Side(style="thin", color="BFBFBF")


def derive_rows(cards: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """카드 정의에 DB 정보와 규칙 코드 계산값을 붙인다. (행 목록, 규칙 불일치 목록)을 돌려준다."""
    rows, mismatches = [], []
    for c in (build_cards() if cards is None else cards):
        facts = parse_flags(c["flags"])
        order = lookup_order(c["order"]) if c["order"] else None
        found = order is not None and order["result"] == "FOUND"
        amount = order["amount"] if found else None
        delay = order["delay_days"] if found else None

        engine, rule = ("", "")
        if c["status"] == "ok":
            engine, rule = priority_for(facts, amount, delay)
            if engine != c["prio"]:
                mismatches.append(f"{c['card_id']} [{c['tag']}] 사람이 정한 '{c['prio']}' != 코드 계산 '{engine}' ({rule}) / {c['why']}")
        rows.append({
            **c,
            "status": STATUS_OK if c["status"] == "ok" else STATUS_INS,
            "safety": "Y" if facts.safety else "N",
            "prio_rule": rule,
            "db_status": order["status"] if found else ("없음" if c["order"] else ""),
            "db_amount": amount if found else "",
            "db_delay": delay if (found and delay is not None) else "",
            "engine": engine,
            "pick": "Y" if c["pick"] else "",
            "write_status": ("★ 작성 필요" if c["author"] == "사용자" and not c["text"] else
                             ("사용자 작성" if c["author"] == "사용자" else "작성됨")),
        })
    return rows, mismatches


def answer_summary(r: dict) -> str:
    state = "정상" if r["status"] == STATUS_OK else f"정보 부족({r['missing']})"
    order = r["order"] or "주문번호 없음(null)"
    prio = r["prio"] or "-"
    return f"{r['cat']} / {state} / {order} / 우선순위 {prio}"


def _style_header(ws, ncols: int) -> None:
    for col in range(1, ncols + 1):
        cell = ws.cell(row=1, column=col)
        cell.fill = HEADER_FILL
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32


def write_card_sheet(wb: Workbook, rows: list[dict]) -> None:
    ws = wb.active
    ws.title = CARD_SHEET
    ws.append([label for _, label, _ in COLUMNS])
    _style_header(ws, len(COLUMNS))
    wrap_keys = {"text", "instr", "why", "tag_name", "prio_rule"}
    keys = [k for k, _, _ in COLUMNS]
    for i, r in enumerate(rows, start=2):
        ws.append([r.get(k, "") for k in keys])
        user_blank = r["author"] == "사용자" and not r["text"]
        for j, key in enumerate(keys, start=1):
            cell = ws.cell(row=i, column=j)
            cell.alignment = Alignment(vertical="top", wrap_text=key in wrap_keys)
            if r["author"] == "사용자":
                cell.fill = USER_FILL
            if key in ("write_status", "card_id") and user_blank:
                cell.font = Font(bold=True, color="C00000")
            if key == "text" and user_blank:
                cell.border = Border(left=RED_SIDE, right=RED_SIDE, top=RED_SIDE, bottom=RED_SIDE)
            if key == "instr" and r["author"] == "사용자":
                cell.fill = USER_INSTR_FILL
                cell.font = Font(bold=True, color="7F1D1D")
            if key == "pick" and r["pick"]:
                cell.fill = PICK_FILL
                cell.font = Font(bold=True)
        ws.row_dimensions[i].height = 62 if r["author"] == "사용자" else 34
    for j, (_, _, width) in enumerate(COLUMNS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=j).column_letter].width = width
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions


def write_user_sheet(wb: Workbook, rows: list[dict]) -> list[tuple[int, str]]:
    ws = wb.create_sheet("내가 쓸 10건")
    ws.append(["순번", "엑셀 행(카드 시트)", "카드ID", "분할", "유형", "정답 요약", "작성 지시"])
    _style_header(ws, 7)
    located = []
    n = 0
    for excel_row, r in enumerate(rows, start=2):
        if r["author"] != "사용자":
            continue
        n += 1
        located.append((excel_row, r["card_id"]))
        ws.append([n, excel_row, r["card_id"], r["split"], f"{r['tag']} {r['tag_name']}", answer_summary(r), r["instr"]])
        for j in range(1, 8):
            cell = ws.cell(row=n + 1, column=j)
            cell.fill = USER_FILL
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        ws.row_dimensions[n + 1].height = 78
    for col, width in zip("ABCDEFG", (6, 12, 9, 7, 26, 44, 90)):
        ws.column_dimensions[col].width = width
    return located


def write_review_sheet(wb: Workbook, rows: list[dict]) -> int:
    ws = wb.create_sheet("검수 20건")
    ws.append(["순번", "엑셀 행(카드 시트)", "카드ID", "분할", "유형", "문장", "정답 요약", "확인할 점", "검수 결과(맞음/수정)", "수정 의견"])
    _style_header(ws, 10)
    n = 0
    for excel_row, r in enumerate(rows, start=2):
        if not r["pick"]:
            continue
        n += 1
        ws.append([n, excel_row, r["card_id"], r["split"], f"{r['tag']} {r['tag_name']}", r["text"], answer_summary(r),
                   "문장이 자연스러운가? 정답(카테고리·최종 상태·주문번호·우선순위)이 가이드 v2와 맞는가?", "", ""])
        for j in range(1, 11):
            ws.cell(row=n + 1, column=j).alignment = Alignment(vertical="top", wrap_text=True)
        ws.row_dimensions[n + 1].height = 62
    for col, width in zip("ABCDEFGHIJ", (6, 12, 9, 7, 26, 60, 44, 40, 18, 30)):
        ws.column_dimensions[col].width = width
    return n


def _table(ws, title: str, header: list[str], body: list[list], start_row: int) -> int:
    ws.cell(row=start_row, column=1, value=title).font = Font(bold=True, size=12)
    r = start_row + 1
    for j, h in enumerate(header, start=1):
        cell = ws.cell(row=r, column=j, value=h)
        cell.fill = HEADER_FILL
        cell.font = Font(bold=True, color="FFFFFF")
    for line in body:
        r += 1
        for j, v in enumerate(line, start=1):
            ws.cell(row=r, column=j, value=v)
    return r + 2


def write_distribution_sheet(wb: Workbook, rows: list[dict]) -> None:
    ws = wb.create_sheet("분포")
    ws.column_dimensions["A"].width = 30
    for col in "BCDEFGH":
        ws.column_dimensions[col].width = 12
    count = Counter
    r = 1
    # 난이도 x 분할
    diff = count((x["difficulty"], x["split"]) for x in rows)
    body = [[d, diff[(d, "dev")], diff[(d, "test")], diff[(d, "dev")] + diff[(d, "test")]] for d in ("쉬움", "보통", "어려움")]
    body.append(["합계", sum(b[1] for b in body), sum(b[2] for b in body), len(rows)])
    r = _table(ws, "난이도 x 분할", ["난이도", "dev", "test", "합계"], body, r)
    # 최종 상태 x 분할
    st = count((x["status"], x["split"]) for x in rows)
    body = [[("정상(스코어링 대상)" if s == STATUS_OK else "정보 부족(답변 불가)"), st[(s, "dev")], st[(s, "test")],
             st[(s, "dev")] + st[(s, "test")]] for s in (STATUS_OK, STATUS_INS)]
    r = _table(ws, "최종 상태 x 분할", ["최종 상태", "dev", "test", "합계"], body, r)
    # 유형별
    tag = count((x["tag"], x["split"]) for x in rows)
    ins = count(x["tag"] for x in rows if x["status"] == STATUS_INS)
    body = []
    for t in TAG_ORDER:
        d, n = tag[(t, "dev")], tag[(t, "test")]
        body.append([f"{t} {TAGS[t][1]}", TAGS[t][0], d, n, d + n, ins[t]])
    r = _table(ws, "유형별", ["유형", "난이도", "dev", "test", "합계", "정보 부족"], body, r)
    # 카테고리 x 분할
    cat = count((x["cat"], x["split"]) for x in rows)
    body = [[c, cat[(c, "dev")], cat[(c, "test")], cat[(c, "dev")] + cat[(c, "test")]] for c in config.CATEGORIES]
    r = _table(ws, "정답 카테고리 x 분할", ["카테고리", "dev", "test", "합계"], body, r)
    # 우선순위 x 분할 (정상 건만)
    pr = count((x["prio"], x["split"]) for x in rows if x["status"] == STATUS_OK)
    body = [[p, pr[(p, "dev")], pr[(p, "test")], pr[(p, "dev")] + pr[(p, "test")]] for p in config.PRIORITY_LABELS]
    r = _table(ws, "정답 우선순위 x 분할 (정상 건만)", ["우선순위", "dev", "test", "합계"], body, r)
    # 기타 집계
    info_no_order = [x for x in rows if "I" in x["flags"].split() and not x["order"] and x["status"] == STATUS_OK]
    info_rule = [x for x in info_no_order if x["cat"] in ("배송", "품질", "환불·교환")]
    body = [
        ["사람 검수(review_pick)", sum(1 for x in rows if x["pick"])],
        ["직접 쓰실 건(작성자=사용자)", sum(1 for x in rows if x["author"] == "사용자")],
        ["기존 골든 포함 건수", sum(1 for x in rows if x["source_id"])],
        ["주문번호 없는 정보·절차 문의(정상 처리 대상)", len(info_no_order)],
        ["  그중 파이프라인의 '주문번호 필수 카테고리' 규칙에 걸릴 수 있는 건", len(info_rule)],
    ]
    _table(ws, "기타 집계", ["항목", "건수"], body, r)


def write_guide_sheet(wb: Workbook, located: list[tuple[int, str]]) -> None:
    ws = wb.create_sheet("안내", 0)
    ws.column_dimensions["A"].width = 120
    lines = [
        "정답 카드 150행 (평가셋 v1) - 가이드 v2 기준",
        "",
        "[읽는 법]",
        "- '카드' 시트: 한 줄이 평가셋 1건입니다. 정답(카테고리, 최종 상태, 주문번호, 우선순위)을 먼저 정하고 문장을 거기에 맞춰 썼습니다.",
        "- 우선순위는 사람이 정한 값('정답 우선순위')과 규칙 코드가 따로 계산한 값('코드 계산 우선순위')이 같은 건만 들어 있습니다.",
        "- '분할': dev(튜닝용 100건), test(마지막 확인용 50건). 튜닝은 dev만 보고, test는 마지막 확인에만 씁니다.",
        "- 최종 상태: ok = 정상(스코어링 대상), insufficient_info = 정보 부족으로 멈춰야 하는 글.",
        "  안전 위험 글은 주문번호가 없어도 ok(우선 접수, 상)이고 '부족한 정보'에 주문번호만 표시합니다.",
        "- '정답 주문번호'가 비어 있으면 null입니다. (주문번호가 없거나, 번호를 인용만 했거나, 읽을 수 없는 번호)",
        "- '멈추는 단계'가 '주문 조회'이면 번호는 있는데 주문 DB에 없는 글입니다. 그 밖의 정보 부족은 '분류·추출'(둘 중 어디서든 멈추면 맞음)입니다.",
        "- 상품은 카탈로그 이름이 정답입니다. 글에 '스피커'처럼 줄여 써도 같은 상품으로 봅니다(평가 때 포함 관계로 비교).",
        "",
        "[색]",
        "- 노란 줄 + 빨간 테두리 문장 칸: 직접 쓰실 건입니다. '★ 작성 지시' 칸의 정답과 요령을 보고 문장을 써 주세요.",
        "- 파란 '검수(review_pick)' 칸: 사람 검수 20건입니다. '검수 20건' 시트에 문장과 정답을 모아 두었습니다.",
        "",
        "[직접 쓰실 10건의 위치 (카드 시트의 엑셀 행)]",
    ]
    for excel_row, card_id in located:
        lines.append(f"- {excel_row}행 : {card_id}")
    lines += [
        "",
        "[주의]",
        "- 이 엑셀은 같은 이름으로 다시 만들면 덮어쓰이지 않도록 막아 두었습니다. 문장을 쓰신 뒤에는 이 파일을 평가셋의 원본으로 씁니다.",
        "- 직접 쓰신 문장은 그대로 평가셋에 들어갑니다. 쓰신 뒤 정답이 달라지게 되면(예: 번호를 빼먹음) 알려 주세요.",
        "- 한 글에 번호가 여러 개일 때는 '고객이 지금 문제를 제기하는 주문'이 정답이고, 인용만 한 번호는 null입니다(가이드 v2 참고).",
    ]
    for i, line in enumerate(lines, start=1):
        cell = ws.cell(row=i, column=1, value=line)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        if i == 1:
            cell.font = Font(bold=True, size=14)
        elif line.startswith("["):
            cell.font = Font(bold=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="정답 카드 엑셀 만들기")
    parser.add_argument("--force", action="store_true", help="이미 있는 파일을 덮어쓴다")
    args = parser.parse_args()

    rows, mismatches = derive_rows()
    if mismatches:
        print("규칙 코드가 계산한 우선순위와 카드의 우선순위가 다릅니다. 파일을 만들지 않습니다.")
        for m in mismatches:
            print(f"  - {m}")
        return 1

    if XLSX_PATH.exists() and not args.force:
        print(f"이미 있어서 만들지 않았어요: {XLSX_PATH}")
        print("(직접 쓰신 문장이 사라질 수 있어 덮어쓰지 않습니다. 정말 다시 만들려면 --force)")
        return 1

    wb = Workbook()
    write_card_sheet(wb, rows)
    located = write_user_sheet(wb, rows)
    picks = write_review_sheet(wb, rows)
    write_distribution_sheet(wb, rows)
    write_guide_sheet(wb, located)
    wb.save(XLSX_PATH)

    print(f"만들었어요: {XLSX_PATH}")
    print(f"카드 {len(rows)}행 / 직접 쓰실 건 {len(located)}건 / 검수 {picks}건")
    print("직접 쓰실 10건 (카드 시트의 엑셀 행):")
    for excel_row, card_id in located:
        print(f"  {excel_row}행  {card_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
