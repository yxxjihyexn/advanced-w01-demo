"""평가 결과 저장: 설정 해시, 건별 결과 CSV, 틀린 건 목록, 엑셀 리포트, experiments.csv.

test 분할 실행에서는 건별 결과와 틀린 건 목록을 만들지 않는다. (test를 보고 다시 튜닝하면 test가 오염되기 때문이다)
"""
import csv
import hashlib
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from src import config

EXPERIMENTS_CSV = config.EVAL_DIR / "experiments.csv"
EVAL_OUT_DIR = config.OUTPUT_DIR / "eval"
TEST_RUNS_JSON = EVAL_OUT_DIR / "test_runs.json"
MAX_TEST_RUNS = 3

EXPERIMENT_COLUMNS = [
    "run_id", "run_time", "name", "change", "split", "mode", "backend", "variant", "n_cards", "workers", "ai_calls", "expected_calls",
    "wall_sec", "cls_acc", "safety_precision", "safety_recall", "answerable_acc",
    "ext_reached", "order_acc", "product_acc", "issue_acc", "status_acc", "miss_n", "miss_rate", "false_block_n", "false_block_rate",
    "pipeline_error_n", "stage_acc", "safety_intake_acc", "scored_n", "final_exact", "final_w1", "raw_exact", "raw_w1",
    "final_severe", "raw_severe", "override_n", "override_fixed", "override_broke",
    "schema_violations", "hallucinations", "api_errors", "avg_call_sec", "p90_call_sec",
    "input_tokens", "output_tokens", "cache_write", "cache_read", "cost_usd", "card_retries",
    "hash_all", "hash_prompts", "hash_fewshot", "hash_schemas", "hash_config", "hash_pipeline", "cards_file",
]

HEADER_FILL = PatternFill("solid", fgColor="1F3864")


# ------------------------------------------------------------------ 설정 해시 -----
def _sha(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(p.name.encode("utf-8"))
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))  # 줄바꿈 차이로 해시가 달라지지 않게 한다
    return h.hexdigest()[:10]


def config_hashes() -> dict:
    """프롬프트, few-shot, 스키마, config(+ 파이프라인 규칙 코드)의 해시. 바뀐 것이 있는지 한눈에 비교하려는 용도."""
    parts = {
        "hash_prompts": _sha(list(config.PROMPTS_DIR.glob("*.md"))),
        "hash_fewshot": _sha([config.FEWSHOT_CSV]),
        "hash_schemas": _sha(list(config.SCHEMAS_DIR.glob("*.json"))),
        "hash_config": _sha([config.ROOT / "src" / "config.py", config.ROOT / "src" / "llm.py"]),
        "hash_pipeline": _sha([config.ROOT / "src" / "pipeline.py"]),
    }
    parts["hash_all"] = hashlib.sha256("|".join(parts.values()).encode()).hexdigest()[:10]
    return parts


# --------------------------------------------------------------- test 실행 횟수 -----
def test_runs_used() -> int:
    if not TEST_RUNS_JSON.exists():
        return 0
    return len(json.loads(TEST_RUNS_JSON.read_text(encoding="utf-8")).get("runs", []))


def record_test_run(run_id: str, name: str, mode: str, n_cards: int, run_time: str) -> int:
    """test 실행을 시작하기 전에 기록한다. (실패해도 한 번 쓴 것으로 센다) 기록 후의 사용 횟수를 돌려준다."""
    EVAL_OUT_DIR.mkdir(parents=True, exist_ok=True)
    data = {"max_runs": MAX_TEST_RUNS, "runs": []}
    if TEST_RUNS_JSON.exists():
        data = json.loads(TEST_RUNS_JSON.read_text(encoding="utf-8"))
    data["runs"].append({"run_id": run_id, "time": run_time, "name": name, "mode": mode, "n_cards": n_cards})
    TEST_RUNS_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(data["runs"])


# ------------------------------------------------------------- experiments.csv -----
def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4f}"
    return v


def _migrate_experiments_header() -> None:
    """열이 늘어난 경우: 원본을 archive/에 남기고, 이전 줄을 열 이름에 맞춰 새 머리글로 다시 쓴다. (내용은 바뀌지 않는다)"""
    with open(EXPERIMENTS_CSV, encoding="utf-8-sig", newline="") as f:
        old = list(csv.reader(f))
    if not old or old[0] == EXPERIMENT_COLUMNS:
        return
    import shutil
    archive = config.ROOT / "archive"
    archive.mkdir(exist_ok=True)
    shutil.copy2(EXPERIMENTS_CSV, archive / "experiments_before_stage2.csv")
    names = old[0]
    with open(EXPERIMENTS_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(EXPERIMENT_COLUMNS)
        for r in old[1:]:
            d = dict(zip(names, r))
            w.writerow([d.get(c, "") for c in EXPERIMENT_COLUMNS])


def append_experiment(row: dict) -> None:
    is_new = not EXPERIMENTS_CSV.exists()
    if not is_new:
        _migrate_experiments_header()
    with open(EXPERIMENTS_CSV, "a", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(EXPERIMENT_COLUMNS)
        writer.writerow([_fmt(row.get(c)) for c in EXPERIMENT_COLUMNS])


# --------------------------------------------------------------- 건별 결과·엑셀 -----
def _cell(v):
    if v is True:
        return "O"
    if v is False:
        return "X"
    if v is None:
        return ""
    if isinstance(v, list):
        return ", ".join(v)
    return v


E2E_COLUMNS = [
    ("card_id", "카드ID"), ("split", "분할"), ("difficulty", "난이도"), ("tag_name", "유형"), ("typ", "글 종류"), ("text", "문장"),
    ("gold_cat", "정답 카테고리"), ("pred_cat", "예측 카테고리"), ("gold_status", "정답 상태"), ("pred_status", "예측 상태"),
    ("gold_stage", "정답 멈춤 단계"), ("pred_stopped_at", "예측 멈춤 단계"), ("pred_reason", "멈춘 이유"),
    ("gold_order", "정답 주문번호"), ("pred_order", "예측 주문번호"), ("gold_product", "정답 상품"), ("pred_product", "예측 상품"),
    ("gold_safety", "정답 안전위험"), ("pred_safety", "예측 안전위험"), ("pred_missing", "예측 부족한 정보"),
    ("gold_prio", "정답 우선순위"), ("pred_prio_final", "예측 우선순위(최종)"), ("pred_prio_raw", "예측 우선순위(모델 원값)"),
    ("override", "안전 위험 보정"), ("wrong", "틀린 항목"), ("reasoning", "근거"),
    ("ai_calls", "AI 호출 수"), ("input_tokens", "입력 토큰"), ("output_tokens", "출력 토큰"), ("cache_write", "캐시 쓰기"),
    ("cache_read", "캐시 읽기"), ("seconds_sum", "호출 시간 합(초)"), ("sec_classify", "분류 호출(초)"),
    ("sec_extract", "추출 호출(초)"), ("sec_score", "스코어 호출(초)"),
]
CLASSIFY_COLUMNS = [
    ("card_id", "카드ID"), ("split", "분할"), ("difficulty", "난이도"), ("tag_name", "유형"), ("typ", "글 종류"), ("text", "문장"),
    ("gold_cat", "정답 카테고리"), ("pred_cat", "예측 카테고리"), ("gold_safety", "정답 안전위험"), ("pred_safety", "예측 안전위험"),
    ("gold_answerable_expected", "정답 answerable"), ("pred_answerable", "예측 answerable"), ("pred_missing", "예측 부족한 정보"),
    ("wrong", "틀린 항목"), ("input_tokens", "입력 토큰"), ("output_tokens", "출력 토큰"), ("cache_write", "캐시 쓰기"),
    ("cache_read", "캐시 읽기"), ("seconds", "호출 시간(초)"),
]


EXTRACT_COLUMNS = [
    ("card_id", "카드ID"), ("split", "분할"), ("difficulty", "난이도"), ("tag_name", "유형"), ("typ", "글 종류"), ("text", "문장"),
    ("gold_order", "정답 주문번호"), ("pred_order", "예측 주문번호"), ("gold_product", "정답 상품"), ("pred_product", "예측 상품"),
    ("gold_issue_null", "정답: 문제 내용 없음(null)"), ("pred_issue_null", "예측: 문제 내용 없음(null)"), ("pred_issue", "예측 문제 요약"),
    ("wrong", "틀린 항목"), ("input_tokens", "입력 토큰"), ("output_tokens", "출력 토큰"), ("cache_write", "캐시 쓰기"),
    ("cache_read", "캐시 읽기"), ("seconds", "호출 시간(초)"),
]
SCORE_COLUMNS = [
    ("card_id", "카드ID"), ("split", "분할"), ("difficulty", "난이도"), ("tag_name", "유형"), ("typ", "글 종류"), ("text", "문장"),
    ("gold_cat", "정답 카테고리(입력)"), ("gold_order", "정답 주문번호(입력)"), ("gold_safety", "정답 안전위험"),
    ("gold_prio", "정답 우선순위"), ("pred_prio_raw", "예측 우선순위(모델 원값)"), ("pred_score", "예측 점수"),
    ("wrong", "틀린 항목"), ("reasoning", "근거"), ("input_tokens", "입력 토큰"), ("output_tokens", "출력 토큰"),
    ("cache_write", "캐시 쓰기"), ("cache_read", "캐시 읽기"), ("seconds", "호출 시간(초)"),
]


MERGED_COLUMNS = CLASSIFY_COLUMNS[:-5] + [c for c in EXTRACT_COLUMNS if c[0] in ("gold_order", "pred_order", "gold_product", "pred_product", "pred_issue_null", "pred_issue")] + CLASSIFY_COLUMNS[-5:]


def columns_for(mode: str):
    return {"e2e": E2E_COLUMNS, "extract": EXTRACT_COLUMNS, "score": SCORE_COLUMNS, "merged": MERGED_COLUMNS}.get(mode, CLASSIFY_COLUMNS)


# 판정용 카드(card_set imp) 실행에서만 덧붙이는 열 (2026-11-27, 설계안 4-5-1 (5)). 기존 열 목록은 그대로 둔다.
IMP_E2E_COLUMNS = [
    ("imp_role", "판정용 역할"), ("gold_text_order", "추출 정답(글에 적힌 번호, 빈칸=null)"), ("order_text_ok", "추출 정답 기준 주문번호"),
    ("pred_final_order", "최종 사용 주문"), ("order_source", "주문을 찾은 방법"), ("final_order_ok", "주문까지 맞음"),
    ("wrong_order", "잘못 특정"), ("wrong_order_kind", "잘못 특정 종류"), ("boundary_wrong", "경계 잘못 잡음"),
]
IMP_EXTRACT_COLUMNS = [("imp_role", "판정용 역할"), ("gold_text_order", "추출 정답(글에 적힌 번호, 빈칸=null)"),
                       ("order_text_ok", "추출 정답 기준 주문번호")]
# A를 켠 실행에서만 (구매일 표현 칸이 있을 때)
IMP_DATE_COLUMNS = [("pred_date_text", "예측 구매일 표현"), ("pred_purchase_date", "코드로 바꾼 구매일"),
                    ("gold_purchase_date", "구매일 정답"), ("date_text_ok", "구매일 표현 맞음")]


def columns_for_rows(mode: str, rows: list[dict]):
    """기존 열 + (판정용 카드 줄이 있을 때만) 판정용 열."""
    cols = columns_for(mode)
    if any("imp_role" in r for r in rows):
        cols = cols + (IMP_E2E_COLUMNS if mode == "e2e" else IMP_EXTRACT_COLUMNS if mode in ("extract", "merged") else [])
        if any("date_text_ok" in r for r in rows):
            cols = cols + IMP_DATE_COLUMNS
    return cols


def gold_summary(r: dict) -> str:
    state = "정상" if r["gold_status"] == "ok" else "정보 부족"
    return f"{r['gold_cat']} / {state} / 주문 {r.get('gold_order') or '없음'} / 우선순위 {r.get('gold_prio') or '-'}"


def pred_summary(r: dict, mode: str) -> str:
    if mode == "merged":
        return (f"{r['pred_cat'] or '-'} / answerable {r['pred_answerable'] or '-'} / 안전 {r['pred_safety'] or '-'} / "
                f"주문 {r['pred_order'] or '없음'} / 상품 {r['pred_product'] or '없음'}")
    if mode == "extract":
        return f"주문 {r['pred_order'] or '없음'} / 상품 {r['pred_product'] or '없음'} / 문제내용없음 {r['pred_issue_null']}"
    if mode == "score":
        return f"우선순위(원값) {r['pred_prio_raw'] or '-'} ({r['pred_score']}점)"
    if mode == "e2e":
        stop = f"({r['pred_stopped_at']})" if r["pred_stopped_at"] else ""
        return (f"{r['pred_cat'] or '-'} / {r['pred_status']}{stop} / 주문 {r['pred_order'] or '없음'} / "
                f"최종 {r['pred_prio_final'] or '-'} (원값 {r['pred_prio_raw'] or '-'})")
    return f"{r['pred_cat'] or '-'} / answerable {r['pred_answerable'] or '-'} / 안전 {r['pred_safety'] or '-'}"


def write_results_csv(path: Path, rows: list[dict], mode: str) -> None:
    cols = columns_for_rows(mode, rows)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([label for _, label in cols])
        for r in rows:
            w.writerow([_cell(r.get(k)) for k, _ in cols])


def write_errors_csv(path: Path, rows: list[dict], mode: str) -> int:
    wrong_rows = [r for r in rows if r["wrong"]]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["카드ID", "난이도", "유형", "문장", "정답", "예측", "틀린 항목"])
        for r in wrong_rows:
            w.writerow([r["card_id"], r["difficulty"], r["tag_name"], r["text"], gold_summary(r), pred_summary(r, mode), ", ".join(r["wrong"])])
    return len(wrong_rows)


def _write_breakdown_sheet(wb, tables: list) -> None:
    ws = wb.create_sheet("난이도별·유형별")
    r = 0
    for title, table in tables:
        r += 1
        ws.cell(row=r, column=1, value=title).font = Font(bold=True, size=13)
        r += 1
        for j, h in enumerate(table["header"], start=1):
            c = ws.cell(row=r, column=j, value=h)
            c.fill, c.font = HEADER_FILL, Font(bold=True, color="FFFFFF")
        for cells in table["rows"]:
            r += 1
            for j, v in enumerate(cells, start=1):
                c = ws.cell(row=r, column=j, value=v)
                if cells[0] == "합계":
                    c.font = Font(bold=True)
        r += 2
    ws.column_dimensions["A"].width = 24
    for col in "BCDEFG":
        ws.column_dimensions[col].width = 20


def write_excel(path: Path, info: list[tuple[str, str]], lines: list[tuple[str, str, str]], rows: list[dict],
                mode: str, include_cases: bool, tables: list | None = None) -> None:
    """엑셀 리포트. include_cases가 False(test)이면 요약 시트만 만든다."""
    wb = Workbook()
    ws = wb.active
    ws.title = "요약"
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 62
    ws.column_dimensions["C"].width = 56
    r = 1
    ws.cell(row=r, column=1, value="실행 정보").font = Font(bold=True, size=13)
    for k, v in info:
        r += 1
        ws.cell(row=r, column=1, value=k)
        ws.cell(row=r, column=2, value=v)
    r += 2
    ws.cell(row=r, column=1, value="지표").font = Font(bold=True, size=13)
    r += 1
    for j, h in enumerate(["구분", "항목", "값"], start=1):
        c = ws.cell(row=r, column=j, value=h)
        c.fill, c.font = HEADER_FILL, Font(bold=True, color="FFFFFF")
    for section, label, value in lines:
        r += 1
        ws.cell(row=r, column=1, value=section)
        ws.cell(row=r, column=2, value=label)
        ws.cell(row=r, column=3, value=value)
    if tables:
        _write_breakdown_sheet(wb, tables)
    if not include_cases:
        ws.cell(row=r + 2, column=1, value="test 실행이라 건별 결과와 틀린 건 목록은 만들지 않았습니다.")
        wb.save(path)
        return

    cols = columns_for_rows(mode, rows)
    ws2 = wb.create_sheet("건별 결과")
    ws2.append([label for _, label in cols])
    for c in ws2[1]:
        c.fill, c.font = HEADER_FILL, Font(bold=True, color="FFFFFF")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in rows:
        ws2.append([_cell(row.get(k)) for k, _ in cols])
    for j, (k, _) in enumerate(cols, start=1):
        ws2.column_dimensions[ws2.cell(row=1, column=j).column_letter].width = 60 if k in ("text", "reasoning", "pred_reason") else 14
    ws2.freeze_panes = "B2"
    ws2.auto_filter.ref = ws2.dimensions

    ws3 = wb.create_sheet("틀린 건")
    ws3.append(["카드ID", "난이도", "유형", "문장", "정답", "예측", "틀린 항목"])
    for c in ws3[1]:
        c.fill, c.font = HEADER_FILL, Font(bold=True, color="FFFFFF")
    for row in rows:
        if row["wrong"]:
            ws3.append([row["card_id"], row["difficulty"], row["tag_name"], row["text"], gold_summary(row),
                        pred_summary(row, mode), ", ".join(row["wrong"])])
    for col, width in zip("ABCDEFG", (9, 8, 22, 60, 38, 46, 28)):
        ws3.column_dimensions[col].width = width
    for row in ws3.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=True)
    wb.save(path)
