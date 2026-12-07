"""测试生成的原始证据和真实人工批准；不调用模型，不解释或压缩需求。"""

from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy
import hashlib
import logging
import math
from pathlib import Path
import re
import unicodedata
from typing import Any

from sqlalchemy import select

from core.db.model_defs import AgentApproval, AgentArtifactBlob, AgentNodeRun, AgentRun
from modules.knowledge_base_components.document.document_asset_service import (
    MANIFEST_VERSION, document_page_image_path, document_page_text, document_reading_layouts,
    load_document_manifest,
)
from .action_journal import action_state_hash
from .checkpoint_storage import ArtifactStore, content_hash
from .generation_documents import get_requirement_document
from .sources import (
    DOCUMENT_SOURCE_KINDS, GENERATION_DOCUMENT_KIND, KNOWLEDGE_DOCUMENT_KIND,
    SOURCE_ARTIFACT_KEY, SourceSnapshot, assert_same_source, persisted_source_snapshot,
)


logger = logging.getLogger(__name__)


class GenerationSourceError(ValueError):
    """可直接展示给用户的生成来源问题。"""


def _east_asian_letter(character):
    """识别无需空格分词的汉字、假名及部首；不吞掉韩文或西文词界。"""
    name = unicodedata.name(character, "") if character else ""
    return (name.startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-", "HIRAGANA ", "KATAKANA "))
            and unicodedata.category(character).startswith("L")) or name.startswith(("CJK RADICAL ", "KANGXI RADICAL "))


def quote_presentation(text):
    """引用容纳东亚文字的版面空白，保留西文词界、数字分隔和硬段落边界。"""
    value = unicodedata.normalize("NFKC", text)

    def whitespace(match):
        gap = match.group(0)
        if "\f" in gap:
            return "\f"
        if chr(0x2029) in gap or len(re.findall(r"\r\n|[\r\n\u2028]", gap)) > 1:
            return "\n\n"
        if "\t" in gap:
            return "\t"
        left = value[match.start() - 1] if match.start() else ""
        right = value[match.end()] if match.end() < len(value) else ""
        return "" if _east_asian_letter(left) or _east_asian_letter(right) else " "

    return re.sub(r"\s+", whitespace, value).strip()


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}必须是非空字符串")
    return value


def _hash(value: Any, name: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise ValueError(f"{name}必须是完整SHA256")
    return value


def _region(value: Any) -> dict[str, float]:
    if not isinstance(value, dict) or set(value) != {"x", "y", "width", "height"}:
        raise ValueError("图片范围必须包含完整的归一化坐标")
    if any(type(number) not in (int, float) or not math.isfinite(number) for number in value.values()):
        raise ValueError("图片范围必须是有限数值")
    result = {key: float(number) for key, number in value.items()}
    if (result["x"] < 0 or result["y"] < 0 or result["width"] <= 0 or result["height"] <= 0
            or result["x"] + result["width"] > 1.000001 or result["y"] + result["height"] > 1.000001):
        raise ValueError("图片范围超出页面")
    return result


def _manifest(source: dict[str, Any]) -> dict[str, Any]:
    filename = source.get("filename")
    if filename and Path(filename).suffix.lower() != ".pdf":
        raise GenerationSourceError("测试生成需要带可提取文字层的 PDF，请转换后重新上传")
    try:
        document_id = source["document_id"]
        manifest = (load_document_manifest(document_id, generation=True) if source["kind"] == GENERATION_DOCUMENT_KIND
                    else load_document_manifest(document_id))
    except FileNotFoundError as error:
        raise GenerationSourceError("文档缺少原始页面资产，请用原 PDF 重新上传") from error
    if manifest.get("media_type") != "application/pdf":
        raise GenerationSourceError("测试生成需要带可提取文字层的 PDF，请转换后重新上传")
    if (manifest.get("schema_version") != MANIFEST_VERSION or manifest.get("document_id") != source["document_id"]
            or manifest.get("source_sha256") != source["content_hash"]):
        raise GenerationSourceError("页面资产版本或指纹与需求来源不一致，请用原 PDF 重新上传")
    return manifest


def _page_blocks(page: dict[str, Any], text: str, source_hash: str) -> list[dict[str, Any]]:
    blocks, known = [], set()
    for original in page.get("blocks", []):
        if not isinstance(original, dict):
            raise ValueError("原始页面块必须是对象")
        block = deepcopy(original)
        identity = _text(block.get("block_id"), "原始块编号")
        if identity in known or block.get("asset_source_sha256") != source_hash:
            raise ValueError("原始页面块重复或不属于本次来源")
        known.add(identity)
        if block.get("type") == "image":
            block["bbox"] = _region(block.get("bbox"))
        elif "source_span" in block:
            span = block["source_span"]
            if (not isinstance(span, dict) or set(span) != {"start", "end"}
                    or any(type(span[key]) is not int for key in span)
                    or not 0 <= span["start"] <= span["end"] <= len(text)
                    or block.get("text") != text[span["start"]:span["end"]]):
                raise ValueError("原始页面块的文字与坐标范围不一致")
        blocks.append(block)
    return blocks


def _reading_regions(text, blocks, sidebars):
    """按侧栏边界投影已经核验的页文字，保留每段正文和侧栏在原页上的坐标与区间。"""
    regions = [_region(sidebar) for sidebar in sidebars]
    segments = [[] for _ in range(len(regions) + 1)]

    def region_for(box):
        for index, region in enumerate(regions, 1):
            if (region["x"] <= box["x"] and box["x"] + box["width"] <= region["x"] + region["width"]
                    and region["y"] <= box["y"] and box["y"] + box["height"] <= region["y"] + region["height"]):
                return index
        return 0

    for block in blocks:
        if block.get("type") != "text_line":
            continue
        identity, bbox = block["block_id"], block["bbox"]
        index = region_for(bbox)
        if index or not block.get("text_runs") or not any(
            bbox["x"] < region["x"] + region["width"] and region["x"] < bbox["x"] + bbox["width"]
            and bbox["y"] < region["y"] + region["height"] and region["y"] < bbox["y"] + bbox["height"]
            for region in regions
        ):
            segments[index].append({"block_id": identity, "source_span": block["source_span"], "bbox": bbox})
            continue
        block_span = block["source_span"]
        cursor = block_span["start"]
        for run in block["text_runs"]:
            span = run["source_span"]
            if (run["asset_source_sha256"] != block["asset_source_sha256"]
                    or not cursor <= span["start"] < span["end"] <= block_span["end"]
                    or text[cursor:span["start"]].strip()
                    or run["text"] != text[span["start"]:span["end"]]):
                raise ValueError("侧栏分离所用文字与同源页坐标不一致")
            segments[region_for(run["bbox"])].append({
                "block_id": identity, "source_span": span, "bbox": run["bbox"], "run_id": run["run_id"],
            })
            cursor = span["end"]
        if text[cursor:block_span["end"]].strip():
            raise ValueError("侧栏分离所用文字与同源页坐标不一致")

    def render(parts):
        output, previous, cursor = [], None, 0
        for part in parts:
            start, end = part["source_span"]["start"], part["source_span"]["end"]
            if previous is not None:
                if previous["block_id"] == part["block_id"]:
                    gap = text[previous["source_span"]["end"]:start]
                    separator = gap if not gap.strip() else "\n\n"
                else:
                    separator = "\n"
                output.append(separator)
                cursor += len(separator)
            output.append(text[start:end])
            part["text_span"] = {"start": cursor, "end": cursor + end - start}
            cursor += end - start
            previous = part
        return {"text": "".join(output), "source_spans": parts,
                "block_ids": list(dict.fromkeys(part["block_id"] for part in parts))}

    if not segments[0] or not any(segments[1:]):
        return None
    return {**render(segments[0]), "layout_sidebars": [
        {"bbox": region, **render(parts)} for region, parts in zip(regions, segments[1:]) if parts
    ]}


def _table_projection(content, tables):
    """仅重排由真实坐标完整定位的表格，保留文字在原页与阅读文本中的对应区间。"""
    if not tables:
        return content, False
    text = content["text"]
    original_parts = content.get("source_spans") or [{
        "source_span": {"start": 0, "end": len(text)}, "text_span": {"start": 0, "end": len(text)},
    }]
    starts = [part["source_span"]["start"] for part in original_parts]

    def reading_span(segment):
        start, end = (segment["original_source_span"][key] for key in ("start", "end"))
        index = bisect_right(starts, start) - 1
        if index < 0 or end > original_parts[index]["source_span"]["end"]:
            return None
        offset = original_parts[index]["text_span"]["start"] - starts[index]
        return (start + offset, end + offset)

    replacements, ambiguous = [], False
    for table in tables:
        rows = [{cell["column_index"]: cell["segments"] for cell in row["cells"]} for row in table["rows"]]
        segments = [segment for row in rows for cell in row.values() for segment in cell]
        locations = [reading_span(segment) for segment in segments]
        if None in locations:
            ambiguous = True
            continue
        locations.sort()
        if any(end > start or text[end:start].strip()
               for (_, end), (start, _) in zip(locations, locations[1:])):
            ambiguous = True
            continue
        replacements.append((locations[0][0], locations[-1][1], table["table_id"], rows))
    replacements.sort(key=lambda replacement: replacement[0])
    if any(end > start for (_, end, _, _), (start, _, _, _) in zip(replacements, replacements[1:])):
        return content, True
    if not replacements:
        return content, ambiguous

    chunks, spans, length = [], [], 0

    def append(value, part=None):
        nonlocal length
        chunks.append(value)
        if part is not None:
            spans.append({**part, "text_span": {"start": length, "end": length + len(value)}})
        length += len(value)

    def append_unchanged(start, end):
        cursor = start
        for part in original_parts:
            part_start, part_end = (part["text_span"][key] for key in ("start", "end"))
            first, last = max(start, part_start), min(end, part_end)
            if first < last:
                append(text[cursor:first])
                offset = part["source_span"]["start"] - part_start
                append(text[first:last], {**part, "source_span": {"start": first + offset, "end": last + offset}})
                cursor = last
        append(text[cursor:end])

    cursor = 0
    for start, end, _, rows in replacements:
        append_unchanged(cursor, start)
        column_count = max(column for row in rows for column in row) + 1
        for row in rows:
            append("\n\n")
            for column in range(column_count):
                if column:
                    append("\t")
                for index, segment in enumerate(row.get(column, [])):
                    if index:
                        append(" ")
                    append(segment["text"], {"block_id": segment["block_id"],
                                             "source_span": segment["original_source_span"]})
        append("\n\n")
        cursor = end
    append_unchanged(cursor, len(text))
    return {**content, "text": "".join(chunks), "source_spans": spans,
            "table_ids": [identity for _, _, identity, _ in replacements]}, ambiguous


def build_evidence_catalog(source: dict[str, Any], requirement: str) -> dict[str, Any]:
    """只组织原文和原图锚点，不生成事实、摘要、治理或测试规划。"""
    if source["kind"] == "inline":
        return {"document_id": None, "items": [{
            "evidence_id": "EV-0001", "kind": "text", "text": requirement,
            "document_id": None, "page_number": None, "block_ids": [],
            "source_offset_start": 0, "source_offset_end": len(requirement),
            "asset_source_sha256": source["content_hash"],
        }]}
    manifest = _manifest(source)
    document_id = source["document_id"]
    layouts = document_reading_layouts(document_id, manifest)
    items, seen, image_only, uncertain_tables = [], set(), [], []
    for page in sorted(manifest["pages"], key=lambda value: value["page_number"]):
        number = page["page_number"]
        if type(number) is not int or number < 1 or number in seen:
            raise ValueError("原始页面编号无效或重复")
        seen.add(number)
        page_hash = _hash(page.get("image_sha256"), "页面图像摘要")
        text = document_page_text(document_id, number, manifest=manifest)
        if not isinstance(text, str):
            raise ValueError("原始页面正文不是字符串")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != _hash(page.get("text_sha256"), "页面文字摘要"):
            raise ValueError("实际原文与冻结页面文字摘要不一致")
        blocks = _page_blocks(page, text, source["content_hash"])
        common = {"document_id": document_id, "page_number": number,
                  "asset_source_sha256": source["content_hash"], "page_image_sha256": page_hash}
        with document_page_image_path(document_id, number, manifest=manifest).open("rb") as image:
            if hashlib.file_digest(image, "sha256").hexdigest() != page_hash:
                raise ValueError(f"第 {number} 页图像与冻结资产摘要不一致")
        if text.strip():
            layout = layouts[number]
            reading = _reading_regions(text, blocks, layout["sidebars"]) if layout["sidebars"] else None
            content = reading or {"text": text, "block_ids": [block["block_id"] for block in blocks if block.get("type") != "image"]}
            content, ambiguous = _table_projection(content, layout["tables"])
            if ambiguous or layout["ambiguous_tables"]:
                uncertain_tables.append(number)
            items.append({"evidence_id": f"EV-{len(items) + 1:04d}", "kind": "text", **common, **content,
                          "source_offset_start": 0, "source_offset_end": len(text)})
        images = [block for block in blocks if block.get("type") == "image"]
        if not text.strip() and images:
            image_only.append(number)
        if not text.strip() and not images:
            images = [{"bbox": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]
        for block in images:
            items.append({"evidence_id": f"EV-{len(items) + 1:04d}", "kind": "image", "text": "",
                          **common, "block_ids": [block["block_id"]] if "block_id" in block else [],
                          "source_offset_start": 0, "source_offset_end": 0, "image_region": block["bbox"]})
    if not any(item["kind"] == "text" for item in items):
        raise GenerationSourceError("PDF 没有可提取的需求文字，请上传带文字层的 PDF")
    catalog = {"document_id": document_id, "items": items}
    warnings = []
    if image_only:
        warnings.append(f"第 {'、'.join(map(str, image_only))} 页只有图像。若页面包含规则表或需求正文，请上传带文字层的版本")
    if uncertain_tables:
        warnings.append(f"第 {'、'.join(map(str, uncertain_tables))} 页有表格无法可靠还原行列，需对照原页核对")
    if warnings:
        catalog["warnings"] = warnings
    return catalog


def inspect_generation_source(source: SourceSnapshot) -> dict[str, Any]:
    """创建任务与选择文档共用实际证据校验，避免解析状态掩盖不可执行的来源。"""
    try:
        catalog = build_evidence_catalog(source.to_dict(), "")
    except GenerationSourceError as error:
        return {"ready": False, "error": str(error), "warnings": []}
    except FileNotFoundError:
        logger.warning("需求文档 %s 的原文件或页面资产缺失", source.document_id, exc_info=True)
        return {"ready": False, "error": "原文件或页面资产不完整，请用原 PDF 重新上传", "warnings": []}
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("需求文档 %s 的原始证据校验失败", source.document_id, exc_info=True)
        return {"ready": False, "error": "原始证据校验失败，请用原 PDF 重新上传", "warnings": []}
    return {"ready": True, "error": None, "warnings": catalog.get("warnings", [])}


def _approval_state_exists(context, approval, source_run) -> None:
    node = context.db.get(AgentNodeRun, approval.node_run_id)
    if node is None or node.run_id != source_run.id:
        raise ValueError("人工批准缺少真实所属节点")
    state_hash = _hash(approval.request_payload.get("state_hash"), "人工批准状态摘要")
    store = ArtifactStore(context.db, user_id=context.user_id, project_id=context.project_id)
    blob = context.db.get(AgentArtifactBlob, store._ref(state_hash)["id"])
    if (blob is None or blob.user_id != context.user_id or blob.project_id != context.project_id
            or blob.sha256 != state_hash or blob.payload_hash != content_hash(blob.payload)):
        raise ValueError("人工批准缺少同用户同项目的不可变状态证明")


def approval_evidence_id(approval_id: int, item_number: int) -> str:
    """引用使用真实审批及原问题序号；完整问题身份另存，不让模型复写技术摘要。"""
    if any(type(value) is not int or value < 1 for value in (approval_id, item_number)):
        raise ValueError("批准来源必须绑定真实审批和正整数问题序号")
    return f"AP-{approval_id}-{item_number}"


def approved_source_decisions(context, source_ref: dict[str, Any], current_run) -> list[dict[str, Any]]:
    """按首次执行的UTC时钟冻结批准，不混用数据库本地创建时间。"""
    if current_run.started_at is None:
        raise ValueError("本次运行尚未开始，无法冻结批准目录")
    rows = context.db.execute(select(AgentApproval, AgentRun).join(
        AgentRun, AgentApproval.run_id == AgentRun.id,
    ).where(
        AgentApproval.status == "approved", AgentApproval.decided_by_user_id == context.user_id,
        AgentApproval.decided_at.is_not(None), AgentApproval.decided_at <= current_run.started_at,
        AgentRun.user_id == context.user_id, AgentRun.project_id == context.project_id,
    ).order_by(AgentApproval.id)).all()
    decisions = []
    expected = SourceSnapshot.from_dict(source_ref)
    for approval, source_run in rows:
        request = approval.request_payload
        if not isinstance(request, dict) or request.get("kind") != "source_conflicts":
            continue
        if persisted_source_snapshot(source_run) != expected:
            continue
        _approval_state_exists(context, approval, source_run)
        items = request.get("items")
        answers = (approval.decision_payload or {}).get("conflict_answers")
        if (not isinstance(items, list) or not items or not isinstance(answers, dict)
                or any(not isinstance(item, dict) for item in items)
                or len({item.get("id") for item in items}) != len(items)
                or set(answers) != {item.get("id") for item in items}):
            raise ValueError("人工批准的问题集合与真实答复不一致")
        for item_number, item in enumerate(items, 1):
            identity = _text(item.get("id"), "原批准问题身份")
            resolution = _text(answers[identity], "原批准答复")
            evidence_id = approval_evidence_id(approval.id, item_number)
            decisions.append({
                "evidence_id": evidence_id, "kind": "approved_decision",
                "approval_id": approval.id, "origin_run_id": source_run.id,
                "origin_node_id": approval.node_run_id, "original_issue_id": identity,
                "decided_by_user_id": approval.decided_by_user_id, "decided_at": approval.decided_at.isoformat(),
                "approval_state_hash": request["state_hash"], "source_ref": deepcopy(source_ref),
                "question": deepcopy(item), "resolution": resolution,
                "text": f"原始问题：{item.get('reason', '')}\n适用范围：{item.get('coverage_fragment', '')}\n人工批准原话：{resolution}",
            })
    return decisions


def prepare_generation_evidence(context, arguments: dict[str, Any]) -> dict[str, Any]:
    """读取本次固定来源和已批准口径；不写业务数据库。"""
    run = context.db.get(AgentRun, context.run_id)
    if run is None or (run.user_id, run.project_id) != (context.user_id, context.project_id):
        raise ValueError("生成来源的用户、项目或运行无效")
    document_id = arguments.get("requirement_doc_id")
    if document_id is not None:
        if type(document_id) is not int or document_id < 1:
            raise ValueError("需求文档编号无效")
        kind = arguments.get("requirement_source_kind", KNOWLEDGE_DOCUMENT_KIND)
        document = get_requirement_document(
            context.db, project_id=context.project_id, document_id=document_id, kind=kind, user_id=context.user_id,
        )
        if document is None:
            raise ValueError("需求文档不存在或不属于当前用户项目")
        snapshot = SourceSnapshot.from_document(document, kind=kind)
        requirement = _text(document.content, "原始需求正文")
        task_requirement = arguments.get("requirement", "")
        if not isinstance(task_requirement, str):
            raise ValueError("本轮用户补充必须是字符串")
    else:
        requirement = _text(arguments.get("requirement"), "原始需求正文").strip()
        snapshot = SourceSnapshot.from_text(requirement)
        task_requirement = ""
    frozen = persisted_source_snapshot(run)
    if frozen is None:
        raise ValueError("本次运行没有冻结的真实来源")
    assert_same_source(frozen, snapshot)
    source = snapshot.to_dict()
    if SOURCE_ARTIFACT_KEY in context.artifacts:
        assert_same_source(snapshot, SourceSnapshot.from_dict(context.artifacts[SOURCE_ARTIFACT_KEY]))
    catalog = build_evidence_catalog(source, requirement)
    if task_requirement.strip():
        # 补充只属于当前运行，不能改写PDF指纹、冒充人工批准或从历史任务自动复用。
        text_hash = hashlib.sha256(task_requirement.encode("utf-8")).hexdigest()
        catalog["items"].append({
            "evidence_id": "TR-0001", "kind": "task_requirement",
            "origin": "run_input.requirement", "text": task_requirement, "content_hash": text_hash,
            "user_id": context.user_id, "project_id": context.project_id, "run_id": context.run_id,
            "document_id": None, "page_number": None, "block_ids": [],
            "source_offset_start": 0, "source_offset_end": len(task_requirement),
        })
    approvals = approved_source_decisions(context, source, run)
    catalog["items"].extend(deepcopy(approvals))
    context.artifacts[SOURCE_ARTIFACT_KEY] = deepcopy(source)
    context.artifacts["requirement_evidence"] = {"source": deepcopy(source), "evidence_catalog": deepcopy(catalog)}
    return {"source_ref": source, "requirement": requirement, "evidence_catalog": catalog,
            "approved_decisions": approvals}


def source_image_descriptor(source_ref: dict[str, Any], page_number: int) -> dict[str, Any]:
    if source_ref["kind"] not in DOCUMENT_SOURCE_KINDS or type(page_number) is not int or page_number < 1:
        raise ValueError("只有当前文档的真实页码可以查看原图")
    manifest = _manifest(source_ref)
    page = next((page for page in manifest["pages"] if page["page_number"] == page_number), None)
    if page is None:
        raise ValueError("页码不属于本次冻结文档")
    image_hash = _hash(page["image_sha256"], "页面图像摘要")
    image = document_page_image_path(source_ref["document_id"], page_number, manifest=manifest)
    if hashlib.sha256(image.read_bytes()).hexdigest() != image_hash:
        raise ValueError("实际页面图像与冻结资产摘要不一致")
    text = document_page_text(source_ref["document_id"], page_number, manifest=manifest)
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != _hash(page.get("text_sha256"), "页面文字摘要"):
        raise ValueError("实际页面文字与冻结资产摘要不一致")
    # 正文已在原始证据目录保存；图像描述只携带真实局部渲染所需锚点。
    blocks = [{key: deepcopy(block[key]) for key in ("block_id", "type", "bbox")}
              for block in _page_blocks(page, text, source_ref["content_hash"]) if block.get("type") == "image"]
    source_kind = GENERATION_DOCUMENT_KIND if source_ref["kind"] == GENERATION_DOCUMENT_KIND else "document"
    return {"source_kind": source_kind, "document_id": source_ref["document_id"], "page_number": page_number,
            "asset_source_sha256": source_ref["content_hash"], "page_image_sha256": image_hash,
            "region": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
            "blocks": blocks}
