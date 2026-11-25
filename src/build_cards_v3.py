"""평가셋 추가분(v3) 만들기: 신규 주문 37건, 정답 카드 60건, 기존 210건과 합쳐 270행 엑셀.

사용법:
    python -m src.build_cards_v3 --write-orders   # 신규 주문 37건을 data/orders.csv 끝에 붙인다 (이미 있으면 건너뜀, 기존 120건은 건드리지 않음)
    python -m src.build_cards_v3                  # 초안 엑셀 eval/cards_v3_draft.xlsx 만들기 (몇 번이든 다시 만들 수 있음)
    python -m src.build_cards_v3 --freeze         # 확정: 초안을 eval/cards_v3.xlsx로 복사하고 해시를 기록한다. 이후에는 카드를 바꾸지 않는다.

기존 210건은 eval/cards_v2.xlsx에서 그대로 읽어 온다 (그 파일은 수정하지 않고, 확정할 때 해시가 그대로인지 확인한다).
test 카드는 이 도구가 화면에 문장을 찍지 않는다.
"""
import argparse
import hashlib
import shutil
import sys

from openpyxl import Workbook
from openpyxl.styles import Font

from src import config
from src.build_cards import _style_header, derive_rows, write_card_sheet
from src.cards_spec_v3 import TAGS_V3, TAG_ORDER_V3, build_cards_v3, new_orders
from src.data_io import append_csv_row, read_csv
from src.validate_cards import V2_PATH, load_cards

DRAFT_PATH = config.EVAL_DIR / "cards_v3_draft.xlsx"
FINAL_PATH = config.EVAL_DIR / "cards_v3.xlsx"
HASH_PATH = config.EVAL_DIR / "cards_v3.sha256.txt"
V2_HASH_PATH = config.EVAL_DIR / "cards_v2.sha256.txt"
ORDERS_BACKUP = config.ROOT / "archive" / "orders_before_v3cards.csv"


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def recorded_v2_hash() -> str | None:
    for line in V2_HASH_PATH.read_text(encoding="utf-8").splitlines():
        if line.startswith("cards_v2.xlsx sha256:"):
            return line.split(":", 1)[1].strip()
    return None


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


def v3_rows() -> tuple[list[dict], list[str]]:
    rows, mismatches = derive_rows(build_cards_v3())
    for r in rows:
        r["card_set"] = "v3"
    return rows, mismatches


def write_v3_distribution(wb: Workbook, new_rows: list[dict]) -> None:
    ws = wb.create_sheet("v3 분포")
    ws.column_dimensions["A"].width = 38
    ws.append(["유형", "dev", "test", "합계", "검수(dev)", "정보 부족"])
    _style_header(ws, 6)
    for t in TAG_ORDER_V3:
        rs = [r for r in new_rows if r["tag"] == t]
        ws.append([f"{t} {TAGS_V3[t][1]}", sum(r["split"] == "dev" for r in rs), sum(r["split"] == "test" for r in rs), len(rs),
                   sum(r["pick"] == "Y" for r in rs), sum(r["status"] != "ok" for r in rs)])
    ws.append(["합계", sum(r["split"] == "dev" for r in new_rows), sum(r["split"] == "test" for r in new_rows), len(new_rows),
               sum(r["pick"] == "Y" for r in new_rows), sum(r["status"] != "ok" for r in new_rows)])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)


def build_draft() -> int:
    new_rows, mismatches = v3_rows()
    if mismatches:
        print("규칙 코드가 계산한 우선순위와 카드의 우선순위가 다릅니다. 파일을 만들지 않습니다.")
        for m in mismatches:  # 불일치 설명에는 문장을 넣지 않고 카드 번호와 유형만 보여 준다
            print("  -", m.split(" / ")[0])
        return 1
    if not V2_PATH.exists():
        print("cards_v2.xlsx가 없어요.")
        return 1
    old = load_cards(V2_PATH)
    rows = old + new_rows
    wb = Workbook()
    write_card_sheet(wb, rows)
    write_v3_distribution(wb, new_rows)
    wb.save(DRAFT_PATH)
    print(f"초안 저장: {DRAFT_PATH}")
    print(f"카드 {len(rows)}행 = 기존 {len(old)} + 신규 {len(new_rows)} (dev {sum(r['split'] == 'dev' for r in new_rows)} / "
          f"test {sum(r['split'] == 'test' for r in new_rows)}), 검수(dev) {sum(r['pick'] == 'Y' for r in new_rows)}건")
    print(f"신규 {len(new_rows)}건 규칙 코드 재계산: 불일치 0건 (정상 {sum(r['status'] == 'ok' for r in new_rows)}건 확인)")
    return 0


def freeze() -> int:
    if FINAL_PATH.exists():
        print(f"이미 확정되어 있어요: {FINAL_PATH}\n(확정 후에는 카드를 바꾸지 않는 규칙이라 덮어쓰지 않습니다)")
        return 1
    if not DRAFT_PATH.exists():
        print("초안이 없어요. 먼저 python -m src.build_cards_v3 로 만들어 주세요.")
        return 1
    v2_now, v2_then = sha256(V2_PATH), recorded_v2_hash()
    if v2_now != v2_then:
        print(f"cards_v2.xlsx 해시가 확정 때와 달라요! (기록 {v2_then}, 지금 {v2_now}) 확정하지 않고 멈춥니다.")
        return 1
    new_rows, _ = v3_rows()
    blank = [r["card_id"] for r in new_rows if not r["text"]]
    if blank:
        print(f"문장이 비어 있는 카드가 있어 확정하지 않습니다: {', '.join(blank)}")
        return 1
    shutil.copy2(DRAFT_PATH, FINAL_PATH)
    digest = sha256(FINAL_PATH)
    HASH_PATH.write_text(
        f"cards_v3.xlsx sha256: {digest}\n"
        f"cards_v2.xlsx sha256 (확정 때와 같음을 확인): {v2_now}\n"
        f"orders.csv sha256 (확정 시점): {sha256(config.ORDERS_CSV)}\n", encoding="utf-8")
    print(f"확정: {FINAL_PATH}\n해시: {digest}\ncards_v2.xlsx 해시 변화 없음: {v2_now}\n기록: {HASH_PATH}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="평가셋 추가분(v3) 만들기")
    parser.add_argument("--write-orders", action="store_true", help="신규 주문 37건을 orders.csv에 붙인다")
    parser.add_argument("--freeze", action="store_true", help="초안을 확정한다 (이후 변경 금지)")
    args = parser.parse_args()
    if args.write_orders:
        return write_orders()
    if args.freeze:
        return freeze()
    return build_draft()


if __name__ == "__main__":
    sys.exit(main())
