"""3단계: 프롬프트 조립. prompts/ 안의 틀(.md)에 fewshot.csv 예시와 문의 내용을 채워 넣는다.

- System(고정부): 역할 + 규칙 + Rubric + Few-shot. 문의가 바뀌어도 글자가 똑같다 → 프롬프트 캐시에 유리
- User(가변부): 문의 번호와 원문 등 매번 바뀌는 내용만
"""
import json

from src import config
from src.data_io import read_csv

STAGES = ("classify", "extract", "score")
SCORE_OF_LABEL = {"상": 5, "중": 3, "하": 1}  # 예시의 점수 대표값 (score_system.md 참고)
NOT_YET = "(앞 단계 결과가 들어갈 자리)"


def _read_template(name: str) -> str:
    return (config.PROMPTS_DIR / name).read_text(encoding="utf-8")


def _expected_output(stage: str, row: dict) -> dict | None:
    """few-shot 한 줄을 이 단계가 내야 할 정답 JSON으로 바꾼다. 해당 없으면 None."""
    if stage == "classify":
        return {
            "category": row["category"],
            "answerable": row["answerable"] == "Y",
            "missing_info": [x for x in row["missing_info"].split(";") if x],
            "safety_risk": row.get("safety_risk", "N") == "Y",
        }
    if stage == "extract":
        return {
            "order_id": row["order_id"] or None,
            "product": row["product"] or None,
            "issue_summary": row["issue_summary"] or None,
        }
    if stage == "score":
        if row["answerable"] != "Y":
            return None  # 답변 불가 건은 스코어링 단계로 오지 않는다
        return {
            "reasoning": row["priority_reason"],
            "score": SCORE_OF_LABEL[row["priority_label"]],
            "priority_label": row["priority_label"],
        }
    raise ValueError(f"알 수 없는 단계: {stage}")


def build_system(stage: str) -> str:
    """고정부(System)를 만든다. few-shot은 fewshot.csv에서만 가져온다."""
    examples = []
    for row in read_csv(config.FEWSHOT_CSV):
        expected = _expected_output(stage, row)
        if expected is None:
            continue
        n = len(examples) + 1
        examples.append(
            f'### 예시 {n} ({row["fs_id"]})\n'
            f'문의: """{row["text"]}"""\n'
            f"정답: {json.dumps(expected, ensure_ascii=False)}"
        )
    return _read_template(f"{stage}_system.md").replace("{{FEWSHOT}}", "\n\n".join(examples))


def build_user(stage: str, inquiry: dict, chain: dict | None = None) -> str:
    """가변부(User)를 만든다. chain은 앞 단계 결과(분류, 추출, 주문 정보)로, 스코어링 때만 채운다."""
    chain = chain or {}
    values = {
        "INQUIRY_ID": inquiry["inquiry_id"],
        "INQUIRY_TEXT": inquiry["text"],
        "CATEGORY": chain.get("category", NOT_YET),
        "ORDER_ID": chain.get("order_id", NOT_YET),
        "PRODUCT": chain.get("product", NOT_YET),
        "ISSUE": chain.get("issue", NOT_YET),
        "ORDER_INFO": chain.get("order_info", NOT_YET),
    }
    text = _read_template(f"{stage}_user.md")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text
