"""工作台需求的读取、替换和删除，复用页面解析能力，独立于知识库。"""

from __future__ import annotations

import logging
from pathlib import Path
from threading import Lock

from pypdf.errors import PdfReadError
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from core.db.model_defs import AgentGenerationDocument, AgentGenerationNumber, AgentRun, KnowledgeDocument, Project
from modules.knowledge_base_components.document.document_asset_service import (
    delete_document_assets, has_reusable_document_assets, prepare_document_assets,
)
from modules.knowledge_base_components.document.offline_parse import validate_parsed_content
from .lifecycle import ACTIVE_RUN_STATUSES
from .sources import GENERATION_DOCUMENT_KIND, KNOWLEDGE_DOCUMENT_KIND, SourceSnapshot


_parse_lock = Lock()
_logger = logging.getLogger(__name__)


def get_requirement_document(db: Session, *, project_id: int, document_id: int, kind: str,
                             user_id: int | None = None,
                             current_only: bool = False) -> AgentGenerationDocument | KnowledgeDocument | None:
    model = {GENERATION_DOCUMENT_KIND: AgentGenerationDocument, KNOWLEDGE_DOCUMENT_KIND: KnowledgeDocument}.get(kind)
    if model is None:
        raise ValueError("需求来源类型无效")
    query = select(model).where(model.project_id == project_id, model.id == document_id)
    if current_only:
        if kind == GENERATION_DOCUMENT_KIND:
            query = query.where(AgentGenerationDocument.current_slot == 1)
        query = query.with_for_update().execution_options(populate_existing=True)
    document = db.scalar(query)
    if document is None or (user_id is not None and document.user_id not in (None, 0, user_id)):
        return None
    return document


def document_payload(document: AgentGenerationDocument | SourceSnapshot) -> dict:
    return {
        "id": document.document_id if isinstance(document, SourceSnapshot) else document.id,
        "filename": document.filename, "doc_type": "requirement", "content_preview": "",
        "linked_test_case_count": 0, "parse_status": "success", "parse_error": None,
    }


def list_generation_documents(db: Session, *, project_id: int, user_id: int, history: bool) -> list[dict]:
    current = db.scalar(select(AgentGenerationDocument).where(
        AgentGenerationDocument.project_id == project_id, AgentGenerationDocument.user_id == user_id,
        AgentGenerationDocument.current_slot == 1,
    ).options(defer(AgentGenerationDocument.content)))
    items = {current.id: document_payload(current)} if current is not None else {}
    if history:
        snapshots = db.scalars(select(AgentRun.run_context["artifacts"]["requirement_source"]).join(
            AgentGenerationNumber, AgentGenerationNumber.run_id == AgentRun.id,
        ).where(
            AgentRun.project_id == project_id, AgentRun.user_id == user_id, AgentRun.status == "success",
            AgentGenerationNumber.source_key.startswith(f"{GENERATION_DOCUMENT_KIND}:"),
        ).order_by(AgentRun.id.desc()))
        for payload in snapshots:
            if payload:
                source = SourceSnapshot.from_dict(payload)
                items.setdefault(source.document_id, document_payload(source))
    return list(items.values())


def _lock_project(db: Session, project_id: int, user_id: int) -> None:
    if db.scalar(select(Project.id).where(Project.id == project_id, Project.user_id == user_id).with_for_update()) is None:
        raise LookupError("项目不存在或无权访问")


def _active_document_run(document_id, project_id, user_id):
    return select(AgentRun.id).where(
        AgentRun.project_id == project_id, AgentRun.user_id == user_id,
        AgentRun.status.in_(ACTIVE_RUN_STATUSES),
        AgentRun.input_payload["requirement_source_kind"].as_string() == GENERATION_DOCUMENT_KIND,
        AgentRun.input_payload["requirement_doc_id"].as_integer() == document_id,
    )


def cleanup_retired_generation_documents(db: Session, *, document_id: int | None = None, limit: int = 20) -> int:
    """工作台已解除绑定且没有活动引用时，回收原件、页资产和临时表记录。"""
    query = select(AgentGenerationDocument.id, AgentGenerationDocument.project_id, AgentGenerationDocument.user_id).where(
        AgentGenerationDocument.current_slot.is_(None),
        ~_active_document_run(AgentGenerationDocument.id, AgentGenerationDocument.project_id,
                              AgentGenerationDocument.user_id).exists(),
    )
    if document_id is not None:
        query = query.where(AgentGenerationDocument.id == document_id)
    candidates = db.execute(query.order_by(AgentGenerationDocument.id).limit(limit)).all()
    db.rollback()
    removed = 0
    for source_id, project_id, user_id in candidates:
        try:
            _lock_project(db, project_id, user_id)
            document = db.get(AgentGenerationDocument, source_id)
            if document is None or document.current_slot is not None or db.scalar(
                    _active_document_run(source_id, project_id, user_id).limit(1)) is not None:
                db.rollback()
                continue
            delete_document_assets(source_id, generation=True)
            db.delete(document)
            db.commit()
            removed += 1
        except (OSError, LookupError):
            db.rollback()
            _logger.exception("暂时无法清理已移除的工作台需求 %s", source_id)
    return removed


def replace_generation_document(db: Session, *, project_id: int, user_id: int, filename: str,
                                file_path: str, content_hash: str) -> tuple[AgentGenerationDocument, bool]:
    if Path(filename).suffix.lower() != ".pdf":
        raise ValueError("测试生成需要带可提取文字层的 PDF")
    _lock_project(db, project_id, user_id)
    current = db.query(AgentGenerationDocument).filter_by(project_id=project_id, user_id=user_id, current_slot=1).first()
    if current is not None and current.content_hash == content_hash and has_reusable_document_assets(
            current.id, content_hash, generation=True):
        db.commit()
        return current, True
    old_id = None
    if current is not None:
        old_id = current.id
        current.current_slot = None
        db.flush()
    document = AgentGenerationDocument(project_id=project_id, user_id=user_id, filename=filename,
                                       content_hash=content_hash, content="")
    db.add(document)
    db.flush()
    document_id = document.id
    try:
        with _parse_lock:
            try:
                parsed = prepare_document_assets(document_id=document_id, source_path=file_path,
                                                 original_filename=filename, generation=True)
            except PdfReadError as error:
                raise ValueError("PDF 无法解析，请重新上传可读取的原文件") from error
        if parsed["manifest"]["source_sha256"] != content_hash:
            raise ValueError("原件指纹与上传内容不一致")
        document.content = parsed["document_text"]
        validate_parsed_content(document.content)
        db.commit()
    except Exception:
        db.rollback()
        delete_document_assets(document_id, generation=True)
        raise
    if old_id is not None:
        cleanup_retired_generation_documents(db, document_id=old_id)
    return document, False


def delete_generation_document(db: Session, *, project_id: int, user_id: int, document_id: int) -> None:
    _lock_project(db, project_id, user_id)
    document = get_requirement_document(db, project_id=project_id, user_id=user_id, document_id=document_id,
                                        kind=GENERATION_DOCUMENT_KIND, current_only=True)
    if document is None:
        raise LookupError("工作台需求不存在")
    document.current_slot = None
    db.commit()
    cleanup_retired_generation_documents(db, document_id=document_id)
