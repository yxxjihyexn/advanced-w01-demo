"""고도화 A 단위 검사. 모델을 부르지 않는다 (분류·추출·스코어를 가짜 응답으로 바꿔 끼움).

검사
 1) date_resolve 카드별 검사 (설계안 2-3 표: I05 지난주 화요일→11-17 등) + 보조 표현
 2) 상품명+구매일 장부 검색: 판정용 A 카드 9건의 후보 수가 보조 정답과 같고, I01~I04는 정답 주문 1건
 3) A를 켠 파이프라인: 후보 1건 → 정상, '주문 조회' 기록에 실제 쓴 주문번호·찾은 방법이 남음 / 여러 건·0건·못 읽음 → 정보 부족
 4) 추출: 구매일 표현이 원문에 없으면 버림(오류로 멈추지 않음)
 5) 꺼진 상태(변수 없음, A0_route_only)에서 A 구현 전 파이프라인·지시문·스키마와 결과가 같음 (보관본 archive/src_before_a)
사용법:
    python -m src.test_a
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from src import config

PROJECT = Path(__file__).resolve().parent.parent
OLD_SRC = PROJECT / "archive" / "src_before_a"
REF = date(2026, 11, 24)
results: list[tuple[bool, str]] = []


def check(ok: bool, desc: str) -> None:
    results.append((ok, desc))
    print(f"{'OK  ' if ok else 'FAIL'} {desc}")


# ---------------------------------------------------------------- 1) date_resolve -----
DATE_CASES = [
    ("I05", "지난주 화요일", "2026-11-17"), ("I07", "이번 달 20일", "2026-11-20"), ("I08", "어제", "2026-11-23"),
    ("I09", "지난주 월요일", "2026-11-16"), ("I04", "그저께", "2026-11-22"), ("I04", "그제", "2026-11-22"),
    ("I03", "지난주 목요일", "2026-11-19"), ("I01", "11월 19일", "2026-11-19"), ("I02", "11/18", "2026-11-18"),
    ("I06", "11월 17일", "2026-11-17"),
    ("보조", "이번 주 화요일", "2026-11-24"), ("보조", "이번 주 수요일", None), ("보조", "이번 달 25일", None),
    ("보조", "며칠 전", None), ("보조", "얼마 전", None), ("보조", "주말에", None), ("보조", "11.20", "2026-11-20"),
    ("보조", "3일 전", "2026-11-21"), ("보조", "지난달 30일", "2026-10-30"), ("보조", "11월 19일에", "2026-11-19"),
    ("보조", "지난주 목요일에", "2026-11-19"), ("보조", "11월 31일", None), ("보조", "", None), ("보조", None, None),
]


def test_dates() -> None:
    from src.date_resolve import resolve
    for cid, expr, want in DATE_CASES:
        got = resolve(expr, REF)
        got_s = got.isoformat() if got else None
        check(got_s == want, f"date_resolve {cid} '{expr}' → {got_s} (기대 {want})")
    # 기준일을 입력으로 받는지 (실제 오늘 날짜가 섞이지 않음): 기준일을 바꾸면 결과도 바뀐다
    check(resolve("어제", date(2026, 12, 1)) == date(2026, 11, 30), "기준일을 입력으로 받음 (12-01의 어제 = 11-30)")
    check(resolve("어제") == date(2026, 11, 23), "기본 기준일 = config.REFERENCE_DATE (2026-11-24)")


# ------------------------------------------------------------- 2) 장부 검색 -----
def test_ledger() -> None:
    from src.imp_extra import load_extra
    from src.validate_cards import load_cards
    from src.order_lookup import canonical_product, find_by_product_date
    extra = load_extra()
    for c in load_cards(config.EVAL_DIR / "cards_imp.xlsx"):
        e = extra[c["card_id"]]
        if not e["purchase_date"]:
            continue
        name = canonical_product(c["product"])
        found = find_by_product_date(name, e["purchase_date"])
        ok = len(found) == int(e["ledger_candidates"]) and (c["tag"] != "IA1" or found == [c["order"]])
        check(ok, f"장부 검색 {c['card_id']} {name} {e['purchase_date']} → {len(found)}건 {found if len(found) <= 1 else ''}"
                  f"(보조 정답 {e['ledger_candidates']}건{', 정답 ' + c['order'] if c['tag'] == 'IA1' else ''})")
    for short, want in [("이어폰", "무선 이어폰"), ("블투 스피커", "블루투스 스피커"), ("체중계", "스마트 체중계"),
                        ("배터리", "보조배터리"), ("워치", "스마트워치"), ("usb c케이블", "USB-C 케이블"), ("아령", None), (None, None)]:
        check(canonical_product(short) == want, f"상품명 맞추기 '{short}' → {canonical_product(short)} (기대 {want})")


# ------------------------------------------------------------- 3) 파이프라인 -----
CALL = {"stop_reason": "end_turn", "input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0, "seconds": 0.0}


def fake(module, cls: dict, ext: dict) -> list[str]:
    calls: list[str] = []

    def classify_one(client, inquiry, *a):
        calls.append("분류")
        return {**CALL, "parsed": cls, "schema_problems": []}

    def extract_one(client, inquiry, *a):
        calls.append("추출")
        return {**CALL, "parsed": dict(ext), "schema_problems": [], "hallucination_flags": []}

    def score_call(client, inquiry, chain, *a):
        calls.append(f"스코어({chain['order_id']})")
        return {**CALL, "parsed": {"priority_label": "중", "score": 3, "reasoning": "-"}, "problems": [], "guide_hits": []}

    module.classify_one, module.extract_one, module.score_call = classify_one, extract_one, score_call
    return calls


def run(module, variant: str, cls: dict, ext: dict, typ: str = "문의"):
    module.config.VARIANT = variant
    calls = fake(module, cls, ext)
    schemas = {"classify": ({}, {}), "extract": ({}, {}), "score": ({}, {})}
    rec = module.run_pipeline(None, {"inquiry_id": "T", "type": typ, "text": "테스트 문장"}, schemas)
    return rec, calls


def C(answerable, missing, cat="배송", safety=False):
    return {"category": cat, "answerable": answerable, "missing_info": missing, "safety_risk": safety}


def E(order=None, product="무선 이어폰", date_text="11월 19일에", issue="늦음"):
    return {"order_id": order, "product": product, "issue_summary": issue, "purchase_date_text": date_text}


def test_pipeline() -> None:
    from src import pipeline as pl
    saved = (config.VARIANT, pl.classify_one, pl.extract_one, pl.score_call)
    try:
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E())
        look = next(s for s in rec["steps"] if s["name"] == "주문 조회")
        check(rec["status"] == "ok" and look.get("order_id") == "ORD-1184" and look.get("order_source") == "상품명+구매일"
              and calls == ["분류", "추출", "스코어(ORD-1184)"] and rec["order_search"]["candidates"] == ["ORD-1184"]
              and any("고객 확인 필요" in n for n in rec["notes"]),
              f"A 켬, 후보 1건(I01 형태) → 정상, 기록의 주문 조회 단계에 실제 쓴 주문 {look.get('order_id')}·{look.get('order_source')}, "
              f"스코어에 그 주문을 넘김 {calls}")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E(product="보조배터리", date_text="지난주 화요일에"))
        check(rec["status"] == "insufficient_info" and rec["stopped_at"] == "추출" and rec["missing_info"] == ["주문번호"]
              and len(rec["order_search"]["candidates"]) == 4 and calls == ["분류", "추출"],
              f"A 켬, 후보 여러 건(I05 형태) → 정보 부족(추출), 후보 {len(rec['order_search']['candidates'])}건 기록, 이유 '{rec['reason']}'")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E(product="스마트워치", date_text="어제"))
        check(rec["status"] == "insufficient_info" and rec["order_search"]["candidates"] == [] and calls == ["분류", "추출"],
              f"A 켬, 후보 0건(I08 형태) → 정보 부족, 이유 '{rec['reason']}'")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E(date_text=None))
        check(rec["status"] == "insufficient_info" and rec["reason"] == "A: 구매일을 읽을 수 없음",
              f"A 켬, 구매일 표현 없음(I10 형태) → 정보 부족, 이유 '{rec['reason']}'")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E(date_text="며칠 전"))
        check(rec["status"] == "insufficient_info" and rec["reason"] == "A: 구매일을 읽을 수 없음", "A 켬, 막연한 표현('며칠 전') → 정보 부족")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E(product=None))
        check(rec["status"] == "insufficient_info" and rec["reason"] == "A: 상품명을 읽을 수 없음", "A 켬, 상품명 없음 → 정보 부족")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호", "문제 내용"]), E())
        check(rec["stopped_at"] == "분류" and calls == ["분류"], "A 켬, 주문번호 말고 다른 정보도 부족 → 지금처럼 분류에서 멈춤(검색 안 함)")
        rec, calls = run(pl, "A_product_date", C(True, []), E(order="ORD-1180"))
        look = next(s for s in rec["steps"] if s["name"] == "주문 조회")
        check(rec["status"] == "ok" and look.get("order_id") == "ORD-1180" and look.get("order_source") == "추출"
              and "order_search" not in rec, "A 켬, 글에 주문번호 있음 → 검색하지 않고 추출 번호 사용(기록: 추출)")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"], cat="품질", safety=True), E())
        check(rec["status"] == "ok" and "order_search" not in rec and calls == ["분류", "추출", "스코어(없음)"],
              "A 켬, 안전 위험 글 → 지금처럼 주문번호 없이 우선 접수(검색 안 함, A-6)")
        rec, calls = run(pl, "A_product_date", C(False, ["주문번호"]), E(), typ="리뷰")
        check("order_search" not in rec, "A 켬, 리뷰형 글 → 검색 안 함(A-6)")
        rec, calls = run(pl, "A0_route_only", C(False, ["주문번호"]), E())
        check(rec["status"] == "insufficient_info" and rec["reason"] == pl.A0_STOP_REASON and "order_search" not in rec,
              "A-0만 켬 → 검색 없이 추출에서 멈춤(A-0 측정 때와 같음)")
        rec, calls = run(pl, "", C(False, ["주문번호"]), E())
        check(rec["stopped_at"] == "분류" and calls == ["분류"], "모두 끔 → 분류에서 멈춤(지금과 같음)")
    finally:
        config.VARIANT, pl.classify_one, pl.extract_one, pl.score_call = saved


# ------------------------------------------------------------- 4) 추출: 원문에 없는 구매일 표현 -----
def test_extract_drop() -> None:
    from src import extract as ex

    def client_with(payload: dict):
        resp = SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))],
                               model="fake", stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1, cache_creation_input_tokens=0, cache_read_input_tokens=0))
        return SimpleNamespace(messages=SimpleNamespace(create=lambda **k: resp))

    saved = config.VARIANT
    try:
        config.VARIANT = "A_product_date"
        from src.schema_store import load_stage_schemas
        full, api = load_stage_schemas()["extract"]
        inq = {"inquiry_id": "T", "type": "문의", "text": "지난주 목요일에 주문한 키보드요, 환불하고 싶어요"}
        r = ex.extract_one(client_with({"order_id": None, "product": "키보드", "issue_summary": "환불 요청", "purchase_date_text": "11월 19일"}), inq, full, api)
        check(r["parsed"]["purchase_date_text"] is None and r["date_text_dropped"] == "11월 19일" and not r["hallucination_flags"]
              and not r["schema_problems"], "추출이 구매일을 바꿔 씀('11월 19일', 원문은 '지난주 목요일') → 버림, 오류·환각으로 세지 않음")
        r = ex.extract_one(client_with({"order_id": None, "product": "키보드", "issue_summary": "환불 요청", "purchase_date_text": "지난주 목요일에"}), inq, full, api)
        check(r["parsed"]["purchase_date_text"] == "지난주 목요일에" and r["date_text_dropped"] is None, "원문 그대로 옮긴 표현 → 그대로 둠")
        check("purchase_date_text" in full["properties"] and "purchase_date_text" in full["required"], "A 켬: 추출 스키마에 구매일 표현 칸(필수, null 허용)")
    finally:
        config.VARIANT = saved


# ------------------------------------------------------------- 5) 꺼진 상태 = A 구현 전 -----
def _load_old(name: str):
    spec = importlib.util.spec_from_file_location(f"old_{name}", OLD_SRC / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_off_same() -> None:
    from src import prompts, schema_store
    old_prompts, old_schema = _load_old("prompts"), _load_old("schema_store")
    saved = config.VARIANT
    try:
        for variant in ("", "A0_route_only"):
            config.VARIANT = variant
            for stage in ("classify", "extract", "score"):
                check(prompts.build_system(stage) == old_prompts.build_system(stage),
                      f"지시문 같음 (변수 '{variant or '없음'}', {stage})")
            check(json.dumps(schema_store.load_stage_schemas(), sort_keys=True, ensure_ascii=False)
                  == json.dumps(old_schema.load_stage_schemas(), sort_keys=True, ensure_ascii=False),
                  f"스키마 같음 (변수 '{variant or '없음'}', 분류·추출·스코어·합친 호출)")
        config.VARIANT = "A_product_date"
        check(prompts.A_DATE_RULE in prompts.build_system("extract") and prompts.build_system("classify") == old_prompts.build_system("classify")
              and prompts.build_system("score") == old_prompts.build_system("score"),
              "A 켬: 추출 지시문에만 구매일 단락이 더해지고 분류·스코어 지시문은 그대로")
    finally:
        config.VARIANT = saved
    # 파이프라인: A 구현 전 보관본(src_before_a)과 같은 가짜 응답으로 비교 (따로 띄운 프로세스)
    tmp = Path(tempfile.mkdtemp(prefix="test_a_"))
    pkg = tmp / "src"
    pkg.mkdir()
    for f in OLD_SRC.glob("*.py"):
        (pkg / f.name).write_bytes(f.read_bytes())
    (pkg / "test_a.py").write_bytes(Path(__file__).read_bytes())
    outs = []
    for root in (tmp, PROJECT):
        r = subprocess.run([sys.executable, "-c", (
            "import sys; sys.path.insert(0, sys.argv[1]); import json; from pathlib import Path\n"
            "from src import config; P=Path(sys.argv[2]); config.ORDERS_CSV=P/'data'/'orders.csv'\n"
            "from src import test_a; print(json.dumps(test_a.off_records(), ensure_ascii=False))"), str(root), str(PROJECT)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(tmp))
        if r.returncode != 0:
            check(False, f"꺼진 상태 비교 프로세스 오류: {r.stderr[-500:]}")
            return
        outs.append(json.loads(r.stdout.strip().splitlines()[-1]))
    check(outs[0] == outs[1], f"꺼진 상태 파이프라인 결과가 A 구현 전과 같음 ({len(outs[0])}가지 경우: 변수 없음·A0_route_only × 분류·추출 응답 × 문의·리뷰; "
                              "새로 더한 기록 칸 order_source·order_id 제외)")


def off_records() -> list:
    """꺼진 상태(변수 없음, A0_route_only)에서 여러 가짜 응답으로 파이프라인을 돌린 결과. 새 기록 칸은 빼고 비교한다."""
    from src import pipeline as module
    cls_list = [C(False, ["주문번호"]), C(False, ["주문번호", "문제 내용"]), C(False, ["문제 내용"]), C(True, []),
                C(False, ["주문번호"], cat="상품설명"), C(False, ["주문번호"], cat="품질", safety=True), C(True, [], cat="기타")]
    ext_list = [E(), E(order="ORD-1180"), E(order="ORD-9999"), E(issue=None), E(product=None, date_text=None)]
    out = []
    for variant in ("", "A0_route_only"):
        for cls in cls_list:
            for ext in ext_list:
                for typ in ("문의", "리뷰"):
                    ext_old = {k: v for k, v in ext.items() if k != "purchase_date_text"}  # 꺼진 상태 스키마에는 이 칸이 없다
                    rec, calls = run(module, variant, cls, ext_old, typ)
                    rec.pop("order_source", None)
                    for s in rec["steps"]:
                        s.pop("order_id", None)
                        s.pop("order_source", None)
                        if s["name"] == "주문 조회":
                            s.pop("seconds", None)  # 코드 단계의 실제 걸린 시간은 실행마다 다르다
                    out.append([variant, rec, calls])
    return out


def main() -> int:
    print("[1] date_resolve 카드별 검사")
    test_dates()
    print("\n[2] 상품명+구매일 장부 검색")
    test_ledger()
    print("\n[3] A를 켠 파이프라인 (가짜 응답)")
    test_pipeline()
    print("\n[4] 추출: 원문에 없는 구매일 표현")
    test_extract_drop()
    print("\n[5] 꺼진 상태 = A 구현 전")
    test_off_same()
    fails = sum(1 for ok, _ in results if not ok)
    print(f"\n{len(results) - fails}/{len(results)} 통과" + (f", 실패 {fails}" if fails else ""))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
