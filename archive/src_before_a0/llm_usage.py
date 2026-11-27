"""구독 한도 사용률 보기 (헤드리스 방식 전용).

사용법:
    python -m src.llm_usage

아주 짧은 호출 1번(haiku, 몇 토큰)을 하고, 그 응답에 들어 있는 5시간·7일 한도 사용률을 보여 준다.
큰 실행 전후에 한 번씩 재서, 그 실행이 한도를 얼마나 썼는지 비교하는 데 쓴다.
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime

from src import config
from src.llm import STRIP_ENV, find_claude_exe


def read_usage() -> dict | None:
    exe = find_claude_exe()
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    cmd = [exe, "-p", "--model", config.MODEL, "--system-prompt", "한 단어로 답하라.", "--tools", "", "--strict-mcp-config",
           "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
           "--output-format", "stream-json", "--verbose"]
    p = subprocess.run(cmd, input="안녕", capture_output=True, text=True, encoding="utf-8",
                       cwd=tempfile.mkdtemp(prefix="cc_usage_"), env=env, timeout=120)
    for line in p.stdout.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") == "rate_limit_event":
            return d.get("rate_limit_info")
    return None


def main() -> int:
    info = read_usage()
    if not info:
        print("한도 정보를 받지 못했어요(확인하지 못함).")
        return 1
    print(f"측정 시각 {datetime.now():%Y-%m-%d %H:%M:%S}")
    for name, label in (("five_hour", "5시간 한도"), ("seven_day", "7일 한도")):
        w = (info.get("unifiedWindows") or {}).get(name)
        if w:
            reset = datetime.fromtimestamp(w["resetsAt"]).strftime("%m-%d %H:%M")
            print(f"  {label}: 사용 {w['utilization'] * 100:.1f}% (상태 {w['status']}, 초기화 {reset})")
    print(f"  추가 사용(overage): {info.get('overageStatus')} {info.get('overageDisabledReason') or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
