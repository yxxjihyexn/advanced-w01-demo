"""단계별 JSON Schema를 읽어서 (원래 스키마, API용 스키마) 쌍으로 돌려준다.

전역 변수 대신, 이 함수의 결과를 파이프라인이 단계 함수에 인자로 넘긴다.
"""
import json

from src import config
from src.classify import make_api_schema

STAGES = ("classify", "extract", "score")
A_VARIANT = "A_product_date"  # 고도화 A 실험 변수 (src/pipeline.py와 같은 이름)


def load_stage_schemas() -> dict[str, tuple[dict, dict]]:
    """{'classify': (원래 스키마, API용 스키마), ...} 를 돌려준다."""
    result = {}
    for stage in STAGES:
        path = config.SCHEMAS_DIR / f"{stage}.schema.json"
        full = json.loads(path.read_text(encoding="utf-8"))
        if stage == "score" and "exp3_no_cot_score" in {t.strip() for t in config.VARIANT.split(",")}:
            full["properties"].pop("reasoning")  # 실험 ③: 이유(reasoning) 칸을 스키마에서 뺀다
            full["required"] = [k for k in full["required"] if k != "reasoning"]
        if stage == "extract" and A_VARIANT in {t.strip() for t in config.VARIANT.split(",")}:
            # 고도화 A: 구매일 표현 칸 (원문 그대로, 없으면 null). 변수를 켰을 때만 더한다(꺼지면 지금 스키마 그대로)
            full["properties"]["purchase_date_text"] = {"type": ["string", "null"], "minLength": 1}
            full["required"] = [*full["required"], "purchase_date_text"]
        api, _removed = make_api_schema(full)
        result[stage] = (full, api)
    # 실험 ⑦: 분류 스키마와 추출 스키마를 합친 스키마 (새 파일 없이 코드로 만든다)
    c, e = result["classify"][0], result["extract"][0]
    merged = {
        "$schema": c["$schema"], "title": "merged_result", "description": "분류와 추출을 한 번에 담은 결과",
        "type": "object", "properties": {**c["properties"], **e["properties"]},
        "required": [*c["required"], *e["required"]], "additionalProperties": False,
        "if": c["if"], "then": c["then"], "else": c["else"],
    }
    result["merged"] = (merged, make_api_schema(merged)[0])
    return result
