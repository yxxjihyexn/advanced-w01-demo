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
        api, _removed = make_api_schema(full)
        result[stage] = (full, api)
    return result
