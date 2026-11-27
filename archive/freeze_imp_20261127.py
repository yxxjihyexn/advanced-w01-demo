"""판정용 23건 동결 + 새 주문 11건을 orders.csv 끝에 바이트 그대로 붙이기 (사용자 승인 2026-11-27). 모델 호출 없음."""
import csv
import hashlib
import io
import pathlib
import shutil
import sys

sys.path.insert(0, r"C:\YXXJIHYEXN\project")
from src.build_cards_v4 import append_draft_bytes  # noqa: E402

P = pathlib.Path(r"C:\YXXJIHYEXN\project")
ORDERS = P / "data" / "orders.csv"
DRAFT = P / "eval" / "orders_imp_draft.csv"
CARD_DRAFT = P / "eval" / "cards_imp_draft.xlsx"
CARD_FINAL = P / "eval" / "cards_imp.xlsx"
BACKUP = P / "archive" / "orders_before_imp.csv"
OLD_HASH_NOTE = P / "archive" / "orders_hash_before_imp.txt"
HASH = P / "eval" / "cards_imp.sha256.txt"


def h(p):
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


EXPECT = {"orders": "64d3fcc1de3bdcb0b4a3f8ab7f96f0f7aa85e707527f47ef2de10ff187f3712b",
          "v3": "50aa73aee3e4ff137243c0185091a0107410dc04540d4eda351ad46b92a3a33d",
          "v4": "ce2d85747037768be36699298a0fcb519a0407498bc7734242d36b3dff12bc4e",
          "add11": "a701af8e15245342dd95a4be6329c0dd454147e09d5efc58deedfe8807e111a2",
          "add10": "d6bdf719c993435be20c1839fec659e3a7d09fc4f14407ab3596a87258398fc1",
          "guide": "1b152509dad9ef0758c3913445672b69404e9b829b5d2fbb838738c2a31b5988"}
now = {"orders": h(ORDERS), "v3": h(P / "eval" / "cards_v3.xlsx"), "v4": h(P / "eval" / "cards_v4.xlsx"),
       "add11": h(P / "data" / "LABELING_GUIDE_ADDENDUM_AB_v1.1.md"), "add10": h(P / "data" / "LABELING_GUIDE_ADDENDUM_AB.md"),
       "guide": h(P / "data" / "LABELING_GUIDE.md")}
print("[1] 동결 전 해시 확인")
for k in EXPECT:
    print(f"  {k}: {'일치' if now[k] == EXPECT[k] else '불일치!'} {now[k]}")
if now != EXPECT:
    sys.exit("해시가 기록과 달라 멈춥니다.")
for p in (CARD_FINAL, BACKUP, OLD_HASH_NOTE, HASH):
    if p.exists():
        sys.exit(f"이미 있어요(덮어쓰지 않음): {p}")

base = ORDERS.read_bytes()
draft = DRAFT.read_bytes()
merged = append_draft_bytes(base, draft)
if merged is None:
    sys.exit("초안 열이 달라 멈춥니다.")
# 합치기 전 검사 (쓰기 전에 모두 확인)
assert merged[:len(base)] == base, "앞부분 바이트 불일치"
assert b"\r\r\n" not in merged, "\\r\\r\\n 있음"
tail = merged[len(base):]
tail_lines = tail.split(b"\r\n")
assert tail_lines[-1] == b"" and all(b"\r" not in ln and b"\n" not in ln for ln in tail_lines[:-1]), "붙인 줄의 줄바꿈 이상"
new_rows = list(csv.DictReader(io.StringIO(merged.decode("utf-8-sig"))))
old_rows = list(csv.DictReader(io.StringIO(base.decode("utf-8-sig"))))
assert new_rows[:len(old_rows)] == old_rows and len(old_rows) == 183
added = [r["order_id"] for r in new_rows[183:]]
assert added == [f"ORD-{n}" for n in range(1184, 1195)], added

# 백업과 이전 해시 보관 → 쓰기
shutil.copy2(ORDERS, BACKUP)
assert h(BACKUP) == EXPECT["orders"]
OLD_HASH_NOTE.write_text(
    "# 판정용 카드(cards_imp) 동결 직전 data/orders.csv 해시 (2026-11-27). 이 해시의 파일은 archive/orders_before_imp.csv\n"
    f"{EXPECT['orders']}  data/orders.csv (v4 주문 합친 뒤 183행)\n", encoding="utf-8")
ORDERS.write_bytes(merged)
shutil.copy2(CARD_DRAFT, CARD_FINAL)

after = ORDERS.read_bytes()
print("[2] 합친 뒤 확인")
print(f"  앞부분 {len(base)}바이트가 이전 파일과 같음: {after[:len(base)] == base}")
print(f"  \\r\\r\\n 개수: {after.count(bytes([13, 13, 10]))}")
print(f"  행 수: 이전 {len(old_rows)} → 지금 {len(new_rows)} (붙인 행 {len(added)}: {added[0]}~{added[-1]})")
print(f"  붙인 부분 줄바꿈: 모두 CRLF {len(tail_lines) - 1}줄")
lines = {
    "cards_imp.xlsx": h(CARD_FINAL),
    "data/orders.csv (판정용 새 주문 11건 ORD-1184~1194를 합친 뒤)": h(ORDERS),
    "archive/orders_before_imp.csv (합치기 전 백업 = 이전 orders.csv)": h(BACKUP),
    "eval/orders_imp_draft.csv (새 주문 초안)": h(DRAFT),
    "eval/cards_imp_draft.xlsx (동결 원본 초안, cards_imp.xlsx와 같은 내용)": h(CARD_DRAFT),
    "cards_v3.xlsx (기존 270건, 기록과 같음 확인)": now["v3"],
    "cards_v4.xlsx (v4 40건, 기록과 같음 확인)": now["v4"],
    "data/LABELING_GUIDE_ADDENDUM_AB_v1.1.md (정답 기준 부록 1.1)": now["add11"],
    "data/LABELING_GUIDE.md (가이드 v2)": now["guide"],
}
HASH.write_text("# 판정용 카드 23건(cards_imp) 동결 기록 2026-11-27 (사용자 승인). 이후 카드·정답 수정 금지\n"
                + "".join(f"{v}  {k}\n" for k, v in lines.items()), encoding="utf-8")
print("[3] 해시 기록:", HASH)
print(HASH.read_text(encoding="utf-8"))
