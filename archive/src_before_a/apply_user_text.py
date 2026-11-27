"""사용자가 직접 쓴 문장을 카드 데이터에 반영한다.

사용법:
    python -m src.apply_user_text --source eval/cards_v1_filled.xls

동작:
- 사용자가 저장한 엑셀(.xls 또는 .xlsx)을 읽는다. (.xls는 xlrd가 필요하다)
- 원본(eval/cards_v1.xlsx)과 모든 시트를 칸 단위로 비교한다. 원본은 절대 건드리지 않는다.
- 바뀐 칸이 '직접 쓰는 건의 문장 칸'뿐이면 그 문장을 원본 모양 그대로 새 파일(eval/cards_v1_applied.xlsx)에 넣어 저장한다.
- 그 밖의 칸이 바뀌어 있으면 목록을 보여 주고 멈춘다. (--allow-other-changes를 주면 그 칸은 무시하고 문장만 반영)
- 새 파일이 이미 있으면 덮어쓰지 않는다. (--force)
"""
import argparse
import sys
import zipfile
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Border, Font, Side

from src import config
from src.build_cards import CARD_SHEET, COLUMNS, XLSX_PATH

APPLIED_PATH = config.EVAL_DIR / "cards_v1_applied.xlsx"
KEYS = [k for k, _, _ in COLUMNS]
TEXT_COL = KEYS.index("text") + 1
AUTHOR_COL = KEYS.index("author") + 1
STATUS_COL = KEYS.index("write_status") + 1
ID_COL = KEYS.index("card_id") + 1


def norm(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)


def read_grid_xlsx(path: Path) -> dict:
    wb = load_workbook(path, data_only=True)
    return {ws.title: [[norm(c) for c in row] for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets}


def read_grid_xls(path: Path) -> dict:
    import xlrd

    book = xlrd.open_workbook(path)
    return {sh.name: [[norm(sh.cell_value(r, c)) for c in range(sh.ncols)] for r in range(sh.nrows)] for sh in book.sheets()}


def read_source(path: Path) -> dict:
    """확장자가 아니라 파일 안의 모양으로 형식을 판단해서 읽는다."""
    head = path.read_bytes()[:8]
    if head[:2] == b"PK":
        names = zipfile.ZipFile(path).namelist()
        if "[Content_Types].xml" in names:
            return read_grid_xlsx(path)
        if "mimetype" in names:
            raise SystemExit(f"{path.name}은 이름과 달리 LibreOffice 기본 형식(ODS)이에요. '.xls' 또는 진짜 '.xlsx'로 다시 저장해 주세요.")
        raise SystemExit(f"{path.name}의 형식을 알 수 없어요.")
    if head[:4] == b"\xd0\xcf\x11\xe0":
        return read_grid_xls(path)
    raise SystemExit(f"{path.name}은 엑셀 파일 형식이 아니에요.")


def trim(rows: list[list[str]]) -> list[list[str]]:
    rows = list(rows)
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((max((i + 1 for i, v in enumerate(r) if v != ""), default=0) for r in rows), default=0)
    return [r[:width] + [""] * (width - len(r)) for r in rows]


def diff_cells(orig: dict, new: dict) -> list[tuple]:
    out = []
    for name in orig:
        if name not in new:
            out.append((name, 0, 0, "(시트가 없음)", "", ""))
            continue
        a, b = trim(orig[name]), trim(new[name])
        for i in range(max(len(a), len(b))):
            for j in range(max(len(a[i]) if i < len(a) else 0, len(b[i]) if i < len(b) else 0)):
                x = a[i][j] if i < len(a) and j < len(a[i]) else ""
                y = b[i][j] if i < len(b) and j < len(b[i]) else ""
                if x != y:
                    out.append((name, i + 1, j + 1, a[0][j] if a and j < len(a[0]) else "?", x, y))
    for name in new:
        if name not in orig:
            out.append((name, 0, 0, "(새 시트)", "", ""))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="사용자가 쓴 문장을 카드 데이터에 반영")
    parser.add_argument("--source", required=True, help="사용자가 저장한 엑셀 파일 (.xls 또는 .xlsx)")
    parser.add_argument("--force", action="store_true", help="결과 파일이 이미 있어도 덮어쓴다")
    parser.add_argument("--allow-other-changes", action="store_true", help="문장 외에 바뀐 칸이 있어도 무시하고 문장만 반영")
    args = parser.parse_args()

    source = Path(args.source)
    if not source.is_absolute():
        source = config.ROOT / source
    if not XLSX_PATH.exists():
        print(f"원본이 없어요: {XLSX_PATH}")
        return 1
    if APPLIED_PATH.exists() and not args.force:
        print(f"이미 있어서 만들지 않았어요: {APPLIED_PATH} (덮어쓰려면 --force)")
        return 1

    orig_grid = read_grid_xlsx(XLSX_PATH)
    new_grid = read_source(source)
    diffs = diff_cells(orig_grid, new_grid)

    # 직접 쓰는 건의 문장 칸 (원본에서 작성자=사용자이고 문장이 비어 있는 행)
    card_rows = orig_grid[CARD_SHEET]
    allowed_rows = {i + 1 for i, row in enumerate(card_rows) if i > 0 and row[AUTHOR_COL - 1] == "사용자" and not row[TEXT_COL - 1]}
    text_diffs = [d for d in diffs if d[0] == CARD_SHEET and d[2] == TEXT_COL and d[1] in allowed_rows]
    others = [d for d in diffs if d not in text_diffs]

    print(f"원본: {XLSX_PATH.name} / 읽은 파일: {source.name}")
    print(f"원본과 다른 칸 {len(diffs)}개: 직접 쓰는 건의 문장 칸 {len(text_diffs)}개, 그 밖의 칸 {len(others)}개")
    for name, r, c, h, x, y in others:
        print(f"  그 밖의 변경: [{name}] {r}행 {c}열 ({h}): 원본={x!r} -> {y[:60]!r}")
    if others and not args.allow_other_changes:
        print("문장 외에 바뀐 칸이 있어서 반영하지 않았어요. 의도한 변경이면 --allow-other-changes를 주세요.")
        return 1

    wb = load_workbook(XLSX_PATH)
    ws = wb[CARD_SHEET]
    thin = Side(style="thin", color="BFBFBF")
    applied = []
    for _, r, _, _, _, new_text in sorted(text_diffs, key=lambda d: d[1]):
        text = new_text.strip()
        if not text:
            continue
        ws.cell(row=r, column=TEXT_COL).value = text
        ws.cell(row=r, column=TEXT_COL).border = Border(left=thin, right=thin, top=thin, bottom=thin)
        ws.cell(row=r, column=STATUS_COL).value = "사용자 작성"
        ws.cell(row=r, column=STATUS_COL).font = Font(bold=False)
        ws.cell(row=r, column=ID_COL).font = Font(bold=False)
        applied.append((r, ws.cell(row=r, column=ID_COL).value, text, text != new_text))
    wb.save(APPLIED_PATH)

    waiting = len(allowed_rows) - len(applied)
    print(f"반영한 문장 {len(applied)}건 / 아직 비어 있는 직접 작성 건 {waiting}건")
    for r, cid, text, stripped in applied:
        print(f"  {r}행 {cid}: {text}" + ("  (앞뒤 공백 제거)" if stripped else ""))
    print(f"저장: {APPLIED_PATH}  (원본 {XLSX_PATH.name}은 그대로)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
