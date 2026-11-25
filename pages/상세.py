"""상세 화면: 문의 1건의 원문, 분류, 추출, 주문 조회 결과, 점수와 근거, 처리 상태."""
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_common as ui  # noqa: E402

st.set_page_config(page_title="문의 상세", layout="wide")
ui.inject_css()

# 목록 화면에서 아래로 스크롤한 채 넘어오면 상단이 잘려 보이므로, 이 화면을 열 때 맨 위로 올린다.
import streamlit.components.v1 as components  # noqa: E402
components.html(
    "<script>const d=window.parent.document;"
    "for (const s of ['[data-testid=\"stMain\"]','section.main','[data-testid=\"stAppViewContainer\"]'])"
    "{const e=d.querySelector(s); if(e){e.scrollTo(0,0);}} window.parent.scrollTo(0,0);</script>",
    height=0)

store = ui.load_store()
ids = [r["inquiry_id"] for r in store["records"]]
selected = st.session_state.get("selected_id") or (st.query_params.get("id"))
if selected not in ids:
    selected = None

top = st.columns([1, 3])
if top[0].button("← 목록으로"):
    st.switch_page("app.py")
if not ids:
    st.info("처리된 문의가 없습니다.")
    st.stop()
pick = top[1].selectbox("문의 선택", ids, index=ids.index(selected) if selected else 0,
                        label_visibility="collapsed")
st.session_state["selected_id"] = pick
rec = ui.get_record(store, pick)
row = ui.make_row(rec)

# ------------------------------------------------------------ 처리 상태
st.title(f"문의 {pick}")
status = rec["status"]
if status == "ok":
    st.success("처리 상태: 정상 (스코어링까지 완료)")
elif status == "insufficient_info":
    st.warning(f"처리 상태: 정보 부족으로 멈춤 — 멈춘 단계 '{rec['stopped_at']}'")
    st.write(f"이유: {rec['reason']}")
    st.markdown(f"**필요 정보:** {', '.join(rec.get('missing_info') or []) or '-'}")
else:
    st.error(f"처리 상태: 오류 — 멈춘 단계 '{rec['stopped_at']}' / {rec['reason']}")
for note in rec.get("notes", []):
    st.info(note)

meta = []
if rec.get("received_at"):
    meta.append(f"접수 시각 {rec['received_at']}")
if rec.get("inquiry_type"):
    meta.append(f"유형 {rec['inquiry_type']}")
meta.append("화면 접수" if rec.get("source") == "ui" else "기존 시연 데이터")
st.caption(" · ".join(meta))

# ------------------------------------------------------------ 원문
st.subheader("원문")
st.info(rec["inquiry_text"])

col1, col2 = st.columns(2, gap="large")

# ------------------------------------------------------------ 분류 / 추출
cls = ui.step_result(rec, "분류")
ext = ui.step_result(rec, "추출")
with col1:
    st.subheader("분류")
    if cls:
        st.write(f"- 카테고리: **{cls.get('category')}**")
        st.write(f"- 답변 가능: {'예' if cls.get('answerable') else '아니오'}")
        if cls.get("missing_info"):
            st.write(f"- 부족한 정보: {', '.join(cls['missing_info'])}")
        st.write(f"- 안전 위험 의심: {'예' if cls.get('safety_risk') else '아니오'}")
    else:
        st.caption("이 단계는 실행되지 않았습니다.")

    st.subheader("추출")
    if ext:
        st.write(f"- 주문번호: **{ext.get('order_id') or '없음'}**")
        st.write(f"- 상품: {ext.get('product') or '없음'}")
        st.write(f"- 문제 요약: {ext.get('issue_summary') or '없음'}")
    else:
        st.caption("이 단계는 앞 단계에서 멈춰 실행되지 않았습니다.")

# ------------------------------------------------------------ 주문 조회
with col2:
    st.subheader("주문 조회 결과")
    lookup_step = next((s for s in rec.get("steps", []) if s["name"] == "주문 조회"), None)
    if not lookup_step or not lookup_step.get("called"):
        st.caption("조회하지 않았습니다 (주문번호 없음 또는 앞 단계에서 멈춤).")
    elif lookup_step.get("result") == "NOT_FOUND":
        st.write("주문 목록에 없는 주문번호입니다.")
    else:
        try:   # 코드로만 다시 조회 (모델 호출 없음)
            from src.order_lookup import lookup_order
            o = lookup_order(ext["order_id"])
        except Exception:
            o = None
        if o and o.get("result") == "FOUND":
            st.table({
                "항목": ["주문번호", "상품", "주문 상태", "결제 금액", "주문일", "배송 예정일", "배송 완료일",
                      "지연 일수", "조회 기준일"],
                "값": [o["order_id"], o["product"], o["status"], f"{o['amount']:,}원", o["order_date"],
                      o["expected_delivery"] or "-", o["delivered_date"] or "-",
                      "-" if o["delay_days"] is None else f"{o['delay_days']}일", o["reference_date"]],
            })
        else:
            st.write("조회됨 (상세 내용을 다시 불러오지 못했습니다).")

    # ------------------------------------------------------------ 점수와 근거
    st.subheader("점수와 근거")
    res = rec.get("result")
    if res:
        st.markdown(f"**우선순위** {ui.priority_badge(res['priority_label'])} · **점수** {res['score']}점")
        if res.get("override"):
            st.warning(f"보정: {res['override']}")
        st.write(res.get("reasoning") or "")
        if res.get("guide_hits"):
            st.caption("근거로 언급된 기준: " + ", ".join(res["guide_hits"]))
    else:
        st.caption("스코어링 전에 멈춰 점수가 없습니다.")

with st.expander("단계별 처리 기록 (호출·시간)"):
    for s in rec.get("steps", []):
        if not s.get("called"):
            st.write(f"- {s['name']} [{s['kind']}]: 실행 안 함")
        elif s["kind"] == "코드":
            st.write(f"- {s['name']} [코드]: 결과 {s.get('result')}")
        else:
            st.write(f"- {s['name']} [AI]: {s.get('seconds', 0):.1f}초 · 입력 {s.get('input_tokens', 0)} / "
                     f"출력 {s.get('output_tokens', 0)} 토큰")
