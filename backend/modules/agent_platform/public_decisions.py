"""从模型主动提交的公开决策摘要构造可审计记录。"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from .serialization import strict_json_loads


FIELD = "decision_summary"
SCHEMA = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "maxLength": 120, "description": "本轮要处理的具体业务问题"},
        "basis": {"type": "string", "maxLength": 200, "description": "已有来源或当前状态中直接支持决定的事实"},
        "references": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 80},
                       "description": "已经看过的证据、用例或问题编号"},
        "reason": {"type": "string", "maxLength": 200, "description": "本轮为什么选择该工具或为何本轮不调用工具"},
        "deferred_tools": {
            "type": "array", "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "maxLength": 120, "description": "本轮可用但暂缓的工具名称"},
                    "reason": {"type": "string", "maxLength": 200, "description": "根据当前事实暂缓该工具的原因"},
                },
                "required": ["tool", "reason"], "additionalProperties": False,
            },
        },
    },
    "required": ["goal", "basis", "references", "reason", "deferred_tools"],
    "additionalProperties": False,
}

INSTRUCTIONS = (
    "\n\n为项目操作者提供公开、简短、可核对的业务决策摘要。"
    "每次调用工具时同时提交decision_summary，说明本轮业务目标、已经看到的事实、可核对编号和选择原因。"
    "只写具体事实和取舍结论，不输出内部思维过程，不抄原文或提示词，不写敏感信息。"
    "deferred_tools仅列本轮相关而未选择的工具及具体原因。"
    "如retrieve_context本轮可用却未调用，优先说明已有哪项证据足够，或缺口为何要在后续处理。"
    "用中文写，每项一句；没有出处编号时references填空数组，不编造依据。"
    '确需暂不调用工具时，只返回 {"decision_summary":{...}}，使用同一结构，reason说明为什么暂不调用。'
    "该摘要不能代替工具执行、评审或交付。"
)


def tool_schema(schema: dict) -> dict:
    """仅扩展模型调用协议，业务工具继续使用原参数契约。"""
    return {
        **schema,
        "properties": {**schema.get("properties", {}), FIELD: SCHEMA},
        "required": [*schema.get("required", []), FIELD],
    }


def _text(value: Any, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _decision(value: Any, *, available: set[str], selected: set[str]) -> dict | None:
    if not isinstance(value, dict):
        return None
    goal, basis, reason = (_text(value.get(key), limit) for key, limit in (
        ("goal", 120), ("basis", 200), ("reason", 200),
    ))
    if not goal or not basis or not reason:
        return None
    refs = value.get("references")
    references = []
    if isinstance(refs, list):
        references = [item for item in refs[:5] if isinstance(item, str)
                      and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,79}", item)]
    available_but_unused = available - selected
    deferred = []
    entries = value.get("deferred_tools")
    if isinstance(entries, list):
        for item in entries[:2]:
            if not isinstance(item, dict):
                continue
            tool = item.get("tool")
            explanation = _text(item.get("reason"), 200)
            if isinstance(tool, str) and tool in available_but_unused and explanation:
                deferred.append({"tool": tool, "reason": explanation})
    return {
        "goal": goal, "basis": basis, "reason": reason, "references": references,
        "deferred_tools": deferred,
    }


def _message_summary(output: list[Any]) -> Any:
    for item in output:
        if item.type != "message":
            continue
        for content in item.content:
            if content.type != "output_text":
                continue
            try:
                value = strict_json_loads(content.text)
            except ValueError:
                continue
            if isinstance(value, dict) and set(value) == {FIELD}:
                return value[FIELD]
    return None


def capture(
    output: list[Any], *, available_tools: list[str], parse_tool_arguments: Callable[[str], Any],
) -> list[dict]:
    """提取公开摘要，并在业务验收前还原工具原有参数。"""
    calls = [item for item in output if item.type == "function_call"]
    available, selected = set(available_tools), {item.name for item in calls}
    if not calls:
        decision = _decision(_message_summary(output), available=available, selected=selected)
        return [decision] if decision else []

    records = []
    for call in calls:
        try:
            arguments = parse_tool_arguments(call.arguments)
        except ValueError:
            continue
        if not isinstance(arguments, dict) or FIELD not in arguments:
            continue
        summary = arguments.pop(FIELD)
        call.arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        decision = _decision(summary, available=available, selected=selected)
        if decision:
            records.append({**decision, "tool": call.name, "call_id": call.call_id})
    return records
