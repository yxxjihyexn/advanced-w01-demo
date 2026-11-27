"""우선순위 큐: inquiries.csv의 문의를 파이프라인으로 돌려 점수순 표를 만든다.

사용법:
    python -m src.run_queue --limit 5    # 먼저 5건만
    python -m src.run_queue              # 전체

결과:
- 터미널: 점수 높은 순 표, 추가 정보 필요 목록, 오류 목록, 마지막 줄 건수
- output/queue.json: 전체 결과 (순위표 + 정보 부족 + 오류 + 원본 기록)
- output/call_log.csv: 문의 1건마다 호출 단계, 토큰, 캐시 토큰, 응답 시간을 한 줄씩 쌓는다 (실행할 때마다 추가됨)
"""
import argparse
import csv
import json
import sys
import unicodedata
import uuid
from datetime import datetime

import anthropic
from dotenv import load_dotenv

from src import config
from src.data_io import read_csv
from src.llm import API_ERRORS, make_client
from src.pipeline import run_pipeline
from src.schema_store import load_stage_schemas

QUEUE_JSON = config.OUTPUT_DIR / "queue.json"
CALL_LOG = config.OUTPUT_DIR / "call_log.csv"
CALL_LOG_HEADER = [
    "run_id", "run_time", "inquiry_id", "status", "step", "kind",
    "input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "seconds",
]


def step_result(rec: dict, name: str):
    for s in rec["steps"]:
        if s["name"] == name and s.get("called"):
            return s.get("result")
    return None


def disp_width(text: str) -> int:
    """터미널에서 차지하는 칸 수 (한글 등 전각 문자는 2칸)."""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in str(text))


def pad(text, width: int) -> str:
    text = str(text)
    return text + " " * max(0, width - disp_width(text))


def build_queue(records: list[dict]) -> dict:
    ok = [r for r in records if r["status"] == "ok"]
    ok.sort(key=lambda r: (-r["result"]["score"], r["inquiry_id"]))

    ranking = []
    for rank, r in enumerate(ok, 1):
        cls = step_result(r, "분류") or {}
        ext = step_result(r, "추출") or {}
        ranking.append({
            "rank": rank,
            "inquiry_id": r["inquiry_id"],
            "category": cls.get("category", "-"),
            "order_id": ext.get("order_id") or "-",
            "score": r["result"]["score"],
            "priority_label": r["result"]["priority_label"],
            "summary": ext.get("issue_summary") or "-",
            "missing_info": r.get("missing_info", []),
            "safety_risk": r["result"].get("safety_risk", False),
        })

    insufficient = [
        {
            "inquiry_id": r["inquiry_id"],
            "stopped_at": r["stopped_at"],
            "reason": r["reason"],
            "missing_info": r["missing_info"],
        }
        for r in records if r["status"] == "insufficient_info"
    ]
    errors = [
        {"inquiry_id": r["inquiry_id"], "stopped_at": r["stopped_at"], "reason": r["reason"]}
        for r in records if r["status"] == "error"
    ]
    return {"ranking": ranking, "insufficient": insufficient, "errors": errors}


def print_queue(queue: dict, total: int) -> None:
    print()
    print("[우선순위 큐] 점수 높은 순")
    header = [("순위", 4), ("문의ID", 7), ("분류", 9), ("주문ID", 10), ("점수/등급", 9), ("한 줄 요약", 0)]
    print("  ".join(pad(name, w) if w else name for name, w in header))
    print("-" * 100)
    for row in queue["ranking"]:
        score_text = f"{row['score']}점 ({row['priority_label']})"
        cells = [
            (str(row["rank"]), 4), (row["inquiry_id"], 7), (row["category"], 9),
            (row["order_id"], 10), (score_text, 9),
        ]
        suffix = ""
        if row.get("missing_info"):
            suffix = f"  [안전 위험 우선 접수 / 부족한 정보: {', '.join(row['missing_info'])}]"
        print("  ".join(pad(t, w) for t, w in cells) + "  " + row["summary"] + suffix)
    if not queue["ranking"]:
        print("  (정상 처리된 건 없음)")

    print()
    print("[추가 정보 필요] (정보 부족으로 멈춘 건)")
    if not queue["insufficient"]:
        print("  없음")
    for item in queue["insufficient"]:
        print(f"  - {item['inquiry_id']}: 멈춘 단계 '{item['stopped_at']}' / 이유: {item['reason']} / "
              f"부족한 정보: {item['missing_info']}")

    print()
    print("[오류로 멈춘 건]")
    if not queue["errors"]:
        print("  없음")
    for item in queue["errors"]:
        print(f"  - {item['inquiry_id']}: 멈춘 단계 '{item['stopped_at']}' / 이유: {item['reason']}")

    print()
    ok_n = len(queue["ranking"])
    ins_n = len(queue["insufficient"])
    err_n = len(queue["errors"])
    print(f"처리 {total}건 / 정상 {ok_n} / 정보 부족 {ins_n} / 오류 {err_n}")


def append_call_log(run_id: str, run_time: str, records: list[dict]) -> int:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    is_new = not CALL_LOG.exists()
    rows = 0
    with open(CALL_LOG, "a", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(CALL_LOG_HEADER)
        for rec in records:
            for step in rec["steps"]:
                if not step.get("called"):
                    continue
                writer.writerow([
                    run_id, run_time, rec["inquiry_id"], rec["status"], step["name"], step["kind"],
                    step.get("input_tokens", 0), step.get("output_tokens", 0),
                    step.get("cache_creation_input_tokens", 0), step.get("cache_read_input_tokens", 0),
                    f"{step['seconds']:.4f}",
                ])
                rows += 1
    return rows


def error_record(inquiry: dict, message: str) -> dict:
    return {
        "inquiry_id": inquiry["inquiry_id"],
        "inquiry_text": inquiry["text"],
        "steps": [],
        "status": "error",
        "stopped_at": "API 호출",
        "reason": message,
        "missing_info": [],
        "result": None,
        "totals": {"ai_calls": 0, "input_tokens": 0, "output_tokens": 0,
                   "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "seconds": 0.0},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="우선순위 큐 만들기 (8단계)")
    parser.add_argument("--limit", type=int, default=None, help="앞에서부터 N건만 처리 (예: 5)")
    args = parser.parse_args()

    load_dotenv(config.ROOT / ".env")
    inquiries = read_csv(config.INQUIRIES_CSV)
    if args.limit is not None:
        inquiries = inquiries[: args.limit]
    schemas = load_stage_schemas()
    client = make_client()

    run_id = uuid.uuid4().hex[:8]
    run_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"실행 {run_id} ({run_time}) - 문의 {len(inquiries)}건 처리 시작")

    records = []
    for i, inquiry in enumerate(inquiries, 1):
        print(f"  [{i}/{len(inquiries)}] {inquiry['inquiry_id']} ...", flush=True)
        try:
            rec = run_pipeline(client, inquiry, schemas)
        except API_ERRORS as e:
            rec = error_record(inquiry, str(e))
        records.append(rec)

    queue = build_queue(records)
    print_queue(queue, total=len(records))

    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "run_time": run_time,
        "limit": args.limit,
        "counts": {
            "total": len(records),
            "ok": len(queue["ranking"]),
            "insufficient_info": len(queue["insufficient"]),
            "error": len(queue["errors"]),
        },
        **queue,
        "records": records,
    }
    QUEUE_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    rows = append_call_log(run_id, run_time, records)
    print()
    print(f"저장: {QUEUE_JSON}")
    print(f"저장: {CALL_LOG} (이번 실행 {rows}줄 추가)")

    return 0 if not queue["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
