"""3단계 확인: 조립된 프롬프트(System/User)를 보여주고, 고정부가 앞에 있는지 확인한다.

사용법:
    python -m src.show_prompt --stage classify --sample 1
    --stage  : classify, extract, score 중 하나
    --sample : inquiries.csv의 N번째 문의를 User에 넣어서 보여준다 (1부터 시작)
"""
import argparse
import sys

from src import config
from src.data_io import read_csv
from src.prompts import STAGES, build_system, build_user


def estimate_tokens(text: str) -> int:
    """토큰 수를 대략 추정한다 (한국어는 글자 2개당 약 1토큰). 정확한 값은 아니다."""
    return max(1, len(text) // 2)


def main() -> int:
    parser = argparse.ArgumentParser(description="조립된 프롬프트를 보여줍니다.")
    parser.add_argument("--stage", required=True, choices=list(STAGES))
    parser.add_argument("--sample", type=int, default=1, help="inquiries.csv의 N번째 문의 (1부터)")
    args = parser.parse_args()

    inquiries = read_csv(config.INQUIRIES_CSV)
    if not 1 <= args.sample <= len(inquiries):
        print(f"--sample은 1~{len(inquiries)} 사이여야 해요.")
        return 1
    inquiry = inquiries[args.sample - 1]

    system = build_system(args.stage)
    user = build_user(args.stage, inquiry)

    print(f"=== [SYSTEM] 고정부 약 {estimate_tokens(system)}토큰 (모든 문의에서 같은 내용) ===")
    print(system)
    print()
    print(f"=== [USER] 가변부 약 {estimate_tokens(user)}토큰 (문의 {inquiry['inquiry_id']}) ===")
    print(user)
    print()

    # 확인 1: 다른 문의를 넣어도 SYSTEM은 똑같아야 한다 (고정부가 문의에 따라 바뀌지 않음)
    other = inquiries[args.sample % len(inquiries)]
    same_system = build_system(args.stage) == system and build_user(args.stage, other) != user
    # 확인 2: 문의 원문은 SYSTEM에 없고 USER에만 있어야 한다
    text_only_in_user = inquiry["text"] not in system and inquiry["text"] in user
    # 확인 3: 채우지 못한 {{...}} 칸이 SYSTEM에 남아 있으면 안 된다
    no_leftover = "{{" not in system

    ok = same_system and text_only_in_user and no_leftover
    if ok:
        print("고정부가 앞에 위치함: OK (SYSTEM은 문의마다 같고, 문의 원문은 USER에만 있음)")
        return 0
    print("고정부가 앞에 위치함: FAIL")
    print(f"  SYSTEM 고정: {same_system} / 문의 원문 위치: {text_only_in_user} / 빈 칸 없음: {no_leftover}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
