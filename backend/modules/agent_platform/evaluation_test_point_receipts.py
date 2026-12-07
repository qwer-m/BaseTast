"""保存与读取独立测试点核对回执，正式评测和生成编号由各自的流程管理。"""

from __future__ import annotations

from datetime import UTC
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.db.model_defs import TestPointComparisonReceipt
from .evaluation_test_points import PointComparisonMode
from .run_contract import input_payload_hash
from .sources import SourceSnapshot


RECEIPT_SCHEMA_VERSION = "test-point-comparison-v3"


class ReceiptIntegrityError(ValueError):
    """存储的评测正文未通过完整性校验。"""


def save_comparison_receipt(
    db: Session, *, user_id: int, project_id: int, run_id: int, requirement_doc_id: int,
    requirement: str, source_snapshot: SourceSnapshot, ai_points: list[dict], manual_points: list[dict],
    result: dict[str, Any], comparison_version: str,
    mode: PointComparisonMode = PointComparisonMode.REQUIREMENT_COVERAGE,
) -> str:
    if source_snapshot.document_id != requirement_doc_id:
        raise ValueError("回执来源与请求中的需求文档不一致")
    payload = {
        "schema_version": RECEIPT_SCHEMA_VERSION, "comparison_version": comparison_version, "mode": mode.value,
        "requirement": requirement, "source_snapshot": source_snapshot.to_dict(),
        "requirement_hash": input_payload_hash(requirement),
        "ai_points": ai_points, "manual_points": manual_points,
        "rows": result["rows"], "unreferenced_ai_ids": result["unreferenced_ai_ids"],
    }
    if "requirement_findings" in result:
        payload["requirement_findings"] = result["requirement_findings"]
    if "knowledge_retrieval" in result:
        payload["knowledge_retrieval"] = result["knowledge_retrieval"]
    record = TestPointComparisonReceipt(
        user_id=user_id, project_id=project_id, run_id=run_id, requirement_doc_id=requirement_doc_id,
        payload=payload, payload_hash=input_payload_hash(payload),
    )
    db.add(record)
    try:
        db.flush()
        receipt_id = str(record.id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return receipt_id


def read_comparison_receipt(
    db: Session, *, user_id: int, project_id: int, run_id: int, requirement_doc_id: int,
    receipt_id: int | None = None,
    mode: PointComparisonMode = PointComparisonMode.REQUIREMENT_COVERAGE,
) -> dict[str, Any] | None:
    query = select(TestPointComparisonReceipt).filter_by(
        user_id=user_id, project_id=project_id, run_id=run_id, requirement_doc_id=requirement_doc_id,
    )
    # 旧回执没有方式字段，归入需求覆盖历史。校验原始载荷后再补充返回字段。
    stored_mode = TestPointComparisonReceipt.payload["mode"].as_string()
    query = query.where(func.coalesce(stored_mode, PointComparisonMode.REQUIREMENT_COVERAGE.value) == mode.value)
    if receipt_id is not None:
        query = query.filter_by(id=receipt_id)
    record = db.scalars(query.order_by(TestPointComparisonReceipt.id.desc()).limit(1)).first()
    if record is None:
        return None
    if input_payload_hash(record.payload) != record.payload_hash:
        raise ReceiptIntegrityError("测试点核对回执完整性校验失败")
    return {
        **record.payload, "mode": mode.value, "receipt_id": str(record.id),
        "project_id": record.project_id, "user_id": record.user_id,
        "run_id": record.run_id, "requirement_doc_id": record.requirement_doc_id,
        "created_at": record.created_at.replace(tzinfo=UTC).isoformat(),
    }
