"""CSV 읽기·쓰기 도우미. 한글이 깨지지 않도록 utf-8-sig(엑셀에서도 열림)로 처리한다."""
import csv
from pathlib import Path


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def append_csv_row(path: Path, row: dict) -> None:
    """기존 CSV의 마지막에 한 줄을 추가한다. 열 순서는 파일의 첫 줄(헤더)을 따른다."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f))
    # 파일 끝에 줄바꿈이 없으면 먼저 넣어서, 새 행이 마지막 줄에 붙지 않게 한다.
    with open(path, "rb") as f:
        f.seek(-1, 2)
        needs_newline = f.read(1) not in (b"\n", b"\r")
    with open(path, "a", encoding="utf-8-sig", newline="") as f:
        if needs_newline:
            f.write("\n")
        # 기본 방식(QUOTE_MINIMAL): 쉼표나 줄바꿈이 있는 칸만 따옴표로 감싼다. 기존 파일과 같은 모양이 된다.
        csv.DictWriter(f, fieldnames=header).writerow(row)
