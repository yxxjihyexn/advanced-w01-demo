"""저장된 실행 결과 재채점 확인 (설계안 4-5-1 (6), 2026-11-27 추가). 모델 호출 없음.

평가 코드를 보완한 뒤, 기존 실행의 채점이 한 글자도 달라지지 않았는지 확인한다.
1) output/eval/<실행>/results.csv의 예측 열로 채점 입력을 다시 만든다(모델 응답 원본은 저장되어 있지 않음).
2) 같은 입력을 '보완 전 코드'(archive/eval_code_before_imp/src)와 '보완 후 코드'(src)로 각각 채점한다(따로 띄운 파이썬 프로세스).
3) 카드별 모든 칸, 요약 숫자·줄, 난이도별·유형별 표, results.csv·errors.csv 내용을 비교한다 → 통과 기준: 차이 0건.
4) 참고: 보완 전 코드의 재채점 결과가 저장된 results.csv·experiments.csv와 같은지도 본다(다르면 '다시 만든 입력'의 한계로 따로 보고).
test 실행은 results.csv가 없어(건별 결과를 만들지 않음) 재채점 대상이 아니다. 카드별 내용은 화면에 출력하지 않는다.

사용법 (프로젝트 폴더에서)
    python -m src.rescore_check
"""
import argparse
import csv
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
OLD_ROOT = PROJECT / "archive" / "eval_code_before_imp"
EVAL_OUT = PROJECT / "output" / "eval"
EXPERIMENTS = PROJECT / "eval" / "experiments.csv"
GOLD_FROM_RESULTS = {"gold_cat": "cat", "gold_status": "status", "gold_stage": "stage", "gold_order": "order", "gold_product": "product",
                     "gold_safety": "safety", "gold_prio": "prio", "gold_missing": "missing", "difficulty": "difficulty",
                     "tag_name": "tag_name", "typ": "typ", "text": "text", "split": "split"}


def read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        data = list(csv.reader(f))
    return data[0], data[1:]


def experiments_by_run() -> dict[str, dict]:
    with open(EXPERIMENTS, encoding="utf-8-sig", newline="") as f:
        return {r["run_id"]: r for r in csv.DictReader(f)}


# ------------------------------------------------------------------ 입력 다시 만들기 -----
def _num(v: str, kind=int):
    if v == "" or v is None:
        return None
    return kind(float(v)) if kind is int else kind(v)


def rebuild(mode: str, d: dict, card: dict) -> tuple[dict, dict]:
    """results.csv 한 줄(d: 칸 이름 → 값)과 카드 파일의 카드로 (채점용 카드, 채점 입력)을 만든다."""
    card = dict(card)
    for k, ck in GOLD_FROM_RESULTS.items():
        if k in d:
            card[ck] = d[k]
    wrong = [w.strip() for w in d.get("wrong", "").split(",") if w.strip()]
    tokens = {"input_tokens": _num(d.get("input_tokens", "0")) or 0, "output_tokens": _num(d.get("output_tokens", "0")) or 0,
              "cache_creation_input_tokens": _num(d.get("cache_write", "0")) or 0,
              "cache_read_input_tokens": _num(d.get("cache_read", "0")) or 0}
    if mode == "e2e":
        stopped, reason = d.get("pred_stopped_at", ""), d.get("pred_reason", "")
        steps = []
        if d.get("sec_classify", "") != "":
            bad = stopped == "분류" and reason == "스키마 검사 실패"
            steps.append({"name": "분류", "called": True, "seconds": float(d["sec_classify"]),
                          "result": None if bad else {"category": d.get("pred_cat", ""), "safety_risk": d.get("pred_safety") == "Y",
                                                      "answerable": None}})
        if d.get("sec_extract", "") != "":
            bad = stopped == "추출" and reason == "스키마 검사 실패"
            steps.append({"name": "추출", "called": True, "seconds": float(d["sec_extract"]),
                          "result": None if bad else {"order_id": d.get("pred_order") or None, "product": d.get("pred_product") or None}})
            if stopped == "주문 조회":
                steps.append({"name": "주문 조회", "called": True, "seconds": 0.0, "result": "NOT_FOUND"})
            elif d.get("pred_order") and d.get("pred_status") != "error" and stopped not in ("추출",):
                steps.append({"name": "주문 조회", "called": True, "seconds": 0.0, "result": "FOUND"})
        if d.get("sec_score", "") != "":
            steps.append({"name": "스코어", "called": True, "seconds": float(d["sec_score"])})
        result = None
        if d.get("pred_prio_final", ""):
            result = {"priority_label": d["pred_prio_final"], "raw_priority_label": d.get("pred_prio_raw", ""), "score": "",
                      "override": d.get("override") or None, "reasoning": d.get("reasoning", "")}
        rec = {"status": d["pred_status"], "stopped_at": stopped or None, "reason": reason or None,
               "missing_info": [m for m in d.get("pred_missing", "").split(";") if m], "steps": steps, "result": result,
               "totals": {"ai_calls": _num(d.get("ai_calls", "0")) or 0, **tokens, "seconds": float(d.get("seconds_sum") or 0)}}
        return card, rec
    res = {**tokens, "seconds": float(d.get("seconds") or 0)}
    if "API 오류" in wrong:
        res["api_error"] = "재구성: API 오류"
    if mode in ("classify", "merged"):
        exp = d.get("gold_answerable_expected", "")
        if exp == "Y" and card.get("status") == "insufficient_info" and card.get("stage") == "분류·추출":
            card["stage"] = "주문 조회"
        elif exp == "N":
            card["status"], card["stage"] = "insufficient_info", "분류·추출"
    if mode == "extract" and "gold_issue_null" in d:
        if d["gold_issue_null"] == "Y" and "내용" not in card.get("missing", ""):
            card["missing"] = "문의 내용"
        elif d["gold_issue_null"] == "N" and "내용" in card.get("missing", ""):
            card["missing"] = ""
    parsed: dict = {}
    if mode in ("classify", "merged"):
        if d.get("pred_cat", ""):
            parsed["category"] = d["pred_cat"]
        ans = d.get("pred_answerable", "")
        if ans in ("True", "False"):
            parsed["answerable"] = ans == "True"
        parsed["missing_info"] = [m for m in d.get("pred_missing", "").split(";") if m]
        if d.get("pred_safety", "") in ("Y", "N"):
            parsed["safety_risk"] = d["pred_safety"] == "Y"
    if mode in ("extract", "merged"):
        parsed["order_id"] = d.get("pred_order") or None
        parsed["product"] = d.get("pred_product") or None
        parsed["issue_summary"] = None if d.get("pred_issue_null") == "Y" else (d.get("pred_issue") or "재구성")
    if mode == "score":
        if d.get("pred_prio_raw", ""):
            parsed["priority_label"] = d["pred_prio_raw"]
        parsed["score"] = d.get("pred_score", "")
        parsed["reasoning"] = d.get("reasoning", "")
        res["problems"] = ["재구성: 스키마 위반"] if "스키마 위반" in wrong else []
    res["schema_problems"] = ["재구성: 스키마 위반"] if "스키마 위반" in wrong and mode != "score" else []
    res["hallucination_flags"] = ["재구성: 환각"] if "환각 주문번호·상품" in wrong else []
    res["parsed"] = parsed if (parsed and not (res["schema_problems"] and not any(v for v in parsed.values()))) else None
    return card, res


# ------------------------------------------------------------------ 채점 (프로세스 하나 = 코드 한 벌) -----
def worker(root: Path, out_dir: Path, plan_path: Path) -> None:
    sys.path[:] = [str(root)] + [p for p in sys.path[1:]]
    from src import config  # 보관본 코드도 데이터 파일은 프로젝트 것을 읽게 경로만 맞춘다 (보관본 파일은 고치지 않음)
    config.ROOT = PROJECT
    for name, sub in (("DATA_DIR", "data"), ("EVAL_DIR", "eval"), ("OUTPUT_DIR", "output"), ("PROMPTS_DIR", "prompts"), ("SCHEMAS_DIR", "schemas")):
        setattr(config, name, PROJECT / sub)
    config.ORDERS_CSV, config.INQUIRIES_CSV = config.DATA_DIR / "orders.csv", config.DATA_DIR / "inquiries.csv"
    config.FEWSHOT_CSV, config.GOLDEN_CSV = config.DATA_DIR / "fewshot.csv", config.EVAL_DIR / "golden.csv"
    assert Path(config.__file__).resolve().parent.parent == root.resolve(), "다른 코드 묶음을 읽었어요"
    from src import eval_isolated as iso
    from src import eval_metrics as met
    from src import eval_report as rep
    from src.validate_cards import load_cards
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    cache: dict[str, dict] = {}
    for run in plan:
        mode, cards_path = run["mode"], run["cards_path"]
        if cards_path not in cache:
            cache[cards_path] = {c["card_id"]: c for c in load_cards(Path(cards_path))}
        header, body = read_rows(Path(run["results"]))
        label_to_key = {label: key for key, label in rep.columns_for(mode)}
        rows = []
        for values in body:
            d = {label_to_key[h]: v for h, v in zip(header, values) if h in label_to_key}
            card, inp = rebuild(mode, d, cache[cards_path][d["card_id"]])
            score = {"e2e": met.score_e2e, "classify": met.score_classify, "extract": iso.score_extract,
                     "score": iso.score_score, "merged": iso.score_merged}[mode]
            rows.append(score(card, inp))
        summ = {"e2e": met.summarize_e2e, "classify": met.summarize_classify, "extract": iso.summarize_extract,
                "score": iso.summarize_score, "merged": iso.summarize_merged}[mode](rows)
        tables = iso.breakdown_tables(rows, mode, include_tags=True)
        res_csv, err_csv = out_dir / f"{run['run_id']}_results.csv", out_dir / f"{run['run_id']}_errors.csv"
        rep.write_results_csv(res_csv, rows, mode)
        rep.write_errors_csv(err_csv, rows, mode)
        out = {"rows": rows, "numbers": summ["numbers"], "lines": summ["lines"], "stage_costs": summ.get("stage_costs"),
               "tables": tables, "results_csv": res_csv.read_text(encoding="utf-8-sig"),
               "errors_csv": err_csv.read_text(encoding="utf-8-sig"), "code_files": [met.__file__, iso.__file__, rep.__file__]}
        (out_dir / f"{run['run_id']}.json").write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")


# ------------------------------------------------------------------ 비교 -----
def diff_parts(a: dict, b: dict) -> list[str]:
    parts = []
    if len(a["rows"]) != len(b["rows"]):
        parts.append("카드 수")
    else:
        cols = set()
        for ra, rb in zip(a["rows"], b["rows"]):
            for k in set(ra) | set(rb):
                if ra.get(k, "<없음>") != rb.get(k, "<없음>"):
                    cols.add(k)
        if cols:
            parts.append("카드별 칸(" + ", ".join(sorted(cols)) + ")")
    for k, label in (("numbers", "요약 숫자"), ("lines", "요약 줄"), ("stage_costs", "단계별 비용"), ("tables", "난이도별·유형별 표"),
                     ("results_csv", "results.csv 내용"), ("errors_csv", "errors.csv 내용")):
        if json.dumps(a[k], sort_keys=True) != json.dumps(b[k], sort_keys=True):
            if k == "numbers":
                keys = sorted(x for x in set(a[k]) | set(b[k]) if a[k].get(x, "<없음>") != b[k].get(x, "<없음>"))
                parts.append(f"{label}({', '.join(keys)})")
            else:
                parts.append(label)
    return parts


def vs_saved(run: dict, old: dict, exp_row: dict | None) -> tuple[list[str], list[str]]:
    """보완 전 코드의 재채점 결과 vs 저장된 results.csv·experiments.csv. (다른 results 열 이름, 다른 experiments 키)."""
    header, body = read_rows(Path(run["results"]))
    reader = csv.reader(io.StringIO(old["results_csv"], newline=""))  # 문장 안 줄바꿈을 지키려고 줄 단위로 자르지 않는다
    new_header = next(reader)
    new_body = list(reader)
    cols = set()
    if len(new_body) != len(body):
        cols.add("(줄 수)")
    for h in header:
        if h not in new_header:
            cols.add(f"{h}(재채점에 없는 열)")
            continue
        j, i = new_header.index(h), header.index(h)
        if any(nb[j] != b[i] for nb, b in zip(new_body, body)):
            cols.add(h)
    keys = []
    if exp_row:
        for k, v in old["numbers"].items():
            if k in exp_row and exp_row[k] != "":
                s = "" if v is None else (f"{v:.4f}" if isinstance(v, float) else str(v))
                if s != exp_row[k]:
                    keys.append(k)
    return sorted(cols), keys


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", nargs=3, metavar=("ROOT", "OUT", "PLAN"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), Path(args.worker[1]), Path(args.worker[2]))
        return 0

    exps = experiments_by_run()
    runs_dirs = sorted(p for p in EVAL_OUT.iterdir() if p.is_dir())
    plan, not_scored = [], []
    for d in runs_dirs:
        res = d / "results.csv"
        if not res.exists():
            files = sorted(x.name for x in d.iterdir())
            not_scored.append((d.name, "빈 폴더" if not files else "results.csv 없음(" + ", ".join(files) + ")",
                               exps.get(d.name, {}).get("split", "?")))
            continue
        e = exps.get(d.name)
        if e is None:
            not_scored.append((d.name, "experiments.csv에 줄이 없음", "?"))
            continue
        cards_file = e.get("cards_file") or ""
        if not cards_file:  # 열이 생기기 전 실행: 카드ID가 모두 들어 있는 파일을 쓴다(정답 칸은 results.csv 값을 쓴다)
            _, body = read_rows(res)
            cards_file = "cards_v4.xlsx" if body and body[0][0].startswith("R") else "cards_v3.xlsx"
        plan.append({"run_id": d.name, "mode": e["mode"], "split": e["split"], "results": str(res),
                     "cards_path": str(PROJECT / "eval" / cards_file), "cards_file": cards_file, "cards_file_recorded": bool(e.get("cards_file"))})
    no_folder = [rid for rid in exps if not (EVAL_OUT / rid).is_dir()]

    tmp = Path(tempfile.mkdtemp(prefix="rescore_"))
    (tmp / "old").mkdir()
    (tmp / "new").mkdir()
    plan_path = tmp / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    for name, root in (("old", OLD_ROOT), ("new", PROJECT)):
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", str(root), str(tmp / name), str(plan_path)],
                           capture_output=True, text=True, encoding="utf-8", cwd=str(tmp))
        if r.returncode != 0:
            print(f"[{name}] 채점 프로세스 오류:\n{r.stderr[-3000:]}")
            return 2

    modes: dict[str, int] = {}
    n_diff = n_base = 0
    imp_runs = []
    saved_diff = []
    print(f"재채점 대상: results.csv가 있는 실행 {len(plan)}개 (보완 전 코드: {OLD_ROOT.relative_to(PROJECT)}\\src, 보완 후 코드: src)")
    for run in plan:
        modes[run["mode"]] = modes.get(run["mode"], 0) + 1
        a = json.loads((tmp / "old" / f"{run['run_id']}.json").read_text(encoding="utf-8"))
        b = json.loads((tmp / "new" / f"{run['run_id']}.json").read_text(encoding="utf-8"))
        if run["cards_file"] == "cards_imp.xlsx":
            # 판정용 실행(보완 후에 생김): 보완 전 코드에는 판정용 칸이 없어 전·후 비교 대상이 아니다.
            # 대신 보완 후 코드로 다시 채점한 results.csv가 저장된 것과 같은지(판정용 열 포함) 본다.
            cols, keys = vs_saved(run, b, exps.get(run["run_id"]))
            imp_runs.append((run["run_id"], cols, keys))
            print(f"  {run['run_id']} {run['mode']:8s} {run['split']} 카드 {len(b['rows']):3d}건 (cards_imp.xlsx, 판정용): "
                  "보완 후 코드 재채점 vs 저장값 " + ("같음" if not cols and not keys else f"다름 - 열 {cols} / experiments {keys}"))
            continue
        parts = diff_parts(a, b)
        n_diff += bool(parts)
        n_base += 1
        cols, keys = vs_saved(run, a, exps.get(run["run_id"]))
        if cols or keys:
            saved_diff.append((run["run_id"], cols, keys))
        print(f"  {run['run_id']} {run['mode']:8s} {run['split']} 카드 {len(a['rows']):3d}건 ({run['cards_file']}"
              f"{'' if run['cards_file_recorded'] else ', 기록 없음→추정'}): 보완 전·후 "
              + ("일치" if not parts else "불일치 - " + "; ".join(parts)))
    first = plan[0]["run_id"]
    for name in ("old", "new"):
        files = json.loads((tmp / name / f"{first}.json").read_text(encoding="utf-8"))["code_files"]
        print(f"  채점에 쓴 코드({'보완 전' if name == 'old' else '보완 후'}): " + ", ".join(str(Path(f).resolve().relative_to(PROJECT)) for f in files))
    print("모드별: " + ", ".join(f"{k} {v}" for k, v in sorted(modes.items())))
    print(f"재채점하지 않은 폴더 {len(not_scored)}개: " + "; ".join(f"{rid} [{why}, 분할 {sp}]" for rid, why, sp in not_scored))
    print(f"experiments.csv {len(exps)}줄 중 결과 폴더가 없는 줄 {len(no_folder)}개: {', '.join(no_folder) or '없음'}")
    print("\n[참고] 보완 전 코드의 재채점 vs 저장된 results.csv·experiments.csv (다시 만든 입력이 원래 채점을 재현하는지)")
    if not saved_diff:
        print(f"  {n_base}개 실행 모두 같음")
    for rid, cols, keys in saved_diff:
        print(f"  {rid}: results.csv 다른 열 {cols or '없음'} / experiments.csv 다른 값 {keys or '없음'}")
    imp_bad = [r for r in imp_runs if r[1] or r[2]]
    print(f"\n결과: 기존 실행 보완 전·후 차이 {n_diff}/{n_base}개 → " + ("통과(차이 0건)" if n_diff == 0 else "불통과")
          + f" / 판정용 실행 {len(imp_runs)}개: 보완 후 코드 재채점 vs 저장값 다름 {len(imp_bad)}개")
    print(f"(임시 파일: {tmp})")
    return 0 if n_diff == 0 and not imp_bad else 1


if __name__ == "__main__":
    sys.exit(main())
