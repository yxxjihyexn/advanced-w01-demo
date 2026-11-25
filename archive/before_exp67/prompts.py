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


def variant_on(token: str) -> bool:
    return token in {t.strip() for t in config.VARIANT.split(",") if t.strip()}


def _cut(text: str, start: str, end: str | None) -> str:
    """text에서 start 줄부터 end 줄 앞까지(end가 None이면 끝까지)를 뺀다. 못 찾으면 ValueError로 멈춘다(실험이 조용히 무효가 되지 않게)."""
    i = text.index(start)
    j = text.index(end, i) if end else len(text)
    return text[:i] + text[j:]


def _replace_must(text: str, old: str, new: str) -> str:
    if old not in text:
        raise ValueError(f"실험 변수를 적용할 문장을 지시문에서 찾지 못했어요: {old[:30]}")
    return text.replace(old, new, 1)


def _apply_variants(stage: str, text: str) -> str:
    if stage == "classify" and variant_on("exp2_no_fewshot_classify"):
        text = _cut(text, "# 예시 (few-shot)", None).rstrip() + "\n"
    if stage == "classify" and variant_on("exp5_no_insufficient_rule_classify"):
        text = _cut(text, "# 답변 불가 규칙 (가장 중요)", "# 안전 위험 규칙")
    if stage == "score" and variant_on("exp4_no_rubric_score"):
        text = _cut(text, "# 등급 기준 (Rubric)", "# 점수 정하는 순서")
    if stage == "score" and variant_on("exp3_no_cot_score"):
        text = _replace_must(text, "고객 주장은 근거에 적되 판단은 주문 정보를 따른다.", "판단은 주문 정보를 따른다.")
        i = text.index("# 점수 정하는 순서 (근거를 먼저 쓴다)")
        j = text.index("# 출력 형식")
        text = text[:i] + ("# 점수 정하는 순서\n1. 위 기준에 맞는 등급을 고른다.\n"
                           "2. 같은 등급 안에서 더 급하면 높은 점수, 덜 급하면 낮은 점수를 준다.\n"
                           "3. 등급별 점수 범위에서 score를 정한다.\n"
                           "4. 예시 점수는 상 5, 중 3, 하 1을 대표값으로 쓴다.\n\n") + text[j:]
        i = text.index("# 출력 형식")
        j = text.index("# 예시 (few-shot)")
        text = text[:i] + ("# 출력 형식\n반드시 아래 JSON 하나만 출력한다. 근거 문장은 쓰지 않는다.\n"
                           '{"score": 4, "priority_label": "상"}\n'
                           "priority_label은 상, 중, 하 중 하나다. score는 1~5 정수다.\n\n") + text[j:]
    return text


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
        if variant_on("exp3_no_cot_score"):
            return {"score": SCORE_OF_LABEL[row["priority_label"]], "priority_label": row["priority_label"]}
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
    text = _read_template(f"{stage}_system.md").replace("{{FEWSHOT}}", "\n\n".join(examples))
    return _apply_variants(stage, text)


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
    if stage == "score" and variant_on("exp3_no_cot_score"):
        text = _replace_must(text, "근거(reasoning)를 먼저 쓰고, 그다음 점수와 등급을 정해라.", "점수와 등급을 정해라.")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text
