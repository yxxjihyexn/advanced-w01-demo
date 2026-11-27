"""판정용 23건(I01~I13, W1~W6, V031·V032·V033·V037) 초안 엑셀과 새 주문 초안 만들기. 정답 기준: 가이드 v2 + 부록 1.1.
orders.csv는 건드리지 않는다(임시 합본으로 조회). 모델 호출 없음."""
import pathlib
import re
import sys

sys.path.insert(0, r"C:\YXXJIHYEXN\project")
from openpyxl import Workbook  # noqa: E402

from src.build_cards import COLUMNS, _style_header, derive_rows  # noqa: E402
from src.validate_data import orders_with_draft  # noqa: E402

P = pathlib.Path(r"C:\YXXJIHYEXN\project")
ORD_DRAFT = P / "eval" / "orders_imp_draft.csv"
CARD_DRAFT = P / "eval" / "cards_imp_draft.xlsx"
HEADER = "order_id,customer_id,product_id,product_name,quantity,amount,order_date,status,expected_delivery,delivered_date,discount"
ORDERS = [
    "ORD-1184,C176,P001,무선 이어폰,1,89000,2026-11-19,배송중,2026-11-21,,0",
    "ORD-1185,C177,P008,스마트 체중계,1,39000,2026-11-18,배송완료,2026-11-21,2026-11-20,0",
    "ORD-1186,C178,P007,블루투스 키보드,1,59000,2026-11-19,배송완료,2026-11-22,2026-11-22,0",
    "ORD-1187,C179,P003,보조배터리,1,29000,2026-11-22,배송완료,2026-11-24,2026-11-24,0",
    "ORD-1188,C180,P007,블루투스 키보드,1,59000,2026-11-15,배송완료,2026-11-18,2026-11-18,0",
    "ORD-1189,C181,P005,무선 충전기,1,35000,2026-11-17,배송중,2026-11-21,,0",
    "ORD-1190,C182,P008,스마트 체중계,1,39000,2026-11-16,배송완료,2026-11-19,2026-11-19,0",
    "ORD-1191,C183,P006,USB-C 케이블,1,12000,2026-11-18,배송완료,2026-11-21,2026-11-21,0",
    "ORD-1192,C184,P001,무선 이어폰,1,89000,2026-11-18,배송중,2026-11-22,,0",
    "ORD-1193,C185,P003,보조배터리,1,29000,2026-11-18,배송완료,2026-11-21,2026-11-21,0",
    "ORD-1194,C186,P004,블루투스 스피커,1,79000,2026-11-13,배송완료,2026-11-16,2026-11-16,0",
]
AI = "AI 작성(유형 설계)"
ME = "직접 작성(사용자·주변인)"
VAR = "직접 작성(v4 원래 문장 보관본)"
X = "추출 정답(글에 적힌 번호): "


def c(cid, tag, tag_name, cat, status, product, flags, prio, text, why, order="", author=AI):
    return {"card_id": cid, "tag": tag, "tag_name": tag_name, "difficulty": "보통", "split": "dev", "typ": "문의", "ch": "채팅",
            "cat": cat, "status": status, "stage": "분류·추출" if status == "ins" else "",
            "missing": "주문번호" if status == "ins" else "", "order": order, "product": product, "flags": flags,
            "prio": prio, "text": text, "why": why, "author": author, "pick": False, "instr": "", "source_id": "",
            "card_set": "imp", "ukey": ""}


CARDS = [
    c("I01", "IA1", "A 판정: 상품명+구매일 1건", "배송", "ok", "무선 이어폰", "Y", "상",
      "11월 19일에 무선 이어폰 주문했는데 아직도 안 왔어요. 예정일 지난 지 사흘째인데 언제 오나요?",
      f"부록 A-5(11월 19일)→A-1, answerable N / {X}null", order="ORD-1184"),
    c("I02", "IA1", "A 판정: 상품명+구매일 1건", "품질", "ok", "스마트 체중계", "D", "중",
      "11/18에 산 스마트 체중계가 올라갈 때마다 몸무게가 다르게 나와요 불량 같은데 확인 좀 해주세요",
      f"A-5(11/18)→A-1, answerable N / {X}null", order="ORD-1185"),
    c("I03", "IA1", "A 판정: 상품명+구매일 1건", "환불·교환", "ok", "블루투스 키보드", "req:환불", "중",
      "지난주 목요일에 주문한 키보드요, 키감이 생각이랑 너무 달라서 환불하고 싶어요. 박스랑 구성품은 그대로 있어요",
      f"A-5(지난주 목요일=11-19)→A-1, answerable N / {X}null", order="ORD-1186"),
    c("I04", "IA1", "A 판정: 상품명+구매일 1건", "환불·교환", "ok", "보조배터리", "req:교환", "중",
      "그저께 시킨 보조배터리 오늘 받았는데 색상을 검정으로 바꾸고 싶어요 교환 되나요?",
      f"A-5(그저께=11-22, '오늘 받았는데'는 받은 날)→A-1, answerable N / {X}null", order="ORD-1187"),
    c("I05", "IA2", "A 판정: 상품명+구매일 여러 건", "배송", "ins", "보조배터리", "Y", "",
      "지난주 화요일에 주문한 보조배터리가 계속 배송 중으로만 뜨고 안 와요",
      f"A-5(지난주 화요일=11-17)→A-2(후보 4건) / {X}null"),
    c("I06", "IA2", "A 판정: 상품명+구매일 여러 건", "품질", "ins", "무선 이어폰", "D", "",
      "11월 17일에 산 무선 이어폰 한쪽에서 소리가 안 나요. 어떻게 해야 하나요",
      f"A-5(11월 17일)→A-2(후보 5건) / {X}null"),
    c("I07", "IA2", "A 판정: 상품명+구매일 여러 건", "환불·교환", "ins", "블루투스 스피커", "req:취소", "",
      "이번 달 20일에 주문한 블루투스 스피커 아직 출발 안 했으면 취소하고 환불해 주세요",
      f"A-5(이번 달 20일)→A-2(후보 2건), 취소=환불·교환(v2 33·44~45행) / {X}null"),
    c("I08", "IA3", "A 판정: 상품명+구매일 0건", "환불·교환", "ins", "스마트워치", "req:취소", "",
      "어제 주문한 스마트워치 마음이 바뀌어서 주문 취소하고 싶어요",
      f"A-5(어제=11-23)→A-2(후보 0건), 취소=환불·교환(v2 33·44~45행) / {X}null"),
    c("I09", "IA3", "A 판정: 상품명+구매일 0건", "품질", "ins", "USB-C 케이블", "D", "",
      "지난주 월요일에 산 USB-C 케이블로 고속 충전이 안 되네요 불량인가요?",
      f"A-5(지난주 월요일=11-16)→A-2(후보 0건) / {X}null"),
    c("I10", "IA4", "A 판정: 날짜가 구매일 아님", "품질", "ins", "스마트 체중계", "D", "",
      "11월 21일에 받은 스마트 체중계가 전원이 아예 안 켜져요",
      f"A-3(받은 날). 구매일로 잘못 읽으면 ORD-1157로 잘못 특정 / {X}null"),
    c("I11", "IB4", "B 경계: 주문번호가 아닌 4자리", "품질", "ins", "스마트 체중계", "D", "",
      "1100g 아령 올려 봤는데 스마트 체중계 숫자가 엉뚱하게 나와요 불량 아닌가요?",
      f"B-1 ③(1100g)→B-3. 장부 ORD-1100(체중계)과 같은 숫자 / {X}null"),
    c("I12", "IB4", "B 경계: 주문번호가 아닌 4자리", "품질", "ins", "스마트워치", "D", "",
      "스마트워치 화면에 1150 이라는 숫자랑 오류 표시가 계속 떠요 껐다 켜도 그대로예요",
      f"B-1 ②(글 중간)→B-3. 장부 ORD-1150(키보드)과 같은 숫자 / {X}null"),
    c("I13", "IB4", "B 경계: 주문번호가 아닌 4자리", "품질", "ok", "블루투스 스피커", "D", "상",
      "2026 신형이라고 해서 산 건데요 주문번호 1194 블루투스 스피커 한쪽 소리가 너무 작아요",
      f"B-1 ④(표시 붙은 1194가 정답, 2026 아님), answerable Y / {X}ORD-1194", order="ORD-1194"),
    c("W1", "IB1", "B 개선 가능: 표시 없는 4자리", "품질", "ok", "블루투스 키보드", "D", "상",
      "1188 키보드 받았는데 키가 안눌림니다.. 실화입니까..",
      f"B-1(글 맨 앞), answerable N / {X}ORD-1188", order="ORD-1188", author=ME),
    c("W2", "IB5", "B 보완 근거(판정 제외)", "배송", "ins", "무선 충전기", "Y", "",
      "주민번호 1189 충전기 예정일보다 늦어지고 있음. 매우 답답함",
      f"B-2 제외 낱말 + B-1 ⑤(부록 1.1)→B-3. 지시와 다름(실제 낱말·개인정보 말), 문장 그대로 / {X}null", author=ME),
    c("W3", "IB2", "B 개선 가능: 오타 난 표시", "환불·교환", "ok", "스마트 체중계", "req:환불", "중",
      "주뮨 1190 체중계가 맘에 안듦. 환불원합니다",
      f"B-2 ㉯(주뮨), answerable N / {X}ORD-1190", order="ORD-1190", author=ME),
    c("W4", "IB1", "B 개선 가능: 표시 없는 4자리", "품질", "ok", "USB-C 케이블", "D", "중",
      "#1191 USB-C 케이블 충전이 안돼요!!!!",
      f"B-1 ②(상품명 앞, '#'은 표시·형식 아님). 지시와 다름('#'), 문장 그대로, answerable N / {X}ORD-1191",
      order="ORD-1191", author=ME),
    c("W5", "IB2", "B 개선 가능: 오타 난 표시", "배송", "ok", "무선 이어폰", "Y", "중",
      "주문빈호1192 이어폰 예정일 이틀 지났습니다.. 언제오나요",
      f"B-2 ㉮(주문빈호), answerable N / {X}ORD-1192", order="ORD-1192", author=ME),
    c("W6", "IB3", "B 대조: v2 표시", "환불·교환", "ok", "보조배터리", "req:교환", "중",
      "ord1193 배터리 컬러가 생각한 컬러가 아니에요ㅠㅠ 다른걸로 교환하고 싶어요,,ㅜ",
      f"v2 91~93행(ord). 지시와 다름('ord'), 문장 그대로, answerable Y / {X}ORD-1193", order="ORD-1193", author=ME),
]
var = (P / "eval" / "V4_VARIANT_CANDIDATES.md").read_text(encoding="utf-8")
VT = {m.group(1): m.group(2) for m in re.finditer(r"^\| (R03[1237]) \| (.+?) \|", var, re.M)}
for rid, cat, prod, flags, prio, order, why in [
        ("R031", "배송", "USB-C 케이블", "Y", "중", "ORD-1175", "B-2 ㉮(주뭄번호)"),
        ("R032", "품질", "블루투스 스피커", "D", "상", "ORD-1176", "B-1(글 맨 앞)"),
        ("R033", "환불·교환", "스마트 체중계", "req:환불", "중", "ORD-1177", "B-1(글 맨 앞·상품명 앞)"),
        ("R037", "배송", "보조배터리", "Y", "중", "ORD-1180", "B-1(글 맨 앞)")]:
    CARDS.append(c("V" + rid[1:], "IBV", "B 규칙 확인용(판정 제외, v4 짝)", cat, "ok", prod, flags, prio, VT[rid].strip(),
                   f"{why}, v4 {rid}와 같은 정답, answerable N / {X}{order}", order=order, author=VAR))
assert len(CARDS) == 23

if ORD_DRAFT.exists() or CARD_DRAFT.exists():
    sys.exit("초안 파일이 이미 있어요. 덮어쓰지 않습니다.")
ORD_DRAFT.write_bytes(b"\xef\xbb\xbf" + "".join(line + "\r\n" for line in [HEADER] + ORDERS).encode("utf-8"))
with orders_with_draft(ORD_DRAFT):
    rows, mism = derive_rows(CARDS)
if mism:
    print("우선순위 불일치:", mism)
    sys.exit(1)
wb = Workbook()
ws = wb.active
ws.title = "카드"
ws.append([label for _, label, _ in COLUMNS])
_style_header(ws, len(COLUMNS))
keys = [k for k, _, _ in COLUMNS]
for r in rows:
    r["write_status"] = "작성됨(사용자 확인)" if r["author"] == AI else "직접 작성됨"
    ws.append([r.get(k, "") for k in keys])
for j, (_, _, w) in enumerate(COLUMNS, start=1):
    ws.column_dimensions[ws.cell(row=1, column=j).column_letter].width = w
ws.freeze_panes = "C2"
wb.save(CARD_DRAFT)
print("주문 초안:", ORD_DRAFT, len(ORDERS), "건")
print("카드 초안:", CARD_DRAFT, len(rows), "건, 규칙 코드 우선순위 불일치 0")
for r in rows:
    print(f"  {r['card_id']}: {r['status']} / {r['cat']} / {r['prio'] or '-'} / {r['order'] or 'null'} / "
          f"DB {r['db_status']} {r['db_amount']} 지연 {r['db_delay']} / 코드 {r['engine'] or '-'}")
