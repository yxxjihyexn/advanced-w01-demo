"""2단계: 문의 접수. 문의 1건을 받아 data/inquiries.csv 맨 아래에 저장한다.

사용법:
    python -m src.intake --text "문의 내용"               # 새 문의 저장 (기본 유형: 문의)
    python -m src.intake --text "리뷰 내용" --type 리뷰   # 리뷰로 저장
    python -m src.intake --show Q041                     # 저장된 문의 한 건 보기

이후 단계(분류·추출·스코어링)는 load_inquiry(문의번호)로 문의 내용을 가져간다.
"""
import argparse
import re
import sys
from datetime import datetime

from src import config
from src.data_io import append_csv_row, read_csv

MAX_LENGTH = 1000  # 이보다 긴 글은 받지 않는다 (실수로 긴 문서를 붙여넣는 경우 대비)
KINDS = ("문의", "리뷰")


def next_inquiry_id(rows: list[dict]) -> str:
    """기존 번호 중 가장 큰 값 + 1을 Q041 형식으로 돌려준다."""
    numbers = []
    for r in rows:
        m = re.fullmatch(r"Q(\d+)", r["inquiry_id"])
        if m:
            numbers.append(int(m.group(1)))
    return f"Q{max(numbers, default=0) + 1:03d}"


def load_inquiry(inquiry_id: str) -> dict | None:
    """문의 한 건을 찾아 돌려준다. 없으면 None. 이후 단계가 입력으로 쓴다."""
    for row in read_csv(config.INQUIRIES_CSV):
        if row["inquiry_id"] == inquiry_id:
            return row
    return None


def accept_inquiry(text: str, kind: str = "문의") -> str:
    """검사를 통과한 문의만 저장하고, 새로 붙은 번호를 돌려준다."""
    text = text.strip()
    if not text:
        raise ValueError("내용이 비어 있어요.")
    if len(text) > MAX_LENGTH:
        raise ValueError(f"내용이 너무 길어요 ({len(text)}자, 최대 {MAX_LENGTH}자).")
    if kind not in KINDS:
        raise ValueError(f"유형은 {' 또는 '.join(KINDS)} 중 하나여야 해요.")

    new_id = next_inquiry_id(read_csv(config.INQUIRIES_CSV))
    append_csv_row(
        config.INQUIRIES_CSV,
        {
            "inquiry_id": new_id,
            "type": kind,
            "text": text,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source": "intake",  # 원래 데이터는 seed, 여기서 접수한 건은 intake
        },
    )
    return new_id


def main() -> int:
    parser = argparse.ArgumentParser(description="문의 1건을 접수합니다.")
    parser.add_argument("--text", help="문의 내용")
    parser.add_argument("--type", default="문의", choices=list(KINDS), help="문의 또는 리뷰")
    parser.add_argument("--show", metavar="ID", help="저장된 문의 한 건 보기 (예: Q041)")
    args = parser.parse_args()

    if args.show:
        row = load_inquiry(args.show)
        if row is None:
            print(f"없음: {args.show}")
            return 1
        for key, value in row.items():
            print(f"{key}: {value}")
        return 0

    if args.text is None:
        parser.error("--text 또는 --show 중 하나를 넣어 주세요.")

    try:
        new_id = accept_inquiry(args.text, args.type)
    except ValueError as e:
        print(f"접수 실패: {e}")
        return 1
    print(f"접수 완료: {new_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
