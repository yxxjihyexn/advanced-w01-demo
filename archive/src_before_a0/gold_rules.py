"""정답 우선순위 규칙 코드 (LABELING_GUIDE.md v2의 우선순위 기준을 코드로 옮긴 것).

평가셋 정답 카드의 우선순위가 가이드와 맞는지 '따로 계산해서' 확인하는 데에만 쓴다.
파이프라인(모델 호출)은 이 코드를 쓰지 않는다. (쓰면 정답과 같은 규칙이라 점수가 구조상 높게 나온다)

카드에는 글의 사실 태그(Facts)를 적고, 주문 정보(결제금액, 지연 일수)는 주문 DB에서 가져와 합친다.

사실 태그 코드 (카드의 flags 칸):
  S 안전 위험 / T 외부 신고·분쟁 예고 / R 반복 문의 / D 하자·성능 문제 / L 분실 의심(DB는 배송완료인데 못 받았다)
  M 누락 / W 오배송 / X 표기와 실제가 크게 다른 과장·허위 의심 / Y 배송 지연·미도착이 문제(아직 못 받은 주문)
  I 주문 확인이 필요 없는 정보·절차 문의 / req:환불, req:교환, req:취소, req:변경, req:처리확인
"""
from dataclasses import dataclass

HIGH_VALUE_WON = 50000  # 고액 기준: 결제금액 5만원 이상
REQUEST_KINDS = ("환불", "교환", "취소", "변경", "처리확인")

FLAG_CODES = {
    "S": "safety",
    "T": "threat",
    "R": "repeat",
    "D": "defect",
    "L": "lost",
    "M": "missing_item",
    "W": "wrong_item",
    "X": "misdescribe",
    "Y": "delay_issue",
    "I": "info_only",
}


@dataclass(frozen=True)
class Facts:
    safety: bool = False
    threat: bool = False
    repeat: bool = False
    defect: bool = False
    lost: bool = False
    missing_item: bool = False
    wrong_item: bool = False
    misdescribe: bool = False
    delay_issue: bool = False
    info_only: bool = False
    request: str = ""


def parse_flags(text: str) -> Facts:
    """'D T req:환불' 같은 글자를 Facts로 바꾼다. 모르는 코드는 오류."""
    values: dict = {}
    for token in text.split():
        if token.startswith("req:"):
            kind = token[4:]
            if kind not in REQUEST_KINDS:
                raise ValueError(f"알 수 없는 요청 종류: {kind}")
            values["request"] = kind
        elif token in FLAG_CODES:
            values[FLAG_CODES[token]] = True
        else:
            raise ValueError(f"알 수 없는 사실 태그: {token}")
    return Facts(**values)


def priority_for(facts: Facts, amount: int | None, delay_days: int | None) -> tuple[str, str]:
    """(우선순위, 적용한 규칙 설명)을 돌려준다. amount·delay_days는 주문이 없으면 None."""
    high = amount is not None and amount >= HIGH_VALUE_WON
    delay = delay_days if facts.delay_issue and delay_days is not None else None

    # --- 상 ---
    if facts.safety:
        return "상", "안전 위험"
    if facts.threat:
        return "상", "외부 신고·분쟁 예고"
    if facts.repeat:
        return "상", "반복 문의"
    if delay is not None and delay >= 5:
        return "상", "예정일 5일 이상 지연"
    if high and facts.defect:
        return "상", "5만원 이상 주문의 하자"
    if high and facts.lost:
        return "상", "5만원 이상 주문의 분실 의심"
    if high and facts.missing_item:
        return "상", "5만원 이상 주문의 누락"
    if high and delay is not None and delay >= 3:
        return "상", "5만원 이상 주문의 3일 이상 지연"

    # --- 중 ---
    if facts.request:
        return "중", f"환불·교환·취소·변경 요청/처리 ({facts.request})"
    if facts.defect:
        return "중", "5만원 미만(또는 금액 미상) 하자·성능 문제"
    if facts.lost:
        return "중", "5만원 미만 주문의 분실 의심"
    if facts.missing_item or facts.wrong_item:
        return "중", "누락·오배송"
    if delay is not None and 1 <= delay <= 4:
        return "중", "1~4일 배송 지연"
    if facts.misdescribe:
        return "중", "과장·허위 표기 의심"

    # --- 하 ---
    return "하", "단순 문의·칭찬·지연 없는 정상 건"
