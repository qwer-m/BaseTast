"""独立人工基准的版本、逐场景证据及覆盖统计。"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter
from typing import Any

from jsonschema import Draft7Validator


def _object(fields: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": fields, "additionalProperties": False,
            "required": list(fields) if required is None else required}


_TEXT = {"type": "string", "minLength": 1, "pattern": r"\S"}
_SCENARIO = _object({
    "id": _TEXT, "title": _TEXT, "context": {"type": "string"},
    "objectives": {"type": "array", "items": _TEXT, "minItems": 1, "uniqueItems": True},
    "applicable": {"type": "boolean"}, "exclusion_reason": {"type": "string"},
}, ["id", "title", "objectives"])
_POINT = _object({"id": _TEXT, "title": _TEXT, "scenarios": {"type": "array", "minItems": 1, "items": _SCENARIO}})
GOLD_INPUT_SCHEMA = {"anyOf": [{"type": "null"}, _object({
    "version": _TEXT, "points": {"type": "array", "minItems": 1, "items": _POINT},
})]}

_STATUSES = ("FULLY_COVERED", "PARTIALLY_COVERED", "NOT_COVERED", "UNDETERMINED")
_WITNESS = _object({"objective": {"type": "integer", "minimum": 1}, "case_id": _TEXT,
                    "step": {"type": "integer", "minimum": 1}, "source_excerpt": _TEXT})
GOLD_JUDGE_SCHEMA = {"type": "array", "items": _object({
    "scenario_id": _TEXT, "status": {"type": "string", "enum": list(_STATUSES)},
    "evidence": {"type": "array", "items": _WITNESS},
    "gaps": {"type": "array", "items": _TEXT}, "reason": _TEXT,
})}
GOLD_INSTRUCTIONS = (
    "gold_receipts仅评independent_gold明确提供的独立人工基准；没有基准时填空数组。"
    "每个适用场景提交一条scenario_id回执，跳过applicable=false的场景。只用原始生成用例验证。"
    "按场景角色、业务状态、触发条件、边界、操作与结果逐项目标核对。多个用例共同验证时应有兼容上下文，"
    "在reason中明确说明为何能共同验证。只有提及术语、复用准备步骤、引用人工修订用例不能作为覆盖。"
    "evidence中的objective是该场景objectives从1开始的编号，step是生成用例中从1开始的步骤序号。"
    "source_excerpt逐字复制该步expected中的可观察预期，勿改写。所有目标皆有真实见证且兼容为FULLY_COVERED。"
    "部分满足为PARTIALLY_COVERED，无见证为NOT_COVERED，业务事实不足以判断为UNDETERMINED。"
    "gaps写出缺少的具体状态、角色、边界、操作或断言；完整覆盖填空数组。"
)


def _canonical(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _validate(value: Any, schema: dict, label: str) -> None:
    error = next(Draft7Validator(schema).iter_errors(value), None)
    if error:
        location = ".".join(map(str, error.absolute_path))
        raise ValueError(f"{label}格式无效（{location or '整体'}，{error.validator}）")


def normalize_gold(value: Any) -> dict | None:
    """冻结人工录入内容，拦截重复编号、相同验证目标和缺少依据的排除项。"""
    if value is None:
        return None
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else None
    if value is None:
        return None
    _validate(value, GOLD_INPUT_SCHEMA, "独立基准")
    identifiers: set[str] = set()
    signatures: dict[tuple, str] = {}

    def identity(raw: str) -> str:
        key = raw.strip()
        if key in identifiers:
            raise ValueError(f"独立基准编号重复：{key}")
        identifiers.add(key)
        return key

    points = []
    for item in value["points"]:
        point = {"id": identity(item["id"]), "title": item["title"].strip(), "scenarios": []}
        for raw in item["scenarios"]:
            scenario_id = identity(raw["id"])
            context = raw.get("context", "").strip()
            objectives = [v.strip() for v in raw["objectives"]]
            canonical = tuple(sorted(_canonical(v) for v in objectives))
            if len(set(canonical)) != len(canonical):
                raise ValueError(f"场景 {scenario_id} 包含重复的验证目标")
            applicable = raw.get("applicable", True)
            exclusion = raw.get("exclusion_reason", "").strip()
            if not applicable and not exclusion:
                raise ValueError(f"场景 {scenario_id} 被排除时须说明业务依据")
            if applicable:
                signature = (_canonical(context), canonical)
                if signature in signatures:
                    raise ValueError(f"场景 {scenario_id} 与 {signatures[signature]} 的上下文与目标相同，请合并或说明业务区别")
                signatures[signature] = scenario_id
            point["scenarios"].append({"id": scenario_id, "title": raw["title"].strip(), "context": context,
                                       "objectives": objectives, "applicable": applicable, "exclusion_reason": exclusion})
        points.append(point)
    return {"version": value["version"].strip(), "points": points}


def gold_hash(gold: dict | None) -> str | None:
    if gold is None:
        return None
    data = json.dumps(normalize_gold(gold), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _coverage_row(scenario: dict, receipt: dict, cases: dict, valid_ids: set[str]) -> dict:
    targets = set(range(1, len(scenario["objectives"]) + 1))
    witnessed = set()
    valid_evidence = []
    for witness in receipt["evidence"]:
        target, ref, step = witness["objective"], witness["case_id"], witness["step"]
        if target not in targets or ref not in cases:
            raise ValueError(f"{scenario['id']} 引用了不存在的目标或用例 {target}/{ref}")
        steps = cases[ref].get("steps", [])
        if step > len(steps) or witness["source_excerpt"] not in steps[step - 1]["expected"]:
            raise ValueError(f"{scenario['id']} 的摘录无法定位到 {ref} 的第 {step} 步预期")
        witnessed.add(target)
        if ref in valid_ids:
            valid_evidence.append(witness)
    status = receipt["status"]
    if (status == "FULLY_COVERED" and (witnessed != targets or receipt["gaps"])) or (
            status == "PARTIALLY_COVERED" and not witnessed) or (status == "NOT_COVERED" and witnessed):
        raise ValueError(f"{scenario['id']} 的覆盖状态与目标见证不一致")
    if status != "FULLY_COVERED" and not receipt["gaps"]:
        raise ValueError(f"{scenario['id']} 缺少覆盖缺口说明")
    gaps = list(receipt["gaps"])
    reason = receipt["reason"]
    valid_targets = {w["objective"] for w in valid_evidence}
    if valid_targets != witnessed:
        gaps.extend(f"目标{index}缺少有效生成用例的见证：{scenario['objectives'][index - 1]}"
                    for index in sorted(witnessed - valid_targets))
        reason += "；失去有效用例见证的目标已从覆盖证据中扣除。"
        if status != "UNDETERMINED":
            status = "PARTIALLY_COVERED" if valid_targets else "NOT_COVERED"
    return {**scenario, "status": status, "case_ids": sorted({w["case_id"] for w in valid_evidence}),
            "evidence": valid_evidence, "gaps": gaps, "reason": reason}


def build_gold_coverage(independent_gold: dict | None, receipts: list[dict], generated_cases: list[dict],
                        valid_case_ids: set[str], *, allow_incomplete: bool = False) -> dict:
    gold = normalize_gold(independent_gold)
    _validate(receipts, GOLD_JUDGE_SCHEMA, "独立基准覆盖回执")
    indexed = {row["scenario_id"]: row for row in receipts}
    if len(indexed) != len(receipts):
        raise ValueError("独立基准场景覆盖回执重复")
    source_rows = [{**scene, "point_id": point["id"], "point_title": point["title"]}
                   for point in (gold or {}).get("points", []) for scene in point["scenarios"]]
    expected = {row["id"] for row in source_rows if row["applicable"]}
    if not indexed.keys() <= expected or (not allow_incomplete and indexed.keys() != expected):
        raise ValueError("独立基准覆盖回执存在遗漏、未知或不适用编号")
    cases = {case["case_id"]: case for case in generated_cases}
    rows = []
    for row in source_rows:
        if row["id"] in indexed:
            rows.append(_coverage_row(row, indexed[row["id"]], cases, set(valid_case_ids)))
        else:
            rows.append({**row, "status": "INCOMPLETE" if row["applicable"] else "NOT_APPLICABLE",
                         "case_ids": [], "evidence": [], "gaps": [],
                         "reason": "缺少技术评测回执" if row["applicable"] else row["exclusion_reason"]})
    counts = Counter(row["status"] for row in rows)
    points = {row["point_id"] for row in rows if row["applicable"]}
    hits = {row["point_id"] for row in rows if row["status"] == "FULLY_COVERED"}
    incomplete_points = {row["point_id"] for row in rows if row["applicable"] and row["status"] != "FULLY_COVERED"}
    complete = len(indexed) == len(expected)

    def metric(numerator: int, denominator: int) -> dict:
        return {"numerator": numerator, "denominator": denominator,
                "rate": numerator / denominator if denominator and complete else None}

    return {"version": gold["version"] if gold else None, "content_hash": gold_hash(gold),
            "status": "unavailable" if not gold else "complete" if complete else "incomplete",
            "completed": len(indexed), "total": len(expected), "scenarios": rows,
            "metrics": {"scenario_coverage": metric(counts["FULLY_COVERED"], len(expected)),
                        "partial_scenario_coverage": metric(counts["PARTIALLY_COVERED"], len(expected)),
                        "point_hit": metric(len(hits), len(points)),
                        "full_point_coverage": metric(len(points - incomplete_points), len(points))}}
