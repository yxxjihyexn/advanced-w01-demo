"""평가셋 v4(40건, R001~R040) 엑셀 만들기. 설계: eval/V4_DESIGN.md

사용법:
    python -m src.build_cards_v4            # 초안 eval/cards_v4_draft.xlsx 만들기 (몇 번이든 다시 만들 수 있음, orders.csv는 건드리지 않음)
    python -m src.build_cards_v4 --freeze   # 확정 (사용자 승인 후에만): 아래 순서로 한 번만 한다
        1) 초안이 있고 문장이 모두 채워져 있으며 validate_cards(v4)를 통과하는지 확인
        2) cards_v3.xlsx 해시가 동결 기록과 같은지 확인
        3) data/orders.csv를 archive/orders_before_v4.csv로 백업 → eval/orders_v4_draft.csv의 26건을 orders.csv 끝에 붙임
        4) 초안을 eval/cards_v4.xlsx로 복사하고 해시를 eval/cards_v4.sha256.txt에 기록
           (cards_v4.xlsx, 합친 뒤 orders.csv, 백업본 orders_before_v4.csv, orders_v4_draft.csv, cards_v3.xlsx 불변 확인)

- 기존 270건 파일(cards_v3.xlsx)과 섞지 않는다. v4 파일에는 v4 40건만 들어간다.
- 초안을 만들 때 v4 주문은 orders.csv + orders_v4_draft.csv 임시 합본으로 조회한다(원본 수정 없음).
- 직접 작성 7건(R031~R037)은 문장이 비어 있어도 초안은 만들어지고, validate_cards가 오류로 알려 준다.
"""
import argparse
import hashlib
import shutil
import sys
from collections import Counter

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from src import config
from src.build_cards import COLUMNS, _style_header, derive_rows
from src.cards_spec_v4 import DIRECT_AUTHOR, TAG_ORDER_V4, TAGS_V4, build_cards_v4
from src.data_io import read_csv
from src.validate_cards import (V3_PATH, V4_DRAFT_PATH, V4_EXTRA_COLUMNS, V4_FINAL_PATH, V4_ORDERS_DRAFT, load_cards,
                                validate_v4)
from src.validate_data import orders_with_draft

HASH_PATH = config.EVAL_DIR / "cards_v4.sha256.txt"
V3_HASH_PATH = config.EVAL_DIR / "cards_v3.sha256.txt"
ORDERS_BACKUP = config.ROOT / "archive" / "orders_before_v4.csv"
V4_COLUMNS = COLUMNS + V4_EXTRA_COLUMNS
DIRECT_FILL = PatternFill("solid", fgColor="FFF2CC")
INSTR_FILL = PatternFill("solid", fgColor="FFD966")
RED = Side(style="thick", color="C00000")


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def append_draft_bytes(base: bytes, draft: bytes) -> bytes | None:
    """원본 바이트는 한 글자도 바꾸지 않고, 초안의 데이터 줄(머리줄 제외)만 CRLF로 끝에 붙인다. 열이 다르면 None.
    (2026-11-27 수정: 처음 동결 때 글자 모드로 다시 쓰다 줄바꿈이 \\r\\r\\n으로 깨졌다. 바이트로만 다룬다)"""
    bom = b"\xef\xbb\xbf"
    base_header = base.removeprefix(bom).splitlines()[0]
    draft_lines = [ln for ln in draft.removeprefix(bom).splitlines() if ln.strip()]
    if draft_lines[0] != base_header:
        return None
    tail = b"" if base.endswith((b"\n", b"\r")) else b"\r\n"
    return base + tail + b"".join(ln + b"\r\n" for ln in draft_lines[1:])


def recorded_v3_hash() -> str | None:
    for line in V3_HASH_PATH.read_text(encoding="utf-8").splitlines():
        if line.startswith("cards_v3.xlsx sha256:"):
            return line.split(":", 1)[1].strip()
    return None


def v4_rows() -> tuple[list[dict], list[str]]:
    """카드 정의에 DB 값과 규칙 코드 계산값을 붙인다. v4 주문이 orders.csv에 없으면 초안 주문 임시 합본으로 조회한다."""
    cards = build_cards_v4()
    current = {r["order_id"] for r in read_csv(config.ORDERS_CSV)}
    if any(c["order"] and c["order"] not in current for c in cards):
        with orders_with_draft(V4_ORDERS_DRAFT):
            rows, mismatches = derive_rows(cards)
    else:
        rows, mismatches = derive_rows(cards)
    for r in rows:
        r["write_status"] = ("★ 작성 필요" if not r["text"] else
                             ("직접 작성됨" if r["author"] == DIRECT_AUTHOR else "작성됨(사용자 확인)"))
    return rows, mismatches


def write_sheet(wb: Workbook, rows: list[dict]) -> None:
    ws = wb.active
    ws.title = "카드"
    ws.append([label for _, label, _ in V4_COLUMNS])
    _style_header(ws, len(V4_COLUMNS))
    keys = [k for k, _, _ in V4_COLUMNS]
    wrap = {"text", "instr", "why", "tag_name", "prio_rule"}
    for i, r in enumerate(rows, start=2):
        ws.append([r.get(k, "") for k in keys])
        direct = r["author"] == DIRECT_AUTHOR
        for j, key in enumerate(keys, start=1):
            cell = ws.cell(row=i, column=j)
            cell.alignment = Alignment(vertical="top", wrap_text=key in wrap)
            if direct:
                cell.fill = INSTR_FILL if key == "instr" else DIRECT_FILL
            if key == "text" and not r["text"]:
                cell.border = Border(left=RED, right=RED, top=RED, bottom=RED)
            if key in ("write_status", "card_id") and not r["text"]:
                cell.font = Font(bold=True, color="C00000")
        ws.row_dimensions[i].height = 90 if direct else 48
    for j, (_, _, width) in enumerate(V4_COLUMNS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=j).column_letter].width = width
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions


def write_distribution(wb: Workbook, rows: list[dict]) -> None:
    ws = wb.create_sheet("v4 분포")
    ws.column_dimensions["A"].width = 40
    ws.append(["유형", "건수", "정상", "정보 부족", "직접 작성"])
    _style_header(ws, 5)
    for t in TAG_ORDER_V4:
        rs = [r for r in rows if r["tag"] == t]
        ws.append([f"{t} {TAGS_V4[t][0]}", len(rs), sum(r["status"] == "ok" for r in rs),
                   sum(r["status"] != "ok" for r in rs), sum(r["author"] == DIRECT_AUTHOR for r in rs)])
    ws.append(["합계", len(rows), sum(r["status"] == "ok" for r in rows), sum(r["status"] != "ok" for r in rows),
               sum(r["author"] == DIRECT_AUTHOR for r in rows)])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)


def build_draft() -> int:
    rows, mismatches = v4_rows()
    if mismatches:
        print("규칙 코드가 계산한 우선순위와 카드의 우선순위가 다릅니다. 파일을 만들지 않습니다.")
        for m in mismatches:
            print("  -", m.split(" / ")[0])
        return 1
    wb = Workbook()
    write_sheet(wb, rows)
    write_distribution(wb, rows)
    wb.save(V4_DRAFT_PATH)
    blank = [r["card_id"] for r in rows if not r["text"]]
    print(f"초안 저장: {V4_DRAFT_PATH}")
    print(f"카드 {len(rows)}건 (모두 dev): 정상 {sum(r['status'] == 'ok' for r in rows)} / 정보 부족 {sum(r['status'] != 'ok' for r in rows)}, "
          f"카테고리 " + ", ".join(f"{k} {v}" for k, v in Counter(r['cat'] for r in rows).items()))
    print(f"규칙 코드 재계산: 정상 {sum(r['status'] == 'ok' for r in rows)}건, 불일치 0건")
    print(f"문장 비어 있음 {len(blank)}건: {', '.join(blank) if blank else '없음'}")
    return 0


def freeze() -> int:
    if V4_FINAL_PATH.exists():
        print(f"이미 확정되어 있어요: {V4_FINAL_PATH} (덮어쓰지 않습니다)")
        return 1
    if not V4_DRAFT_PATH.exists():
        print("초안이 없어요. 먼저 python -m src.build_cards_v4 로 만들어 주세요.")
        return 1
    v3_now, v3_then = sha256(V3_PATH), recorded_v3_hash()
    if v3_now != v3_then:
        print(f"cards_v3.xlsx 해시가 동결 기록과 달라요! (기록 {v3_then}, 지금 {v3_now}) 멈춥니다.")
        return 1
    if validate_v4(load_cards(V4_DRAFT_PATH), V4_DRAFT_PATH) != 0:
        print("v4 카드 검증을 통과하지 못해 확정하지 않습니다.")
        return 1
    if ORDERS_BACKUP.exists():
        print(f"백업본이 이미 있어요: {ORDERS_BACKUP} (덮어쓰지 않고 멈춥니다. 직접 확인이 필요해요)")
        return 1
    # 3) 백업 → 합치기
    ORDERS_BACKUP.parent.mkdir(exist_ok=True)
    shutil.copy2(config.ORDERS_CSV, ORDERS_BACKUP)
    before = sha256(ORDERS_BACKUP)
    merged = append_draft_bytes(config.ORDERS_CSV.read_bytes(), V4_ORDERS_DRAFT.read_bytes())
    if merged is None:
        print("초안 주문의 열이 orders.csv와 달라요. 멈춥니다(백업본만 만들어졌어요).")
        return 1
    config.ORDERS_CSV.write_bytes(merged)
    # 4) 카드 확정과 해시 기록
    shutil.copy2(V4_DRAFT_PATH, V4_FINAL_PATH)
    digest = sha256(V4_FINAL_PATH)
    HASH_PATH.write_text(
        f"cards_v4.xlsx sha256: {digest}\n"
        f"orders.csv sha256 (v4 주문 26건을 합친 뒤): {sha256(config.ORDERS_CSV)}\n"
        f"archive/orders_before_v4.csv sha256 (합치기 전 백업): {before}\n"
        f"eval/orders_v4_draft.csv sha256: {sha256(V4_ORDERS_DRAFT)}\n"
        f"cards_v3.xlsx sha256 (동결 기록과 같음을 확인): {v3_now}\n", encoding="utf-8")
    print(f"확정: {V4_FINAL_PATH}\n해시 기록: {HASH_PATH}")
    print(HASH_PATH.read_text(encoding="utf-8"))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="평가셋 v4 만들기")
    parser.add_argument("--freeze", action="store_true", help="초안을 확정한다 (사용자 승인 후에만, orders.csv에 v4 주문을 합친다)")
    args = parser.parse_args()
    return freeze() if args.freeze else build_draft()


if __name__ == "__main__":
    sys.exit(main())
