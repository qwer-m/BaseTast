"""
知识库领域服务。

职责：
1. 对外暴露知识库相关能力。
2. 把具体实现拆分到 knowledge_base_components，降低单文件复杂度。
3. 编排文档解析、索引和检索流程。
"""

from __future__ import annotations

from typing import Optional
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy.orm import Session

from modules.knowledge_base_components.context.context_ops import (
    get_all_context_impl,
    get_relevant_context_impl,
)
from modules.knowledge_base_components.document.document_ops import (
    delete_document_impl,
    move_document_impl,
    reorder_documents_impl,
)
from modules.knowledge_base_components.document.offline_parse import (
    cleanup_offline_file,
    create_pending_document_impl,
    mark_parse_failed_impl,
    mark_parse_retry_impl,
    parse_document_offline_impl,
    queue_document_parse_impl,
    reserve_parse_retry_impl,
    save_upload_file_for_offline_parse,
)
from modules.knowledge_base_components.document.document_asset_service import has_reusable_document_assets
from modules.knowledge_base_components.repositories.knowledge_document_repository import (
    KnowledgeDocumentRepository,
)

class KnowledgeBaseModule:
    """知识库统一门面。"""

    async def enqueue_document_for_offline_parse(
        self,
        file: UploadFile,
        project_id: int,
        doc_type: str,
        db: Session,
        force: bool = False,
        user_id: Optional[int] = None,
    ) -> dict:
        """
        上传入队门面。

        同一项目和类型下只为新文件分配编号，强制重解析复用已有记录。
        """
        file_path, content_hash = await save_upload_file_for_offline_parse(file)
        repo = KnowledgeDocumentRepository(db)
        task_id = str(uuid4())
        try:
            project = repo.lock_project_upload(project_id=project_id)
            matches = repo.list_uploads_by_hash(
                project_id=project_id, doc_type=doc_type, content_hash=content_hash,
            )
            for existing in matches:
                if existing.parse_status in ("pending", "parsing") or (
                    not force and existing.parse_status == "success" and has_reusable_document_assets(existing.id, content_hash)
                ):
                    cleanup_offline_file(file_path)
                    repo.commit()
                    return {"document": existing, "duplicate": True}
            if matches:
                doc = matches[0]
                reserve_parse_retry_impl(doc, task_id, db)
            else:
                doc = create_pending_document_impl(
                    project=project,
                    filename=file.filename or "untitled",
                    doc_type=doc_type,
                    db=db,
                    content_hash=content_hash,
                    task_id=task_id,
                    user_id=user_id,
                )
            # 文档行已 flush 且被当前事务锁定，Worker 必须在认领时等到提交。
            task = queue_document_parse_impl(
                doc_id=doc.id, file_path=file_path, force=force, user_id=user_id, task_id=task_id,
            )
        except Exception:
            repo.rollback()
            cleanup_offline_file(file_path)
            raise

        # 发布已成功，原件归 Worker。即使提交回执或 HTTP 响应丢失也不能删除它。
        repo.commit()
        return {
            "document": doc,
            "duplicate": bool(matches),
            "requeued": bool(matches),
            "task_id": task.task_id,
            "queue_result": task.to_dict(),
        }

    def parse_document_offline(
        self,
        doc_id: int,
        file_path: str,
        db: Session,
        force: bool = False,
        user_id: Optional[int] = None,
        task_id: Optional[str] = None,
        retry_count: int = 0,
    ) -> dict:
        """离线解析门面，供 Celery 任务执行实际解析与索引。"""
        return parse_document_offline_impl(
            doc_id=doc_id,
            file_path=file_path,
            db=db,
            force=force,
            user_id=user_id,
            task_id=task_id,
            retry_count=retry_count,
        )

    def mark_document_parse_retry(
        self,
        doc_id: int,
        retry_count: int,
        error: Exception,
        db: Session,
        task_id: Optional[str] = None,
    ) -> None:
        """记录重试中的失败信息，便于前端状态轮询。"""
        mark_parse_retry_impl(
            doc_id=doc_id,
            retry_count=retry_count,
            error=error,
            db=db,
            task_id=task_id,
        )

    def mark_document_parse_failed(
        self,
        doc_id: int,
        error: Exception,
        db: Session,
        task_id: Optional[str] = None,
        retry_count: Optional[int] = None,
    ) -> None:
        """记录最终失败状态，确保失败可见且可追踪。"""
        mark_parse_failed_impl(
            doc_id=doc_id,
            error=error,
            db=db,
            task_id=task_id,
            retry_count=retry_count,
        )

    def get_documents_list(
        self,
        db: Session,
        project_id: int,
        search_term: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ):
        """
        获取文档列表并支持联动搜索。

        搜索会覆盖：当前文档名、关联子文档名、关联父文档名。
        """
        repo = KnowledgeDocumentRepository(db)
        query = repo.list_project_documents_with_relation_search(
            project_id=project_id,
            search_term=search_term,
            start_date=start_date,
            end_date=end_date,
        )
        return query

    def update_relation(self, doc_id: int, source_doc_id: Optional[int], db: Session):
        """更新 test_case -> requirement-like 的关联关系。"""
        repo = KnowledgeDocumentRepository(db)
        doc = repo.get_by_id(doc_id)
        if not doc:
            return False, "Document not found"

        if doc.doc_type != "test_case":
            return False, "Only test_case documents can be linked"

        if source_doc_id is None or source_doc_id == -1:
            doc.source_doc_id = None
            repo.commit()
            return True, None

        source_doc = repo.get_by_id(int(source_doc_id))
        if not source_doc:
            return False, "Source document not found"

        if source_doc.project_id != doc.project_id:
            return False, "Source document must be in the same project"

        if source_doc.doc_type not in ["requirement", "product_requirement", "incomplete"]:
            return False, "Source document must be requirement-like"

        doc.source_doc_id = source_doc.id
        repo.commit()
        return True, None

    def clean_cross_project_associations(self, db: Session):
        """清理历史跨项目 source_doc_id 脏数据。"""
        repo = KnowledgeDocumentRepository(db)
        dirty_docs = repo.list_with_source_doc()

        cleaned_count = 0
        for doc in dirty_docs:
            source_doc = repo.get_by_id(int(doc.source_doc_id))
            if source_doc and source_doc.project_id != doc.project_id:
                doc.source_doc_id = None
                cleaned_count += 1

        repo.commit()
        return cleaned_count

    def get_relevant_context(
        self,
        query: str,
        project_id: int,
        limit: int = 5,
        db: Optional[Session] = None,
        user_id: Optional[int] = None,
        debug: bool = False,
        max_tokens: int = 1800,
        retrieval_options: Optional[dict] = None,
    ) -> str | dict:
        """
        语义召回服务。

        - debug=False：返回字符串上下文。
        - debug=True：返回包含检索治理调试信息的结构化结果。
        """
        return get_relevant_context_impl(
            query,
            project_id,
            limit,
            db,
            user_id,
            debug=debug,
            max_tokens=max_tokens,
            retrieval_options=retrieval_options,
        )

    def get_all_context(
        self,
        db: Session,
        project_id: int,
        user_id: Optional[int] = None,
        max_docs: Optional[int] = 50,
    ) -> str:
        """全量上下文门面。"""
        return get_all_context_impl(db, project_id, user_id, max_docs)

    def delete_document(self, doc_id: int, db: Session, *, project_id: int, user_id: int) -> list[int] | None:
        """删除文档门面。"""
        return delete_document_impl(doc_id, db, project_id=project_id, user_id=user_id)

    def move_document(
        self, project_id: int, doc_id: int, anchor_doc_id: int, position: str, db: Session
    ):
        """拖拽排序门面。"""
        return move_document_impl(project_id, doc_id, anchor_doc_id, position, db)

    def reorder_documents(self, project_id: int, ordered_ids: list[int], db: Session):
        """批量重排门面。"""
        return reorder_documents_impl(project_id, ordered_ids, db)

knowledge_base = KnowledgeBaseModule()
