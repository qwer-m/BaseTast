"""人工修订关系仅由可追溯的原始编号、行内容和人工标记建立。"""

from __future__ import annotations

from collections import defaultdict
import re

from .evaluation_case_fields import case_value


def _source_ids(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item for item in re.split(r"[,，、;；\s]+", str(value or "").strip()) if item]


def _manual_status(row, modified):
    content = row["content"]
    label = str(content.get("human_review_status") or content.get("人工处理状态") or "").strip().upper()
    reason = str(content.get("human_review_reason") or content.get("修改原因") or content.get("跳过原因") or "").strip()
    if row["skipped"] or label in {"SKIPPED", "SKIP", "跳过"}:
        return "SKIPPED", reason or "人工行标记 SKIP，未提供具体跳过原因。"
    if label in {"REJECTED", "拒绝"}:
        return "REJECTED", reason or "人工标记拒绝。"
    if label in {"ACCEPTED", "MODIFIED", "已采纳", "修改后采纳"}:
        return ("MODIFIED" if modified or label in {"MODIFIED", "修改后采纳"} else "ACCEPTED"), reason or "人工标记采纳。"
    # 仅实际执行的行有采用证据；未标记的复制行仍为未评审。
    if any(str(value).strip().upper() in {"PASS", "FAIL", "通过", "失败"} for key, value in content.items()
           if key not in {"id", "description", "test_module", "preconditions", "steps", "expected_result", "priority", "test_input"}):
        return ("MODIFIED" if modified else "ACCEPTED"), reason or "人工行记录了执行结果。"
    return "UNREVIEWED", reason or "没有明确的采纳或执行记录。"


def revision_mapping(cases, reference):
    from .test_case_evaluation_workflow import _generated_case_key, _manual_case_key, _manual_rows

    manual = _manual_rows(reference)
    indexed = {case["case_id"]: case for case in cases}
    keys = {ref: _generated_case_key(case) for ref, case in indexed.items()}
    by_key, by_title = defaultdict(list), defaultdict(list)
    for ref, key in keys.items():
        by_key[key].append(ref)
        by_title[key[0]].append(ref)
    rows, by_generated = [], defaultdict(list)
    for manual_ref, row in (manual or {}).items():
        content = row["content"]
        key = _manual_case_key(row)
        explicit = _source_ids(row.get("source_case_ids") or content.get("source_case_ids") or content.get("原始用例ID"))
        own = str(case_value(content, "id")).strip()
        candidates = by_key.get(key) or by_title.get(key[0], [])
        if explicit:
            if len(set(explicit)) != len(explicit) or set(explicit) - indexed.keys():
                raise ValueError(f"{manual_ref} 引用了重复或不存在的原始用例")
            sources, method = explicit, "SOURCE_ID"
        elif own in indexed:
            sources, method = [own], "CASE_ID"
        elif len(candidates) == 1:
            sources, method = list(candidates), "EXACT_CONTENT" if key in by_key else "EXACT_TITLE"
        else:
            sources, method = [], "AMBIGUOUS" if candidates else "UNLINKED"
        changes = []
        if len(sources) > 1:
            changes.append("MERGED")
        if sources and any(keys[ref] != key for ref in sources):
            changes.append("CONTENT_MODIFIED")
        if sources and any(str(case_value(content, "priority")).strip() != str(indexed[ref].get("priority") or "").strip()
                           for ref in sources):
            changes.append("PRIORITY_CHANGED")
        explicit_change = content.get("revision_type") or content.get("修订类型")
        if explicit_change:
            changes.append(str(explicit_change))
        status, reason = _manual_status(row, bool(changes))
        item = {"manual_ref": manual_ref, "case_ids": sources, "change_types": changes,
                "method": method, "status": status, "reason": reason}
        rows.append(item)
        for ref in sources:
            by_generated[ref].append(item)
    for item in rows:
        if any(len(by_generated[ref]) > 1 for ref in item["case_ids"]):
            item["change_types"].append("SPLIT_OR_MULTIPLE_ROWS")
        if not item["change_types"]:
            item["change_types"] = ["UNCHANGED" if item["case_ids"] else (
                "ADDED" if len(by_generated) == len(indexed) else "UNLINKED"
            )]
    if manual is not None:
        for ref in indexed.keys() - by_generated.keys():
            rows.append({"manual_ref": None, "case_ids": [ref], "change_types": ["ABSENT_FROM_REVISION"],
                         "method": "UNLINKED", "status": "UNREVIEWED", "reason": "修订稿未找到可核对的关联行。"})
    return rows, by_generated
