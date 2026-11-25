"""평가셋 추가분(v2) 만들기: 신규 주문 45건, 정답 카드 60건, 합쳐서 210행 엑셀.

사용법:
    python -m src.build_cards_v2 --write-orders   # 신규 주문 45건을 data/orders.csv 끝에 붙인다 (이미 있으면 건너뜀, 기존 75건은 건드리지 않음)
    python -m src.build_cards_v2                  # 초안 엑셀 eval/cards_v2_draft.xlsx 만들기 (몇 번이든 다시 만들 수 있음)
    python -m src.build_cards_v2 --freeze         # 확정: 초안을 eval/cards_v2.xlsx로 복사하고 해시를 기록한다. 이후에는 카드를 바꾸지 않는다.

기존 150건은 eval/cards_v1_applied.xlsx에서 그대로 읽어 온다 (그 파일은 수정하지 않는다).
"""
import argparse
import hashlib
import shutil
import sys
from collections import Counter

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from src import config
from src.build_cards import (AI_STYLE_AUTHOR, CARD_SHEET, HEADER_FILL, USER_FILL, _style_header, answer_summary, derive_rows, write_card_sheet)
from src.cards_spec_v2 import TAGS_V2, TAG_ORDER_V2, build_cards_v2, new_orders
from src.data_io import append_csv_row, read_csv
from src.validate_cards import APPLIED_PATH, load_cards

DRAFT_PATH = config.EVAL_DIR / "cards_v2_draft.xlsx"
FINAL_PATH = config.EVAL_DIR / "cards_v2.xlsx"
HASH_PATH = config.EVAL_DIR / "cards_v2.sha256.txt"
ORDERS_BACKUP = config.ROOT / "archive" / "orders_before_v2cards.csv"


def write_orders() -> int:
    existing = {r["order_id"] for r in read_csv(config.ORDERS_CSV)}
    rows = new_orders()
    todo = [r for r in rows if r["order_id"] not in existing]
    if not todo:
        print(f"신규 주문 {len(rows)}건이 이미 orders.csv에 있어요. 아무것도 하지 않았어요.")
        return 0
    if len(todo) != len(rows):
        print("신규 주문 일부만 이미 들어 있어요. 안전을 위해 멈춥니다. (직접 확인이 필요해요)")
        return 1
    ORDERS_BACKUP.parent.mkdir(exist_ok=True)
    if not ORDERS_BACKUP.exists():
        shutil.copy2(config.ORDERS_CSV, ORDERS_BACKUP)
        print(f"보관본: {ORDERS_BACKUP}")
    for r in todo:
        append_csv_row(config.ORDERS_CSV, r)
    print(f"orders.csv에 신규 주문 {len(todo)}건을 붙였어요 ({todo[0]['order_id']} ~ {todo[-1]['order_id']}).")
    return 0


def v2_rows() -> tuple[list[dict], list[str]]:
    rows, mismatches = derive_rows(build_cards_v2())
    for r in rows:
        r["card_set"] = "v2"
    return rows, mismatches


def write_v2_user_sheet(wb: Workbook, all_rows: list[dict]) -> int:
    ws = wb.create_sheet("v2 사용자 샘플 스타일 10건")
    ws.append(["순번", "엑셀 행(카드 시트)", "카드ID", "분할", "유형", "정답 요약", "작성 지시", "문장 상태"])
    _style_header(ws, 8)
    n = 0
    for excel_row, r in enumerate(all_rows, start=2):
        if r["card_set"] != "v2" or r["author"] != AI_STYLE_AUTHOR:
            continue
        n += 1
        ws.append([n, excel_row, r["card_id"], r["split"], f"{r['tag']} {r['tag_name']}", answer_summary(r), r["instr"],
                   "받음" if r["text"] else "★ 작성 필요"])
        for j in range(1, 9):
            c = ws.cell(row=n + 1, column=j)
            c.fill = USER_FILL
            c.alignment = Alignment(vertical="top", wrap_text=True)
    for col, width in zip("ABCDEFGH", (6, 12, 9, 7, 30, 44, 90, 12)):
        ws.column_dimensions[col].width = width
    return n


def write_v2_review_sheet(wb: Workbook, all_rows: list[dict]) -> int:
    ws = wb.create_sheet("v2 검수 18건")
    ws.append(["순번", "엑셀 행(카드 시트)", "카드ID", "분할", "유형", "문장", "정답 요약", "적용한 가이드 근거", "검수 결과(맞음/수정)", "수정 의견"])
    _style_header(ws, 10)
    n = 0
    for excel_row, r in enumerate(all_rows, start=2):
        if r["card_set"] != "v2" or r["pick"] != "Y":
            continue
        n += 1
        ws.append([n, excel_row, r["card_id"], r["split"], f"{r['tag']} {r['tag_name']}", r["text"], answer_summary(r), r["why"], "", ""])
        for j in range(1, 11):
            ws.cell(row=n + 1, column=j).alignment = Alignment(vertical="top", wrap_text=True)
    for col, width in zip("ABCDEFGHIJ", (6, 12, 9, 7, 30, 60, 44, 52, 18, 30)):
        ws.column_dimensions[col].width = width
    return n


def write_v2_distribution(wb: Workbook, new_rows: list[dict]) -> None:
    ws = wb.create_sheet("v2 분포")
    ws.column_dimensions["A"].width = 38
    ws.append(["유형", "dev", "test", "합계", "사용자 샘플 스타일(AI 작성)", "검수", "정보 부족"])
    _style_header(ws, 7)
    for t in TAG_ORDER_V2:
        rs = [r for r in new_rows if r["tag"] == t]
        ws.append([f"{t} {TAGS_V2[t][1]}", sum(r["split"] == "dev" for r in rs), sum(r["split"] == "test" for r in rs), len(rs),
                   sum(r["author"] == AI_STYLE_AUTHOR for r in rs), sum(r["pick"] == "Y" for r in rs), sum(r["status"] != "ok" for r in rs)])
    ws.append(["합계", sum(r["split"] == "dev" for r in new_rows), sum(r["split"] == "test" for r in new_rows), len(new_rows),
               sum(r["author"] == AI_STYLE_AUTHOR for r in new_rows), sum(r["pick"] == "Y" for r in new_rows),
               sum(r["status"] != "ok" for r in new_rows)])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)


def build_draft() -> int:
    new_rows, mismatches = v2_rows()
    if mismatches:
        print("규칙 코드가 계산한 우선순위와 카드의 우선순위가 다릅니다. 파일을 만들지 않습니다.")
        for m in mismatches:
            print(f"  - {m}")
        return 1
    old = load_cards(APPLIED_PATH)
    for r in old:
        r["card_set"] = "v1"
    rows = old + new_rows
    wb = Workbook()
    write_card_sheet(wb, rows)
    n_user = write_v2_user_sheet(wb, rows)
    n_pick = write_v2_review_sheet(wb, rows)
    write_v2_distribution(wb, new_rows)
    wb.save(DRAFT_PATH)
    waiting = sum(1 for r in new_rows if r["author"] == AI_STYLE_AUTHOR and not r["text"])
    print(f"초안 저장: {DRAFT_PATH}")
    print(f"카드 {len(rows)}행 = 기존 {len(old)} + 신규 {len(new_rows)} (dev {sum(r['split'] == 'dev' for r in new_rows)} / "
          f"test {sum(r['split'] == 'test' for r in new_rows)}), 사용자 샘플 스타일(AI 작성) {n_user}건(문장 작성 대기 {waiting}건), 검수 {n_pick}건")
    print(f"신규 {len(new_rows)}건 규칙 코드 재계산: 불일치 0건 (정상 {sum(r['status'] == 'ok' for r in new_rows)}건 확인)")
    return 0


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze() -> int:
    if FINAL_PATH.exists():
        print(f"이미 확정되어 있어요: {FINAL_PATH}\n(확정 후에는 카드를 바꾸지 않는 규칙이라 덮어쓰지 않습니다)")
        return 1
    if not DRAFT_PATH.exists():
        print("초안이 없어요. 먼저 python -m src.build_cards_v2 로 만들어 주세요.")
        return 1
    new_rows, _ = v2_rows()
    blank = [r["card_id"] for r in new_rows if not r["text"]]
    if blank:
        print(f"문장이 비어 있는 카드가 있어 확정하지 않습니다: {', '.join(blank)}")
        return 1
    shutil.copy2(DRAFT_PATH, FINAL_PATH)
    digest = sha256(FINAL_PATH)
    orders_digest = sha256(config.ORDERS_CSV)
    HASH_PATH.write_text(
        f"cards_v2.xlsx sha256: {digest}\norders.csv sha256 (확정 시점): {orders_digest}\n"
        f"v1 반영본 cards_v1_applied.xlsx sha256: {sha256(APPLIED_PATH)}\n", encoding="utf-8")
    print(f"확정: {FINAL_PATH}\n해시: {digest}\n기록: {HASH_PATH}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="평가셋 추가분(v2) 만들기")
    parser.add_argument("--write-orders", action="store_true", help="신규 주문 45건을 orders.csv에 붙인다")
    parser.add_argument("--freeze", action="store_true", help="초안을 확정한다 (이후 변경 금지)")
    args = parser.parse_args()
    if args.write_orders:
        return write_orders()
    if args.freeze:
        return freeze()
    return build_draft()


if __name__ == "__main__":
    sys.exit(main())
