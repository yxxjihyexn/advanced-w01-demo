"""평가 실행기 (1~2단계: 격리 분류·추출·스코어 모드, 종단 모드).

사용 예:
    python -m src.eval_run --split dev --mode e2e --limit 30 --workers 4 --name smoke --change "시험"
    python -m src.eval_run --split dev --mode classify --dry-run          # 호출 없이 예상 호출 수만 보기
    python -m src.eval_run --split test --mode e2e --final --yes          # test는 --final이 있어야 하고 최대 3회

모드
  classify : 격리 분류. 분류 호출만 한다 (카드마다 1콜).
  extract  : 격리 추출. 추출 호출만 한다 (원문만 입력, 카드마다 1콜).
  score    : 격리 스코어. 정답 분류·정답 주문번호·정답 상품·DB 주문 정보를 넣고 우선순위만 본다 (정답이 '정상'인 카드만, 1콜).
  e2e      : 종단. 분류 -> 추출 -> 주문 조회 -> 스코어 파이프라인 전체를 실행한다.

안전장치
- 실행 전에 예상 호출 수를 보여 주고, 100콜을 넘으면 --yes가 있어야 실행한다.
- test 분할은 --final이 있어야 실행한다. 실행 횟수는 최대 3회이고 output/eval/test_runs.json에 기록한다.
- test 실행에서는 건별 결과와 틀린 건 목록을 만들지 않는다.
- 첫 카드 하나를 먼저 실행해 프롬프트 캐시를 데운 뒤 나머지를 병렬(--workers)로 실행한다.
- 429·서버 오류·연결 오류는 대기 후 카드 단위로 다시 시도한다 (retry-after 헤더가 있으면 그만큼 기다린다).
"""
import argparse
import random
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import anthropic
from dotenv import load_dotenv

from src import config
from src.classify import classify_one
from src.llm import API_ERRORS, RETRYABLE_ERRORS, make_client
from src.eval_isolated import (breakdown_tables, format_table, score_extract, score_merged, score_score, summarize_extract,
                               summarize_merged, summarize_score)
from src.eval_metrics import CACHE_READ_MULT, CACHE_WRITE_MULT, PLANNED_CALLS, PRICE_INPUT_PER_M, PRICE_OUTPUT_PER_M, project_cost, score_classify, score_e2e, summarize_classify, summarize_e2e
from src.eval_report import (EVAL_OUT_DIR, MAX_TEST_RUNS, append_experiment, config_hashes, record_test_run, test_runs_used,
                             write_errors_csv, write_excel, write_results_csv)
from src.extract import extract_one
from src.merged import merged_one
from src.order_lookup import lookup_order
from src.pipeline import run_pipeline
from src.score import order_info_text, score_call
from src.run_queue import error_record
from src.schema_store import load_stage_schemas
from src.validate_cards import default_path, load_cards

MODES = {"classify": "격리 분류", "extract": "격리 추출", "score": "격리 스코어", "merged": "분류+추출 합친 호출", "e2e": "종단"}
YES_THRESHOLD = 100
MAX_ATTEMPTS = 4
RETRYABLE = RETRYABLE_ERRORS  # API 방식의 429·서버·연결 오류와 헤드리스 방식의 시간 초과·429·실행 실패


# ------------------------------------------------------------------ 카드 고르기 -----
def stratified_sample(cards: list[dict], n: int) -> list[dict]:
    """유형(tag)마다 한 건씩 먼저 고르고, 남은 자리는 나머지에서 고르게 뽑는다. 같은 입력이면 항상 같은 결과."""
    by_tag: dict[str, list[dict]] = {}
    for c in cards:
        by_tag.setdefault(c["tag"], []).append(c)
    tags = sorted(by_tag)
    chosen: list[dict] = []
    if n <= len(tags):
        step = len(tags) / n
        for i in range(n):
            group = by_tag[tags[int(i * step)]]
            chosen.append(group[len(group) // 2])
    else:
        for t in tags:
            chosen.append(by_tag[t][len(by_tag[t]) // 2])
        taken = {c["card_id"] for c in chosen}
        rest = [c for c in cards if c["card_id"] not in taken]
        k = n - len(chosen)
        step = len(rest) / k if k else 0
        chosen += [rest[int(i * step)] for i in range(k)]
    return sorted(chosen, key=lambda c: c["card_id"])


def select_cards(cards: list[dict], split: str, limit: int | None, ids: set[str] | None,
                 mode: str = "e2e") -> tuple[list[dict], list[dict]]:
    pool = [c for c in cards if c["split"] == split]
    skipped = [c for c in pool if not c["text"]]
    pool = [c for c in pool if c["text"]]
    if mode == "score":  # 격리 스코어는 정답이 '정상'인 카드만 (우선순위 정답이 있는 카드)
        pool = [c for c in pool if c["status"] == "ok"]
    if ids:
        pool = [c for c in pool if c["card_id"] in ids]
    if limit is not None and limit < len(pool):
        pool = stratified_sample(pool, limit)
    return pool, skipped


def estimate_calls(cards: list[dict], mode: str) -> tuple[int, int, int]:
    """(최소, 예상, 최대) AI 호출 수."""
    n = len(cards)
    if mode in ("classify", "extract", "score", "merged"):
        return n, n, n
    early = sum(1 for c in cards if c["status"] == "insufficient_info" and c["stage"] == "분류·추출")
    ok = sum(1 for c in cards if c["status"] == "ok")
    if config.MERGED_CALL:  # 분류+추출이 한 번의 호출, 스코어는 정상으로 끝까지 가는 건
        return n, n + ok, 2 * n
    return n, n + (n - early) + ok, 3 * n  # 분류는 모두, 추출은 분류에서 안 멈춘 건, 스코어는 정상으로 끝까지 가는 건


# ------------------------------------------------------------------ 실행·재시도 -----
class Counters:
    def __init__(self):
        self.lock = threading.Lock()
        self.card_retries = 0
        self.abort_reason = None  # 헤드리스 방식에서 오류가 한 번이라도 나면 이유를 적고, 남은 카드는 호출하지 않는다

    def add_retry(self):
        with self.lock:
            self.card_retries += 1


def retry_wait(error: Exception, attempt: int) -> float:
    retry_after = None
    response = getattr(error, "response", None)
    if response is not None:
        try:
            retry_after = float(response.headers.get("retry-after", ""))
        except (TypeError, ValueError):
            retry_after = None
    base = retry_after if retry_after else min(60.0, 5.0 * 2 ** (attempt - 1))
    return base + random.uniform(0.0, 2.0)


def run_one(mode: str, client, schemas: dict, card: dict, counters: Counters) -> dict:
    inquiry = {"inquiry_id": card["card_id"], "type": card["typ"], "text": card["text"]}
    attempts = 0
    strict = config.BACKEND == "cli"  # 헤드리스는 구독 한도를 쓰므로, 오류가 나면 재시도하지 않고 전체를 즉시 멈춘다

    def fail(error: Exception) -> dict:
        with counters.lock:
            if counters.abort_reason is None:
                counters.abort_reason = f"{card['card_id']}: {type(error).__name__}: {str(error)[:240]}"
        return {"card": card, "result": _api_error_result(mode, inquiry, error), "attempts": attempts, "failed": True}

    while True:
        if counters.abort_reason is not None:
            return {"card": card, "result": _api_error_result(mode, inquiry, RuntimeError("앞선 오류로 실행을 멈춰 호출하지 않음")),
                    "attempts": attempts, "skipped": True}
        attempts += 1
        try:
            if mode == "classify":
                result = classify_one(client, inquiry, *schemas["classify"])
            elif mode == "extract":
                result = extract_one(client, inquiry, *schemas["extract"])
            elif mode == "merged":
                result = merged_one(client, inquiry, *schemas["merged"])
            elif mode == "score":
                result = score_call(client, inquiry, gold_chain(card), *schemas["score"])
            else:
                result = run_pipeline(client, inquiry, schemas)
            return {"card": card, "result": result, "attempts": attempts}
        except RETRYABLE as e:
            if strict:
                return fail(e)
            if attempts >= MAX_ATTEMPTS:
                return {"card": card, "result": _api_error_result(mode, inquiry, e), "attempts": attempts}
            counters.add_retry()
            time.sleep(retry_wait(e, attempts))
        except API_ERRORS as e:  # 400 등 다시 해도 소용없는 오류
            if strict:
                return fail(e)
            return {"card": card, "result": _api_error_result(mode, inquiry, e), "attempts": attempts}


def gold_chain(card: dict) -> dict:
    """격리 스코어에 넣는 정답 입력. 문제 요약은 카드에 정답이 없어 '원문 참고'로 대신한다 (원문은 그대로 함께 들어간다)."""
    order = lookup_order(card["order"]) if card["order"] else None
    return {
        "category": card["cat"],
        "order_id": card["order"] or "없음",
        "product": card["product"] or "없음",
        "issue": "원문 참고 (정답 카드에는 문제 요약이 없음)",
        "order_info": order_info_text(order),
    }


def _api_error_result(mode: str, inquiry: dict, error: Exception) -> dict:
    message = f"{type(error).__name__}: {str(error)[:160]}"
    if mode in ("extract", "score", "merged"):
        return {"parsed": None, "schema_problems": [], "problems": [], "hallucination_flags": [], "api_error": message,
                "input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "seconds": 0.0}
    if mode == "classify":
        return {"parsed": None, "schema_problems": [], "api_error": message, "input_tokens": 0, "output_tokens": 0,
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "seconds": 0.0}
    return error_record(inquiry, message)


def execute(cards: list[dict], mode: str, workers: int, client, schemas: dict, counters: Counters) -> tuple[list[dict], float]:
    """첫 카드로 캐시를 데운 뒤 나머지를 병렬 실행한다. (결과 목록, 벽시계 시간)를 돌려준다."""
    total = len(cards)
    # 종단 모드는 스코어까지 가는 카드(정답이 정상인 카드)를 먼저 실행해 세 단계의 캐시를 모두 데운다.
    warm = next((c for c in cards if c["status"] == "ok"), cards[0]) if mode == "e2e" else cards[0]
    rest = [c for c in cards if c is not warm]
    outputs: dict[str, dict] = {}
    started = time.perf_counter()

    out = run_one(mode, client, schemas, warm, counters)
    outputs[warm["card_id"]] = out
    print(f"  [1/{total}] {warm['card_id']} 완료 (캐시 데우기, {time.perf_counter() - started:.1f}초)", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_one, mode, client, schemas, c, counters): c for c in rest}
        for i, fut in enumerate(as_completed(futures), start=2):
            c = futures[fut]
            outputs[c["card_id"]] = fut.result()
            print(f"  [{i}/{total}] {c['card_id']} 완료 ({time.perf_counter() - started:.1f}초 경과)", flush=True)
    wall = time.perf_counter() - started
    return [outputs[c["card_id"]] for c in sorted(cards, key=lambda c: c["card_id"])], wall


# ---------------------------------------------------------------------- 출력 -----
def suspect_lines(rows: list[dict], mode: str) -> list[tuple[str, str, str]]:
    """정답 카드 의심 목록(config.SUSPECT_CARDS)을 뺀 점수를 참고로 한 줄 만든다. 본 점수에는 의심 카드를 그대로 포함한다."""
    sec = "참고: 정답 카드 의심 제외 점수"
    rest = [r for r in rows if r["card_id"] not in config.SUSPECT_CARDS]
    out = len(rows) - len(rest)
    if not out:
        return []

    def f(rs, pred):
        app = [r for r in rs if pred(r) is not None]
        n = sum(1 for r in app if pred(r))
        return f"{n}/{len(app)} ({n / len(app) * 100:.1f}%)" if app else "-"

    note = f"의심 카드 {out}건 제외 후 (본 점수는 의심 카드를 포함)"
    if mode == "classify":
        v = f"카테고리 {f(rest, lambda r: r['cat_ok'])}, 전부 맞음 {f(rest, lambda r: not r['wrong'])}"
    elif mode in ("extract", "merged"):
        v = (f"카테고리 {f(rest, lambda r: r['cat_ok'])}, " if mode == "merged" else "") + f"전부 맞음 {f(rest, lambda r: not r['wrong'])}"
    elif mode == "score":
        v = f"정확 일치 {f(rest, lambda r: r['raw_ok'])}"
    else:
        v = (f"최종 상태 {f(rest, lambda r: r['status_ok'])}, 전부 맞음 {f(rest, lambda r: not r['wrong'])}, "
             f"우선순위(최종) {f(rest, lambda r: r['final_ok'])}")
    return [(sec, note, v)]


def print_lines(lines: list[tuple[str, str, str]]) -> None:
    section = None
    for sec, label, value in lines:
        if sec != section:
            print(f"\n[{sec}]")
            section = sec
        print(f"  {label}: {value}")


def main() -> int:
    parser = argparse.ArgumentParser(description="평가 실행기 (1~2단계)")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--mode", choices=list(MODES), default="e2e", help="classify/extract/score=격리 분류/추출/스코어, merged=분류+추출 합친 호출, e2e=종단")
    parser.add_argument("--limit", type=int, default=None, help="유형별로 고르게 N건만")
    parser.add_argument("--ids", default=None, help="카드ID를 쉼표로 (예: E001,E002)")
    parser.add_argument("--workers", type=int, default=4, help="동시 호출 수")
    parser.add_argument("--yes", action="store_true", help="예상 호출 수가 100콜을 넘어도 실행")
    parser.add_argument("--final", action="store_true", help="test 분할 실행에 필요 (최대 3회)")
    parser.add_argument("--dry-run", action="store_true", help="호출 없이 예상 호출 수만 보여 줌")
    parser.add_argument("--name", default="run", help="실행 이름")
    parser.add_argument("--change", default="", help="이번 실행에서 바꾼 점 (experiments.csv에 기록)")
    parser.add_argument("--cards", default=None, help="카드 엑셀 경로 (기본: 반영본이 있으면 그것)")
    args = parser.parse_args()

    cards_path = default_path() if not args.cards else __import__("pathlib").Path(args.cards)
    all_cards = load_cards(cards_path)
    ids = set(args.ids.split(",")) if args.ids else None
    cards, skipped = select_cards(all_cards, args.split, args.limit, ids, args.mode)
    if not cards:
        print("실행할 카드가 없어요.")
        return 1

    lo, nominal, hi = estimate_calls(cards, args.mode)
    tags = {}
    for c in cards:
        tags[c["tag"]] = tags.get(c["tag"], 0) + 1
    print(f"분할 {args.split} / 모드 {MODES[args.mode]}({args.mode}) / 카드 {len(cards)}건 / 동시 호출 {args.workers} / 카드 파일 {cards_path.name}")
    print(f"유형 구성: " + ", ".join(f"{t} {n}" for t, n in sorted(tags.items())))
    sets = {}
    for c in cards:
        sets[c.get("card_set", "v1")] = sets.get(c.get("card_set", "v1"), 0) + 1
    print("카드 세트: " + ", ".join(f"{k} {v}건" for k, v in sorted(sets.items())))
    if skipped:
        print(f"문장이 비어 있어 건너뜀: {len(skipped)}건 ({', '.join(c['card_id'] for c in skipped)})")
    print(f"예상 AI 호출 수: 최소 {lo} / 예상 약 {nominal} / 최대 {hi}")

    if args.split == "test":
        used = test_runs_used()
        print(f"test 실행 횟수: {used}/{MAX_TEST_RUNS}회 사용")
        if not args.final:
            print("test는 --final이 있어야 실행해요. (튜닝에는 쓰지 않고 마지막 확인에만 씁니다)")
            return 2
        if used >= MAX_TEST_RUNS:
            print(f"test는 최대 {MAX_TEST_RUNS}회까지만 실행할 수 있어요. 이미 {used}회 썼습니다.")
            return 2
    if nominal > YES_THRESHOLD and not args.yes:
        print(f"예상 호출 수 {nominal}콜이 {YES_THRESHOLD}콜을 넘어요. 실행하려면 --yes를 붙여 주세요.")
        return 2
    if args.dry_run:
        print("(--dry-run: 호출하지 않고 끝냈어요)")
        return 0

    load_dotenv(config.ROOT / ".env")
    run_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    run_id = datetime.now().strftime("%Y%m%d-%H%M") + "-" + uuid.uuid4().hex[:4]
    if args.split == "test":
        n_used = record_test_run(run_id, args.name, args.mode, len(cards), run_time)
        print(f"test 실행을 기록했어요: {n_used}/{MAX_TEST_RUNS}회")

    schemas = load_stage_schemas()
    client = make_client()  # config.BACKEND: cli(Claude Code 헤드리스) 또는 api. API 방식은 SDK도 429·서버 오류를 몇 번 다시 시도한다
    counters = Counters()
    print(f"\n실행 {run_id} 시작")
    outputs, wall = execute(cards, args.mode, args.workers, client, schemas, counters)

    if counters.abort_reason:  # 헤드리스 방식: 오류가 나면 재시도하지 않고 여기서 멈춘다 (구독 한도 보호). 일부 결과로 표를 만들지 않는다.
        done = [o["card"]["card_id"] for o in outputs if not o.get("failed") and not o.get("skipped")]
        failed = [o["card"]["card_id"] for o in outputs if o.get("failed")]
        skipped_n = sum(1 for o in outputs if o.get("skipped"))
        print("\n" + "!" * 70)
        print("오류로 실행을 즉시 멈췄어요. 재시도하지 않았고, 이 실행은 표·experiments.csv에 기록하지 않았습니다.")
        print(f"  첫 오류: {counters.abort_reason}")
        print(f"  끝난 카드 {len(done)}/{len(cards)}건, 오류 {len(failed)}건 ({', '.join(failed)}), 호출하지 않고 건너뜀 {skipped_n}건")
        print(f"  걸린 시간 {wall:.1f}초")
        print("!" * 70)
        return 3

    # ---- 채점·집계 ----
    if args.mode == "e2e":
        rows = [score_e2e(o["card"], o["result"]) for o in outputs]
        summary = summarize_e2e(rows)
    elif args.mode == "extract":
        rows = [score_extract(o["card"], o["result"]) for o in outputs]
        summary = summarize_extract(rows)
    elif args.mode == "score":
        rows = [score_score(o["card"], o["result"]) for o in outputs]
        summary = summarize_score(rows)
    elif args.mode == "merged":
        rows = [score_merged(o["card"], o["result"]) for o in outputs]
        summary = summarize_merged(rows)
    else:
        rows = [score_classify(o["card"], o["result"]) for o in outputs]
        summary = summarize_classify(rows)
    nums = summary["numbers"]
    calls = nums["ai_calls"]
    wall_per_call = wall / calls if calls else None
    proj = project_cost(nums["cost_usd"] / calls if calls else None, wall_per_call)
    hashes = config_hashes()

    info = [
        ("실행 번호", run_id), ("시각", run_time), ("이름", args.name), ("바꾼 점", args.change or "-"),
        ("분할 / 모드", f"{args.split} / {MODES[args.mode]}"), ("카드 수", str(len(cards))), ("동시 호출 수", str(args.workers)),
        ("실제 AI 호출 수", f"{calls}회 (예상 약 {nominal}, 최소 {lo}, 최대 {hi})"),
        ("벽시계 시간", f"{wall:.1f}초 (캐시 데우기 포함)"), ("카드 단위 재시도", f"{counters.card_retries}회"),
        ("카드 파일", cards_path.name),
        ("설정 해시", f"전체 {hashes['hash_all']} (프롬프트 {hashes['hash_prompts']}, few-shot {hashes['hash_fewshot']}, "
                  f"스키마 {hashes['hash_schemas']}, config {hashes['hash_config']}, 파이프라인 {hashes['hash_pipeline']})"),
        ("실험 변수", ",".join(x for x in [config.VARIANT, "pass_info(정보·절차 문의 통과)" if config.PASS_INFO_INQUIRIES else "", "pass_info_b(주문번호 있는 정보 문의 통과)" if (config.PASS_INFO_INQUIRIES and config.PASS_INFO_WITH_ORDER) else "", "merged_call(분류+추출 한 번에)" if config.MERGED_CALL else ""] if x) or "없음"),
        ("호출 방식", "Claude Code 헤드리스(claude -p, 로그인)" if config.BACKEND == "cli" else "Anthropic API(API 키)"),
        ("모델 / 생각", f"{config.MODEL} / " + ("헤드리스 기본값(생각 켜짐, 효과 기본)" if config.BACKEND == "cli" else f"{config.THINKING}")),
    ]
    cost_lines = [
        ("비용·시간 추정", "이번 실행 비용 (공식 단가)", f"${nums['cost_usd']:.4f} (호출 {calls}회, 호출당 ${nums['cost_usd'] / calls:.5f}, 카드당 ${nums['cost_usd'] / len(cards):.5f})" if calls else "-"),
        ("비용·시간 추정", "벽시계 시간", f"{wall:.1f}초 (호출당 {wall_per_call:.2f}초, 동시 호출 {args.workers})" if wall_per_call else "-"),
        ("비용·시간 추정", f"앞으로 계획한 전체 {proj['calls']:,}콜의 비용", f"약 ${proj['cost']:.2f}" if proj["cost"] else "-"),
        ("비용·시간 추정", "그 전체 벽시계 시간 (같은 동시 호출 수 가정)", f"약 {proj['wall_min']:.0f}분" if proj["wall_min"] else "-"),
        ("비용·시간 추정", "가정", f"입력 ${PRICE_INPUT_PER_M:.2f} / 출력 ${PRICE_OUTPUT_PER_M:.2f} / 캐시 쓰기 ${PRICE_INPUT_PER_M * CACHE_WRITE_MULT:.3f} / 캐시 읽기 ${PRICE_INPUT_PER_M * CACHE_READ_MULT:.2f} (100만 토큰당, 공식 가격표 기준 계산값. 헤드리스는 1시간 캐시라 쓰기가 입력의 2배)"),
    ]
    all_lines = summary["lines"] + cost_lines + suspect_lines(rows, args.mode)

    print("\n" + "=" * 70)
    print(f"실행 요약: {args.name} ({args.split}, {MODES[args.mode]}, 카드 {len(cards)}건)")
    print("=" * 70)
    for k, v in info:
        print(f"  {k}: {v}")
    print_lines(all_lines)

    # ---- 난이도별·유형별 표 (test에서는 난이도별만) ----
    include_cases = args.split == "dev"
    tables = breakdown_tables(rows, args.mode, include_tags=include_cases)
    method = "헤드리스(claude -p) 방식으로 측정" if config.BACKEND == "cli" else "API 키 방식으로 측정"
    tables = [(f"{title} - {method}", table) for title, table in tables]
    for title, table in tables:
        print(f"\n[{title}]")
        print("\n".join(format_table(table)))

    # ---- 저장 ----
    run_dir = EVAL_OUT_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    write_excel(run_dir / "report.xlsx", info, all_lines, rows, args.mode, include_cases, tables)
    saved = [run_dir / "report.xlsx"]
    n_wrong = None
    if include_cases:
        write_results_csv(run_dir / "results.csv", rows, args.mode)
        n_wrong = write_errors_csv(run_dir / "errors.csv", rows, args.mode)
        saved += [run_dir / "results.csv", run_dir / "errors.csv"]

    exp = {
        "run_id": run_id, "run_time": run_time, "name": args.name, "change": args.change, "split": args.split,
        "mode": args.mode, "backend": config.BACKEND,
        "variant": ",".join(x for x in [config.VARIANT, "pass_info" if config.PASS_INFO_INQUIRIES else "", "pass_info_b" if (config.PASS_INFO_INQUIRIES and config.PASS_INFO_WITH_ORDER) else "", "merged_call" if config.MERGED_CALL else ""] if x), "n_cards": len(cards), "workers": args.workers, "expected_calls": nominal,
        "wall_sec": round(wall, 1), "card_retries": counters.card_retries, "cards_file": cards_path.name,
        **hashes, **nums,
    }
    append_experiment(exp)
    print("\n저장한 파일:")
    for p in saved:
        print(f"  {p}")
    print(f"  {config.EVAL_DIR / 'experiments.csv'} (한 줄 추가)")
    if include_cases:
        print(f"\n틀린 항목이 하나라도 있는 카드: {n_wrong}/{len(cards)}건 (목록은 errors.csv, 엑셀의 '틀린 건' 시트)")
    else:
        print("\ntest 실행이라 건별 결과와 틀린 건 목록은 만들지 않았어요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
