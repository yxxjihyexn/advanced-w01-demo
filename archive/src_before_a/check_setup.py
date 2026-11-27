"""0단계 점검: 실행 환경이 준비됐는지 확인한다.

사용법:
    python -m src.check_setup          # 환경만 점검 (API 호출 없음)
    python -m src.check_setup --ping   # API도 아주 짧게 한 번 호출해 키가 진짜 동작하는지 확인
"""
import argparse
import os
import sys

from src import config


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ping", action="store_true", help="API를 한 번 호출해 본다")
    args = parser.parse_args()

    problems = []

    print(f"Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    if sys.version_info < (3, 10):
        problems.append("Python 3.10 이상이 필요해요.")
    if sys.prefix == sys.base_prefix:
        print("주의: 가상환경(.venv)이 아닌 Python으로 실행 중이에요.")

    # 필요한 폴더
    for name in config.REQUIRED_DIRS:
        if not (config.ROOT / name).is_dir():
            problems.append(f"폴더가 없어요: {name}/")

    # 필요한 패키지
    try:
        import anthropic  # noqa: F401
        from dotenv import load_dotenv
    except ImportError as e:
        problems.append(f"패키지가 없어요: {e.name}")
        load_dotenv = None

    print(f"호출 방식: {'Claude Code 헤드리스(claude -p, 로그인 사용, API 키 불필요)' if config.BACKEND == 'cli' else 'Anthropic API(API 키)'}")
    print(f"baseline 모델: {config.MODEL} (모든 단계 동일)")

    if config.BACKEND == "cli":
        from src.llm import CliClient, CliError

        try:
            client = CliClient()
            print(f"claude 실행 파일: {client.exe}")
        except CliError as e:
            problems.append(str(e))
            client = None
        if args.ping and client and not problems:
            try:
                resp = client.messages.create(model=config.MODEL, max_tokens=16,
                                              messages=[{"role": "user", "content": "ping 이라고만 답해줘"}])
                print(f"헤드리스 응답: {resp.content[0].text.strip()[:30]} "
                      f"(입력 {resp.usage.input_tokens}토큰, 출력 {resp.usage.output_tokens}토큰)")
            except CliError as e:
                problems.append(f"헤드리스 호출 실패: {e}")
        ok_message = "OK: Claude Code 헤드리스 준비됨, 폴더 구조 정상"
    else:
        # API 키 (값은 절대 출력하지 않고 있는지만 확인)
        if load_dotenv:
            load_dotenv(config.ROOT / ".env")
        has_key = bool(os.getenv("ANTHROPIC_API_KEY"))
        print(f"API 키: {'있음' if has_key else '없음'}")
        if not has_key:
            problems.append("ANTHROPIC_API_KEY가 없어요. .env 파일을 확인하세요.")
        if args.ping and has_key and not problems:
            import anthropic

            try:
                client = anthropic.Anthropic()
                resp = client.messages.create(
                    model=config.MODEL,
                    max_tokens=16,
                    messages=[{"role": "user", "content": "ping 이라고만 답해줘"}],
                )
                print(f"API 응답: {resp.content[0].text.strip()[:30]} "
                      f"(입력 {resp.usage.input_tokens}토큰, 출력 {resp.usage.output_tokens}토큰)")
            except anthropic.AuthenticationError:
                problems.append("API 키가 올바르지 않아요.")
            except anthropic.APIError as e:
                problems.append(f"API 호출 실패: {e}")
        ok_message = "OK: API 키 확인됨, 폴더 구조 정상"

    if problems:
        for p in problems:
            print(f"문제: {p}")
        print("FAIL: 위 문제를 해결해 주세요.")
        return 1

    print(ok_message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
