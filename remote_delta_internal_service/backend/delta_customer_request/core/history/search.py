"""Historical search stage for Delta statement_1 v2."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import Workbook

from ..config import WorkflowConfig
from ..schemas import ArtifactManifest, RequestPayload
from .similarity import similarity_score


def rank_history_cases(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    history_cases: list[dict[str, Any]],
    config: WorkflowConfig,
    manifest: ArtifactManifest,
) -> list[dict[str, Any]]:
    """Filter and rank historical cases according to `statement_1.md`.

    The search starts at threshold `X`; if no records survive, the threshold is
    lowered until the configured floor.  Ranking then prioritizes same entity,
    same car type, and only then similarity, matching the updated statement.
    """

    threshold = config.similarity_threshold
    scored: list[dict[str, Any]] = []
    while threshold >= config.similarity_floor:
        scored = []
        for item in history_cases:
            similarity = similarity_score(request.description, item.get("description", ""))
            if similarity < threshold:
                continue
            enriched = dict(item)
            enriched["similarity"] = similarity
            enriched["same_entity"] = bool(car_info.get("entity_id")) and item.get("entity_id") == car_info.get("entity_id")
            enriched["same_type"] = item.get("car_type") == car_info.get("car_type")
            enriched["same_service_suspension"] = item.get("service_suspension") == request.service_suspension
            scored.append(enriched)
        if scored:
            manifest.decide(f"History search accepted {len(scored)} rows at threshold {threshold:.2f}.")
            break
        threshold = round(threshold - config.similarity_step, 4)
        manifest.decide(f"History threshold lowered to {threshold:.2f}.")

    if not scored:
        # Keep the agent boundary alive with the best available rows, but make
        # the degraded threshold decision explicit in the run manifest.
        for item in history_cases:
            enriched = dict(item)
            enriched["similarity"] = similarity_score(request.description, item.get("description", ""))
            enriched["same_entity"] = bool(car_info.get("entity_id")) and item.get("entity_id") == car_info.get("entity_id")
            enriched["same_type"] = item.get("car_type") == car_info.get("car_type")
            enriched["same_service_suspension"] = item.get("service_suspension") == request.service_suspension
            scored.append(enriched)
        manifest.warn("History search fell below the configured threshold floor; best available rows were passed to the agent stub.")

    scored.sort(
        key=lambda item: (
            1 if item.get("same_entity") else 0,
            1 if item.get("same_type") else 0,
            float(item.get("similarity") or 0.0),
            1 if item.get("same_service_suspension") else 0,
            item.get("request_date") or "",
        ),
        reverse=True,
    )
    return scored[: config.max_similar_records]


def write_similar_records_workbook(path: Path, ranked_cases: list[dict[str, Any]]) -> None:
    """Write the statement-required temporary `相似记录.xlsx` workbook."""

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "相似记录"
    columns = [
        "售后申请单号",
        "车牌号",
        "车架号",
        "车型",
        "故障描述",
        "相似度",
        "车架号一致",
        "车型一致",
        "车辆是否停运一致",
        "重要程度",
        "品质问题分类",
        "维修方案",
        "是否派遣大工",
        "是否需要研发出方案",
    ]
    sheet.append(columns)
    for item in ranked_cases:
        sheet.append(
            [
                item.get("request_id"),
                item.get("car_id"),
                item.get("entity_id"),
                item.get("car_type"),
                item.get("description"),
                item.get("similarity"),
                bool(item.get("same_entity")),
                bool(item.get("same_type")),
                bool(item.get("same_service_suspension")),
                item.get("importance_label"),
                item.get("issue_type"),
                item.get("repair_plan"),
                bool(item.get("senior_required")),
                bool(item.get("research_required")),
            ]
        )
    workbook.save(path)

