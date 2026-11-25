"""단계별 JSON Schema를 읽어서 (원래 스키마, API용 스키마) 쌍으로 돌려준다.

전역 변수 대신, 이 함수의 결과를 파이프라인이 단계 함수에 인자로 넘긴다.
"""
import json

from src import config
from src.classify import make_api_schema

STAGES = ("classify", "extract", "score")


def load_stage_schemas() -> dict[str, tuple[dict, dict]]:
    """{'classify': (원래 스키마, API용 스키마), ...} 를 돌려준다."""
    result = {}
    for stage in STAGES:
        path = config.SCHEMAS_DIR / f"{stage}.schema.json"
        full = json.loads(path.read_text(encoding="utf-8"))
        if stage == "score" and "exp3_no_cot_score" in {t.strip() for t in config.VARIANT.split(",")}:
            full["properties"].pop("reasoning")  # 실험 ③: 이유(reasoning) 칸을 스키마에서 뺀다
            full["required"] = [k for k in full["required"] if k != "reasoning"]
        api, _removed = make_api_schema(full)
        result[stage] = (full, api)
    return result
