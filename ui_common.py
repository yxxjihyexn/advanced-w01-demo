"""화면(Streamlit) 공용 코드: 큐 파일 읽기·저장, 표 행 만들기, 문의 제출(파이프라인 호출).

- 큐 데이터는 output/ui_queue.json 에 output/queue.json 과 같은 형식으로 저장한다.
  처음 한 번만 output/queue.json 을 읽어서 시작 데이터로 복사한다(원본은 건드리지 않는다).
- 문의 번호(W001...)는 이 화면에서 붙인다. data/inquiries.csv 는 건드리지 않는다.
- 파이프라인(src/pipeline.py)은 호출만 한다. 모델 호출은 submit_inquiry() 안에서만 일어난다.
"""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SEED_QUEUE = ROOT / "output" / "queue.json"
UI_QUEUE = ROOT / "output" / "ui_queue.json"
MAX_LENGTH = 1000          # src/intake.py 의 MAX_LENGTH 와 같은 값
KINDS = ("문의", "리뷰")
TIMEOUT_SECONDS = 150      # 문의 1건 처리에 기다려 주는 최대 시간

CUSTOMER_RETRY_MESSAGE = "잠시 후 다시 시도해 주세요. 접수 중 문제가 생겼습니다."

PRIORITY_COLOR = {"상": "red", "중": "orange", "하": "green"}
STATUS_TEXT = {"ok": "정상", "insufficient_info": "정보 부족", "error": "오류"}


class SubmitError(Exception):
    """제출 처리 중 실패(한도, 시간 초과, 실행 실패 등). 큐 데이터는 바꾸지 않는다."""


# ---------------------------------------------------------------- 저장·읽기
def _empty_store() -> dict:
    return {"run_id": "ui", "run_time": "", "limit": None,
            "counts": {"total": 0, "ok": 0, "insufficient_info": 0, "error": 0},
            "ranking": [], "insufficient": [], "errors": [], "records": []}


def load_store() -> dict:
    """ui_queue.json 을 읽는다. 없으면 queue.json 을 복사해서 시작한다(없으면 빈 큐)."""
    if not UI_QUEUE.exists():
        data = _empty_store()
        if SEED_QUEUE.exists():
            data = json.loads(SEED_QUEUE.read_text(encoding="utf-8"))
        save_store(data)
        return data
    return json.loads(UI_QUEUE.read_text(encoding="utf-8"))


def save_store(data: dict) -> None:
    UI_QUEUE.parent.mkdir(parents=True, exist_ok=True)
    tmp = UI_QUEUE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, UI_QUEUE)   # 쓰다가 끊겨도 기존 파일이 깨지지 않게 교체 방식으로 저장


def step_result(rec: dict, name: str):
    for s in rec.get("steps", []):
        if s["name"] == name and s.get("called"):
            return s.get("result")
    return None


def get_record(store: dict, inquiry_id: str) -> dict | None:
    for r in store["records"]:
        if r["inquiry_id"] == inquiry_id:
            return r
    return None


# ---------------------------------------------------------------- 표 행
def make_row(rec: dict) -> dict:
    cls = step_result(rec, "분류") or {}
    ext = step_result(rec, "추출") or {}
    status = rec["status"]
    res = rec.get("result") or {}
    row = {
        "id": rec["inquiry_id"],
        "status": status,
        "status_text": STATUS_TEXT.get(status, status),
        "priority": res.get("priority_label") if status == "ok" else None,
        "score": res.get("score") if status == "ok" else None,
        "category": cls.get("category") or "-",
        "order_id": ext.get("order_id") or "-",
        "summary": ext.get("issue_summary") or "-",
        "need": list(rec.get("missing_info") or []),
        "safety": bool(res.get("safety_risk") or rec.get("safety_risk")),
        "reason": rec.get("reason"),
        "text": rec.get("inquiry_text", ""),
    }
    if status != "ok" and row["summary"] == "-":
        row["summary"] = (row["text"][:40] + "…") if len(row["text"]) > 40 else row["text"]
    return row


def make_rows(store: dict) -> list[dict]:
    """정상(점수 높은 순) → 정보 부족 → 오류 순서."""
    rows = []
    for i, r in enumerate(store["records"]):
        row = make_row(r)
        row["seq"] = i          # 저장 순서(클수록 최근에 처리됨). 최신순 정렬에 쓴다.
        row["received_at"] = r.get("received_at")
        rows.append(row)
    order = {"ok": 0, "insufficient_info": 1, "error": 2}
    rows.sort(key=lambda x: (order.get(x["status"], 3), -(x["score"] or 0), x["id"]))
    return rows


# ---------------------------------------------------------------- 제출
def next_web_id(store: dict) -> str:
    nums = [int(m.group(1)) for r in store["records"]
            if (m := re.fullmatch(r"W(\d+)", r["inquiry_id"]))]
    return f"W{max(nums, default=0) + 1:03d}"


def validate_text(text: str, kind: str) -> str:
    """고객에게 보여 줄 안내문을 돌려준다. 문제가 없으면 빈 문자열."""
    text = (text or "").strip()
    if not text:
        return "문의 내용을 입력해 주세요."
    if len(text) > MAX_LENGTH:
        return f"내용이 너무 깁니다 ({len(text)}자). {MAX_LENGTH}자 이내로 줄여 주세요."
    if kind not in KINDS:
        return "문의 유형을 선택해 주세요."
    return ""


def _run(inquiry: dict) -> dict:
    # 여기서 처음으로 파이프라인과 모델 호출 객체를 불러온다(화면만 볼 때는 불러오지 않음).
    from dotenv import load_dotenv
    from src import config
    from src.llm import make_client
    from src.pipeline import run_pipeline
    from src.schema_store import load_stage_schemas
    load_dotenv(config.ROOT / ".env")
    return run_pipeline(make_client(), inquiry, load_stage_schemas())


def submit_inquiry(text: str, kind: str) -> str:
    """문의 1건을 파이프라인으로 처리해 큐에 저장하고 접수번호를 돌려준다.

    실패하면 SubmitError 를 던지고 ui_queue.json 은 그대로 둔다.
    """
    text = text.strip()
    store = load_store()
    inquiry_id = next_web_id(store)
    inquiry = {"inquiry_id": inquiry_id, "type": kind, "text": text,
               "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "source": "ui"}
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        rec = pool.submit(_run, inquiry).result(timeout=TIMEOUT_SECONDS)
    except FutureTimeout as e:
        raise SubmitError("시간 초과") from e
    except Exception as e:  # 한도, 실행 실패 등 무엇이든 저장하지 않고 중단
        raise SubmitError(f"{type(e).__name__}: {e}") from e
    finally:
        pool.shutdown(wait=False)

    if rec.get("status") == "error":   # 스키마 검사 실패 등 파이프라인 내부 오류도 저장하지 않는다
        raise SubmitError(f"처리 오류: {rec.get('stopped_at')} / {rec.get('reason')}")

    rec["received_at"] = inquiry["created_at"]
    rec["inquiry_type"] = kind
    rec["source"] = "ui"

    # 저장 직전에 다시 읽어서(다른 탭의 접수를 덮어쓰지 않게) 붙인다.
    store = load_store()
    if get_record(store, inquiry_id):
        inquiry_id = next_web_id(store)
        rec["inquiry_id"] = inquiry_id
    store["records"].append(rec)
    from src.run_queue import build_queue   # 기존 큐 만드는 함수를 호출만 한다
    queue = build_queue(store["records"])
    store.update(queue)
    store["run_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    store["counts"] = {"total": len(store["records"]), "ok": len(queue["ranking"]),
                       "insufficient_info": len(queue["insufficient"]), "error": len(queue["errors"])}
    save_store(store)
    return inquiry_id


def priority_badge(label: str | None) -> str:
    if label in PRIORITY_COLOR:
        return f":{PRIORITY_COLOR[label]}[**{label}**]"
    return "-"


# ---------------------------------------------------------------- 화면 색상 (파랑 계열)
THEME_CSS = """
<style>
:root {
  --c-key: #2563EB; --c-dark: #1E3A8A; --c-press: #1D4ED8;
  --c-light: #DBEAFE; --c-faint: #EFF6FF;
  --c-ink: #0D253D; --c-ink2: #273951; --c-sub: #64748D;
  --c-line: #E3E8EE; --c-input: #A8C3DE;
  --c-bg: #F6F9FC; --c-card: #FFFFFF;
  --sh1: rgba(0,55,112,.08) 0 1px 3px;
  --sh2: rgba(0,55,112,.08) 0 8px 24px, rgba(0,55,112,.04) 0 2px 6px;
}
html, body, .stApp, .stApp * { font-family: "Inter", "Segoe UI", "Malgun Gothic", "Apple SD Gothic Neo", sans-serif; }
.stApp { background: var(--c-bg); color: var(--c-ink); font-feature-settings: "ss01"; }
.stApp [class*="material"], .stApp [data-testid="stIconMaterial"] { font-family: "Material Symbols Rounded" !important; }
.block-container { padding-top: 2rem; max-width: 1400px; }
/* 글꼴: 제목은 얇게(300) + 살짝 좁은 자간, 숫자는 같은 폭(tnum) */
h1, h2, h3, h4, h5 { color: var(--c-dark) !important; font-weight: 400 !important; letter-spacing: -0.02em; }
h1 { font-size: 2rem !important; }
h2, h3 { font-size: 1.35rem !important; }
.stApp p, .stApp li, .stApp label { color: var(--c-ink); font-weight: 400; }
[data-testid="stCaptionContainer"], .stCaption, .stApp small { color: var(--c-sub) !important; font-size: 13px; }
.stApp table, .stApp [data-testid="stMetricValue"], .stApp .stMarkdown { font-variant-numeric: tabular-nums; }
a { color: var(--c-key) !important; text-decoration: none; }
/* 버튼: 알약 모양, 8px 16px */
.stButton > button, .stFormSubmitButton > button { border-radius: 9999px; padding: 8px 16px; font-weight: 400;
  background: var(--c-card); color: var(--c-key); border: 1px solid var(--c-key); box-shadow: none; }
.stButton > button:hover { background: var(--c-faint); color: var(--c-press); border-color: var(--c-press); }
.stButton > button:active { background: var(--c-press); color: #fff; }
.stFormSubmitButton > button { background: var(--c-key); color: #fff; border-color: var(--c-key); }
.stFormSubmitButton > button:hover, .stFormSubmitButton > button:active { background: var(--c-press); border-color: var(--c-press); color: #fff; }
.stFormSubmitButton > button p { color: #fff; }
[data-testid="stColumn"] .stButton > button { padding: 6px 8px; white-space: nowrap; }
[data-testid="stColumn"] .stMarkdown p { word-break: keep-all; }
/* 카드: 흰 바탕, 12px 모서리, 1px 테두리, 옅은 그림자 */
[data-testid="stForm"], [data-testid="stVerticalBlockBorderWrapper"] { background: var(--c-card);
  border: 1px solid var(--c-line) !important; border-radius: 12px; box-shadow: var(--sh1); padding: 8px; }
[data-testid="stForm"] { padding: 24px; }
[data-testid="stExpander"] { background: var(--c-card); border: 1px solid var(--c-line); border-radius: 12px; box-shadow: var(--sh1); }
[data-testid="stMetric"] { background: var(--c-card); border: 1px solid var(--c-line); border-radius: 12px;
  box-shadow: var(--sh1); padding: 16px; }
[data-testid="stMetricValue"] { color: var(--c-dark); font-weight: 300; font-size: 1.7rem; letter-spacing: -0.02em; }
[data-testid="stMetricLabel"] p { color: var(--c-sub); font-size: 13px; }
[data-testid="stAlertContainer"] { border-radius: 8px; }
/* ---- 고객 화면(휴대폰 틀) / CS 내부 화면(상담 콘솔) 분리 ---- */
.st-key-phone { width: 100%; margin: 8px auto 0; background: #FFFFFF; border: 10px solid var(--c-ink);
  border-radius: 40px; padding: 32px 16px 24px; box-shadow: var(--sh2); position: relative; box-sizing: border-box;
  aspect-ratio: 9 / 19.5; --pw: clamp(256px, calc((100vh - 240px) * 9 / 19.5), 300px); width: min(100%, var(--pw)); min-height: 0; overflow-y: auto; }
.st-key-phone::before { content: ""; position: absolute; top: 0; left: 50%; transform: translateX(-50%);
  width: 96px; height: 18px; background: var(--c-ink); border-radius: 0 0 14px 14px; }
.st-key-phone .ph-status { display: flex; justify-content: space-between; font-size: 11px; color: var(--c-sub); margin: -6px 4px 14px; }
.st-key-phone .ph-title { font-size: 1.3rem; color: var(--c-dark); letter-spacing: -0.02em; }
.st-key-phone .ph-sub { font-size: 13px; color: var(--c-sub); margin: 4px 0 8px; line-height: 1.5; }
.st-key-phone [data-testid="stForm"] { border: 0 !important; box-shadow: none; padding: 0; background: transparent; }
.st-key-phone .stFormSubmitButton > button { width: 100%; padding: 12px 16px; font-size: 15px; }
.st-key-phone [data-testid="stAlertContainer"] { border-radius: 14px; }
[data-testid="stColumn"]:has(.st-key-cs_bar) { background: #E8EEF5; border: 1px solid var(--c-line); border-radius: 14px;
  padding: 0 16px 16px; overflow: hidden; }
.st-key-cs_bar { margin: 0 -16px 8px; width: calc(100% + 32px) !important; max-width: none !important; background: var(--c-ink); padding: 12px 18px; }
.cs-bar { display: flex; justify-content: space-between; align-items: center; gap: 12px; color: #fff; }
.cs-bar b { font-weight: 400; font-size: 1.1rem; letter-spacing: -0.01em; color: #fff; }
.cs-bar span { font-size: 12px; color: #B9C7D8; border: 1px solid #3B5470; border-radius: 9999px; padding: 2px 10px; white-space: nowrap; }
.st-key-queue_list p, .st-key-queue_head p { font-size: 13px; }
@media (max-width: 800px) {
  [data-testid="stMetric"] { padding: 10px; }
  [data-testid="stMetricValue"] { font-size: 1.3rem; }
}
/* 요약 카드 전체가 버튼: 투명한 버튼을 카드 위에 덮는다. 선택된 카드는 파랑 테두리 */
[class*="st-key-kpi_"] { position: relative; }
[class*="st-key-kpi_"] [data-testid="stElementContainer"]:has(.stButton) { position: absolute; inset: 0; z-index: 2; }
[class*="st-key-kpi_"] .stButton, [class*="st-key-kpi_"] .stButton > button { width: 100%; height: 100%; }
[class*="st-key-kpi_"] .stButton > button { opacity: 0; cursor: pointer; border-radius: 12px; }
[class*="st-key-kpi_"]:hover [data-testid="stMetric"] { border-color: var(--c-key); }
[class*="st-key-kpi_"][class*="-sel"] [data-testid="stMetric"] { border-color: var(--c-key); background: var(--c-faint);
  box-shadow: 0 0 0 1px var(--c-key); }
/* 요약 카드 숫자: 우선순위 의미색 */
[class*="st-key-kpi_hi"] [data-testid="stMetricValue"], [class*="st-key-kpi_hi"] [data-testid="stMetricValue"] p { color: #B91C1C; }
[class*="st-key-kpi_mid"] [data-testid="stMetricValue"], [class*="st-key-kpi_mid"] [data-testid="stMetricValue"] p { color: #B45309; }
[class*="st-key-kpi_low"] [data-testid="stMetricValue"], [class*="st-key-kpi_low"] [data-testid="stMetricValue"] p { color: #15803D; }
[class*="st-key-kpi_need"] [data-testid="stMetricValue"], [class*="st-key-kpi_need"] [data-testid="stMetricValue"] p { color: #6D28D9; }
/* 입력칸: 6px 모서리, 차가운 파랑 테두리, 포커스는 키 컬러 */
[data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div { background: var(--c-card) !important;
  border: 1px solid var(--c-input) !important; border-radius: 6px !important; box-shadow: none !important; }
.stTextArea textarea, .stTextInput input { background: transparent !important; border: 0 !important; box-shadow: none !important;
  color: var(--c-ink); }
[data-baseweb="input"]:focus-within, [data-baseweb="textarea"]:focus-within { border-color: var(--c-key) !important;
  box-shadow: 0 0 0 1px var(--c-key) !important; }
/* 칩·알약: 연한 파랑 바탕 + 진한 파랑 글자, 알약 모양 */
[data-baseweb="tag"] { background: var(--c-light) !important; color: var(--c-dark) !important; border-radius: 9999px !important; }
[data-testid="stPills"] button, [data-testid="stSegmentedControl"] button { border-radius: 9999px !important; border-color: var(--c-line); }
[data-testid="stPills"] button[aria-checked="true"], [data-testid="stPills"] button[kind="pillsActive"],
[data-testid="stSegmentedControl"] button[aria-checked="true"],
[data-testid="stSegmentedControl"] button[kind="segmented_controlActive"] {
  background: var(--c-light) !important; color: var(--c-dark) !important; border-color: var(--c-key) !important; }
/* 표: 머리글은 옅은 회청색 바탕 + 작은 보조 글자 */
hr { border-color: var(--c-line); }
[data-testid="stTable"] table { border: 1px solid var(--c-line); border-radius: 8px; }
[data-testid="stTable"] th { background: var(--c-bg); color: var(--c-sub); font-weight: 400; font-size: 13px; }

/* ---- 4포인트 시스템: 간격 4·8·12·16·20·24, 글자 12/14/16/20/24 (줄 높이 16/20/24/28/32) ---- */
h1 { font-size: 24px !important; line-height: 32px !important; }
h2, h3 { font-size: 20px !important; line-height: 28px !important; }
.stApp p { font-size: 14px; line-height: 20px; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { font-size: 12px !important; line-height: 16px !important; }
[data-testid="stWidgetLabel"] p { font-size: 12px; line-height: 16px; color: var(--c-sub); }
.cs-bar b { font-size: 16px; line-height: 24px; }
.cs-bar span { font-size: 12px; line-height: 16px; padding: 4px 8px; }
.st-key-cs_bar { padding: 12px 20px; margin: 0 -16px 4px; }
[data-testid="stColumn"]:has(.st-key-cs_bar) [data-testid="stVerticalBlock"] { gap: 12px; }
.st-key-kpi_row [data-testid="stHorizontalBlock"] { gap: 8px; }
[data-testid="stMetric"] { padding: 12px 16px; }
[data-testid="stMetricValue"], [data-testid="stMetricValue"] p { font-size: 24px !important; line-height: 32px !important; }
[data-testid="stMetricLabel"] p { font-size: 12px; line-height: 16px; }
[data-testid="stMetricLabel"], [data-testid="stMetricLabel"] div { white-space: normal !important; overflow: visible !important; text-overflow: clip !important; }
@media (max-width: 1100px) {
  .st-key-kpi_row [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; }
  .st-key-kpi_row [data-testid="stColumn"] { flex: 1 1 calc(33.333% - 8px) !important; min-width: calc(33.333% - 8px) !important; }
}
/* 목록: 한 건 = 한 줄(구분선), 칸 사이 16px, 위아래 16px */
.st-key-queue_head [data-testid="stHorizontalBlock"] { gap: 12px; padding: 4px 16px 0; flex-wrap: nowrap !important; }
.st-key-queue_list [data-testid="stVerticalBlock"] { gap: 0 !important; }
.st-key-queue_list [data-testid="stColumn"] [data-testid="stVerticalBlock"] { gap: 4px !important; }
.st-key-queue_list [data-testid="stHorizontalBlock"] { gap: 12px; padding: 12px 16px; border-bottom: 1px solid var(--c-line); flex-wrap: nowrap !important; }
.st-key-queue_list [data-testid="stHorizontalBlock"]:hover { background: var(--c-bg); }
.st-key-queue_list [data-testid="stMarkdownContainer"], .st-key-queue_list [data-testid="stCaptionContainer"] { margin: 0 !important; }
.st-key-queue_list [data-testid="stColumn"] { min-width: 0 !important; }
.st-key-queue_list [data-testid="stElementContainer"] { flex-shrink: 0 !important; height: auto !important; min-height: fit-content; }
.st-key-queue_list [data-testid="stColumn"], .st-key-queue_list [data-testid="stColumn"] > [data-testid="stVerticalBlock"] { height: auto !important; }

.st-key-queue_list p { font-size: 14px; line-height: 20px; margin: 0; word-break: keep-all; overflow-wrap: anywhere; }
.st-key-queue_list [data-testid="stCaptionContainer"] p { font-size: 12px; line-height: 16px; color: var(--c-sub); }
.st-key-queue_list .stButton > button { min-height: 32px; padding: 4px 8px; font-size: 14px; }
.pb { display: inline-block; font-size: 12px; line-height: 16px; font-weight: 500; padding: 2px 8px; border-radius: 9999px; white-space: nowrap; }
.pb-hi { color: #B91C1C; background: #FEE2E2; } .pb-mid { color: #B45309; background: #FEF3C7; }
.pb-low { color: #15803D; background: #DCFCE7; } .pb-need { color: #6D28D9; background: #EDE9FE; }
.pb-err { color: #475569; background: #E2E8F0; }
.pscore { font-size: 12px; line-height: 16px; color: var(--c-sub); margin-left: 8px; }
.st-key-queue_head [data-testid="stColumn"]:last-child, .st-key-queue_list [data-testid="stColumn"]:last-child { flex: 0 0 64px !important; min-width: 64px !important; }
.st-key-queue_list [data-testid="stColumn"]:first-child, .st-key-queue_head [data-testid="stColumn"]:first-child { flex: 0 0 88px !important; min-width: 88px !important; }
.st-key-queue_list .stButton > button p { white-space: nowrap; }

/* ---- 휴대폰 안쪽 배치: 문의 칸을 키워 접수 버튼이 아래쪽에 오게, 제목·설명·유형 사이 간격 확대 ---- */
.st-key-phone { container-type: inline-size; }
.st-key-phone .ph-status { margin-bottom: 20px; }
.st-key-phone .ph-sub { margin: 8px 0 20px; }
.st-key-phone [data-testid="stRadio"] { margin-bottom: 8px; }
.st-key-phone textarea { height: max(120px, calc(216.7cqw - 303px)) !important; min-height: 120px; }
.st-key-cs_bar [data-testid="stMarkdownContainer"], .st-key-cs_bar [data-testid="stMarkdown"] { margin: 0 !important; }
.st-key-cs_bar .cs-bar { min-height: 24px; }

/* ---- 휴대폰은 한 덩어리로 같이 줄어든다: 폭(--pw) 기준 비율로 모서리·테두리·홈·버튼 크기를 정한다 (기준 폭 300px) ---- */
.st-key-phone { border-width: calc(var(--pw) * 0.03); border-radius: calc(var(--pw) * 0.12);
  padding: calc(var(--pw) * 0.1) calc(var(--pw) * 0.05) calc(var(--pw) * 0.07); }
.st-key-phone::before { width: calc(var(--pw) * 0.3); height: calc(var(--pw) * 0.055); border-radius: 0 0 calc(var(--pw) * 0.04) calc(var(--pw) * 0.04); }
.st-key-phone .stFormSubmitButton > button { padding: calc(var(--pw) * 0.03) 16px; font-size: 14px; line-height: 20px; }
.st-key-phone [data-baseweb="textarea"] { border-radius: calc(var(--pw) * 0.025) !important; }
.st-key-phone [data-testid="stAlertContainer"] { border-radius: calc(var(--pw) * 0.04); }

/* ---- 휴대폰 안 화면 구조: 위(제목·설명) / 가운데(입력칸 또는 완료 카드) / 맨 아래(버튼). 높이는 항상 고정 ---- */
.st-key-phone { display: flex; flex-direction: column; overflow: hidden; }
.st-key-phone [data-testid="stElementContainer"]:has([data-testid="stForm"]) { flex: 1 1 auto; min-height: 0; }
.st-key-phone [data-testid="stForm"] { height: 100%; box-sizing: border-box; }
.st-key-phone [data-testid="stForm"] > [data-testid="stVerticalBlock"] { height: 100%; }
.st-key-phone [data-testid="stElementContainer"]:has(.stFormSubmitButton), .st-key-phone_new { margin-top: auto; }
.st-key-phone .ph-msg { min-height: 32px; font-size: 12px; line-height: 16px; color: #B91C1C; margin: 0; }
.st-key-phone [data-testid="stMarkdownContainer"]:has(.ph-msg) { margin: 0 !important; }
.st-key-phone .ph-done { display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;
  gap: 8px; margin-top: 8px; height: max(160px, calc(216.7cqw - 250px)); background: var(--c-faint); border-radius: 12px; padding: 16px; }
.st-key-phone .ph-check { width: 40px; height: 40px; border-radius: 9999px; background: var(--c-key); color: #fff; font-size: 20px;
  line-height: 40px; }
.st-key-phone .ph-done-label { font-size: 12px; line-height: 16px; color: var(--c-sub); }
.st-key-phone .ph-done-id { font-size: 24px; line-height: 32px; color: var(--c-dark); letter-spacing: -0.02em; }
.st-key-phone .ph-done-msg { font-size: 14px; line-height: 20px; color: var(--c-ink2); }

/* 입력칸이 남는 높이를 채운다 (글자 수 줄·버튼이 항상 틀 안, 맨 아래에 온다) */
.st-key-phone [data-testid="stForm"] > [data-testid="stVerticalBlock"] { gap: 8px; }
.st-key-phone [data-testid="stElementContainer"]:has([data-testid="stTextArea"]) { flex: 1 1 0; min-height: 96px; display: flex; flex-direction: column; }
.st-key-phone [data-testid="stTextArea"] { flex: 1 1 0; min-height: 0; height: 100%; }
.st-key-phone [data-testid="stTextAreaRootElement"], .st-key-phone [data-baseweb="textarea"] { flex: 1 1 0; min-height: 0; height: 100%; }
.st-key-phone textarea { height: 100% !important; min-height: 0 !important; resize: none; }
.st-key-phone .ph-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; min-height: 32px; }
.st-key-phone .ph-count { font-size: 12px; line-height: 16px; color: var(--c-sub); white-space: nowrap; font-variant-numeric: tabular-nums; }

.st-key-phone [data-testid="stElementContainer"]:has([data-testid="stForm"]) { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 0; }
.st-key-phone [data-testid="stForm"] { display: flex; flex-direction: column; flex: 1 1 auto; height: auto; min-height: 0; }
.st-key-phone [data-testid="stForm"] > [data-testid="stVerticalBlock"] { flex: 1 1 auto; height: auto; min-height: 0; }
.st-key-phone [data-testid="stElementContainer"]:has([data-testid="stHtml"]) { display: none; }
.st-key-phone > [data-testid="stLayoutWrapper"] { flex: 1 1 auto; min-height: 0; }
.st-key-phone [data-testid="InputInstructions"] { display: none !important; }
</style>
"""


def inject_css() -> None:
    import streamlit as st
    st.markdown(THEME_CSS, unsafe_allow_html=True)
