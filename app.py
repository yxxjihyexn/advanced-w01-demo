"""메인 화면: 왼쪽 고객 접수, 오른쪽 CS팀 우선순위 큐.

실행:  .\\.venv\\Scripts\\python.exe -m streamlit run app.py
"""
import html

import streamlit as st

import ui_common as ui

st.set_page_config(page_title="문의 접수·우선순위 큐", layout="wide",
                   initial_sidebar_state="collapsed")
ui.inject_css()

st.title("소형 전자기기 문의 처리 데모")
left, right = st.columns([4, 7], gap="large")

# ------------------------------------------------------------ 왼쪽: 고객 접수 화면
with left:
    st.subheader("고객 접수 화면")
    st.caption("고객에게는 이 화면만 보입니다. (휴대폰으로 접수하는 모습)")
    def new_inquiry():
        """접수 완료 화면 → 입력 화면. 쓰던 내용과 결과를 모두 비운다."""
        for k in ("draft_ta", "draft_kind", "receipt", "receipt_error", "submitting"):
            st.session_state.pop(k, None)
        st.session_state["phone_view"] = "form"

    STATUS = '<div class="ph-status"><span>9:41</span><span>5G ▮▮▮</span></div>'
    view = st.session_state.get("phone_view", "form")
    with st.container(key="phone"):
        if view == "done":
            # ---- 접수 완료 화면: 접수번호와 안내문만 (점수·우선순위·판정은 고객에게 보이지 않는다)
            rid = html.escape(str(st.session_state.get("receipt", "")))
            st.markdown(
                STATUS + '<div class="ph-title">접수 완료</div>'
                '<div class="ph-sub">문의가 정상적으로 접수되었습니다.</div>'
                f'<div class="ph-done"><div class="ph-check">✓</div><div class="ph-done-label">접수번호</div>'
                f'<div class="ph-done-id">{rid}</div>'
                '<div class="ph-done-msg">담당자가 내용을 확인한 뒤 순서대로 안내해 드리겠습니다. 감사합니다.</div></div>',
                unsafe_allow_html=True)
            st.button("새 문의 작성", key="phone_new", use_container_width=True, on_click=new_inquiry)
        else:
            # ---- 입력 화면: 위 제목·설명 / 가운데 입력칸 / 맨 아래 접수하기 버튼
            submitting = bool(st.session_state.get("submitting"))
            msg = html.escape(st.session_state.get("receipt_error") or "")
            st.markdown(
                STATUS + '<div class="ph-title">문의 접수</div>'
                '<div class="ph-sub">무엇을 도와드릴까요?<br>내용을 남겨 주시면 순서대로 안내해 드립니다.</div>',
                unsafe_allow_html=True)
            with st.form("intake_form", clear_on_submit=False):
                kind = st.radio("유형", ui.KINDS, horizontal=True, key="draft_kind", disabled=submitting)
                text = st.text_area("문의 내용", key="draft_ta", height=160, max_chars=ui.MAX_LENGTH,
                                    disabled=submitting,
                                    placeholder="예) 주문번호 ORD-1001 무선 이어폰이 아직 도착하지 않았어요.")
                n_chars = len(st.session_state.get("draft_ta") or "")
                st.markdown(  # 안내문(왼쪽)과 글자 수(오른쪽) 자리 — 높이 고정
                    f'<div class="ph-row"><div class="ph-msg">{msg}</div>'
                    f'<div class="ph-count"><span class="ph-count-n">{n_chars}</span>/{ui.MAX_LENGTH}</div></div>',
                    unsafe_allow_html=True)
                submitted = st.form_submit_button("접수 중…" if submitting else "접수하기", type="primary",
                                                  use_container_width=True, disabled=submitting)

            st.html("""<script>
(function () {
  if (window.__phCount) return; window.__phCount = true;
  document.addEventListener('input', function (e) {
    var t = e.target;
    if (!t || t.tagName !== 'TEXTAREA' || !t.closest('.st-key-phone')) return;
    var n = document.querySelector('.st-key-phone .ph-count-n');
    if (n) n.textContent = t.value.length;
  }, true);
})();
</script>""", unsafe_allow_javascript=True)

            if submitted and not submitting:   # 1단계: 검사 후 '접수 중…' 상태로 다시 그린다 (중복 접수 방지)
                problem = ui.validate_text(text, kind)
                st.session_state["receipt_error"] = problem or None
                if not problem:
                    st.session_state["submitting"] = True
                st.rerun()

            if submitting:                       # 2단계: 버튼이 비활성화된 화면에서 실제 처리
                try:
                    new_id = ui.submit_inquiry(st.session_state.get("draft_ta", ""),
                                               st.session_state.get("draft_kind", "문의"))
                    st.session_state["receipt"] = new_id
                    st.session_state["receipt_error"] = None
                    st.session_state["phone_view"] = "done"
                except ui.SubmitError as e:
                    # 고객에게는 안내문만, 쓴 내용은 그대로 둔다. 원인은 터미널 로그에만 남긴다.
                    print(f"[접수 실패] {e}", flush=True)
                    st.session_state["receipt_error"] = ui.CUSTOMER_RETRY_MESSAGE
                finally:
                    st.session_state["submitting"] = False
                st.rerun()   # 오른쪽 큐를 새 데이터로 다시 그린다

# ------------------------------------------------------------ 오른쪽: CS팀 내부 화면
PRIO_ORDER = {"상": 0, "중": 1, "하": 2}

with right:
    with st.container(key="cs_bar"):
        st.markdown('<div class="cs-bar"><b>CS팀 내부 대시보드</b><span>내부용 · 고객에게 보이지 않음</span></div>',
                    unsafe_allow_html=True)
    store = ui.load_store()
    rows = ui.make_rows(store)
    c = store["counts"]
    ok_rows = [r for r in rows if r["status"] == "ok"]
    n_prio = {p: sum(1 for r in ok_rows if r["priority"] == p) for p in ("상", "중", "하")}

    # ---- 요약 카드: 숫자를 보여 주고, 누르면 그 항목만 걸러 본다 (다시 누르면 해제)
    def pick_card(name):
        st.session_state["card_filter"] = None if st.session_state.get("card_filter") == name else name

    cards = [  # (걸러낼 값, 이름표 키, 라벨, 숫자)
        (None, "kpi_all", "전체", c["total"]),
        ("상", "kpi_hi", ":red[상]", n_prio["상"]),
        ("중", "kpi_mid", ":orange[중]", n_prio["중"]),
        ("하", "kpi_low", ":green[하]", n_prio["하"]),
        ("정보 부족", "kpi_need", "정보 부족", c["insufficient_info"]),
        ("오류", "kpi_err", "오류", c["error"]),
    ]
    card_sel = st.session_state.get("card_filter")
    with st.container(key="kpi_row"):
        for col, (val, key, label, num) in zip(st.columns(6), cards):
            on = val is not None and val == card_sel
            with col.container(key=key + ("-sel" if on else "")):
                st.metric(label, num)
                if val is None:
                    st.button("전체 보기", key="btn_" + key, on_click=pick_card, args=(card_sel,))
                else:
                    st.button(f"{val} 건만 보기", key="btn_" + key, on_click=pick_card, args=(val,))

    cat_count = {}
    for r in rows:
        if r["category"] != "-":
            cat_count[r["category"]] = cat_count.get(r["category"], 0) + 1
    cats = sorted(cat_count)

    # ---- 보기 방식: 정렬 2개 + 카테고리 + 검색
    st.markdown("**보기 방식**")
    sort_mode = st.segmented_control("정렬", ["최신순", "우선순위순"], default="최신순",
                                     label_visibility="collapsed")
    sort_mode = sort_mode or "최신순"
    g1, g2 = st.columns(2)
    cat_pick = g1.selectbox("카테고리", ["전체"] + cats,
                            format_func=lambda x: x if x == "전체" else f"{x} ({cat_count[x]})")
    word = g2.text_input("검색 (접수번호·주문번호·요약)", placeholder="예) ORD-1001, 배터리")

    def keep(r):
        if card_sel in ("상", "중", "하") and not (r["status"] == "ok" and r["priority"] == card_sel):
            return False
        if card_sel == "정보 부족" and r["status"] != "insufficient_info":
            return False
        if card_sel == "오류" and r["status"] != "error":
            return False
        if cat_pick != "전체" and r["category"] != cat_pick:
            return False
        if word and word.lower() not in f"{r['id']} {r['order_id']} {r['summary']} {r['text']}".lower():
            return False
        return True

    shown = [r for r in rows if keep(r)]
    if sort_mode == "우선순위순":
        shown.sort(key=lambda r: (r["status"] != "ok", PRIO_ORDER.get(r["priority"], 9),
                                  -(r["score"] or 0), r["id"]))
    else:
        shown.sort(key=lambda r: -r["seq"])
    st.caption(f"{len(shown)}건 표시 · {sort_mode}" + (f" · 요약 카드 필터: {card_sel} (다시 누르면 해제)" if card_sel else ""))

    PCLS = {"상": "hi", "중": "mid", "하": "low"}
    widths = [1.3, 5, 1]   # 우선순위·상태 | 문의 내용 | 상세 버튼
    with st.container(key="queue_head"):
        head = st.columns(widths)
        for col, name in zip(head, ["우선순위", "문의 내용", ""]):
            col.caption(name)

    with st.container(height=544, key="queue_list"):
        if not shown:
            st.info("조건에 맞는 문의가 없습니다.")
        for r in shown:
            cols = st.columns(widths, vertical_alignment="center")
            with cols[0]:
                if r["status"] == "ok" and r["priority"] in PCLS:
                    st.markdown(f'<span class="pb pb-{PCLS[r["priority"]]}">{r["priority"]}</span>'
                                f'<span class="pscore">{int(r["score"])}점</span>', unsafe_allow_html=True)
                elif r["status"] == "insufficient_info":
                    st.markdown('<span class="pb pb-need">정보 부족</span>', unsafe_allow_html=True)
                else:
                    st.markdown('<span class="pb pb-err">오류</span>', unsafe_allow_html=True)
            with cols[1]:
                chips = []
                if r["safety"]:
                    chips.append(":red-badge[안전 위험]")
                if r["need"]:
                    chips.append(f":violet-badge[필요 정보: {', '.join(r['need'])}]")
                if chips:
                    st.markdown(" ".join(chips))
                st.write(r["summary"])
                meta = [r["id"]]
                if r["category"] != "-":
                    meta.append(r["category"])
                if r["order_id"] != "-":
                    meta.append(r["order_id"])
                if r["status"] == "error" and r["reason"]:
                    meta.append(r["reason"])
                st.caption(" · ".join(meta))
            if cols[2].button("상세", key=f"d_{r['id']}", use_container_width=True):
                st.session_state["selected_id"] = r["id"]
                st.switch_page("pages/상세.py")
