"""Knowledge base document operations."""

from sqlalchemy.orm import Session

from core.cache_layer.chroma_client import chroma_client
from modules.agent_platform.run_deletion import delete_knowledge_document_runs
from modules.agent_platform.sources import SourceSnapshot
from modules.knowledge_base_components.document.document_asset_service import delete_document_assets
from modules.knowledge_base_components.document.document_index_service import delete_document_indexes
from modules.knowledge_base_components.repositories.knowledge_document_repository import (
    MARKDOWN_DOC_TYPE,
    KnowledgeDocumentRepository,
)

# Only these doc types are written to vector index.
INDEXABLE_DOC_TYPES = (
    "requirement",
    "product_requirement",
    "incomplete",
    MARKDOWN_DOC_TYPE,
)


def delete_document_impl(doc_id: int, db: Session, *, project_id: int, user_id: int) -> list[int] | None:
    """在同一个事务中删除文档及关联运行。"""
    repo = KnowledgeDocumentRepository(db)
    repo.lock_project_upload(project_id=project_id)
    doc = repo.get_by_id(doc_id, for_update=True)
    if doc is None or doc.project_id != project_id:
        return None

    doc_type = doc.doc_type
    run_ids = []
    if doc_type in SourceSnapshot.DOCUMENT_TYPES:
        run_ids = delete_knowledge_document_runs(db, project_id=project_id, user_id=user_id, document_id=doc_id)

    linked_docs = repo.list_linked_by_source(doc.id)
    for linked_doc in linked_docs:
        linked_doc.source_doc_id = None

    repo.delete(doc)
    repo.commit()
    delete_document_assets(doc_id)
    delete_document_indexes(doc_id, client=chroma_client)
    return run_ids


def move_document_impl(
    project_id: int,
    doc_id: int,
    anchor_doc_id: int,
    position: str,
    db: Session,
):
    """Move a document around an anchor by display order."""
    repo = KnowledgeDocumentRepository(db)
    target_doc = repo.get_project_doc(project_id=project_id, doc_id=doc_id)
    anchor_doc = repo.get_project_doc(project_id=project_id, doc_id=anchor_doc_id)

    if not target_doc or not anchor_doc:
        return False

    if target_doc.id == anchor_doc.id:
        return True

    new_order = 0.0

    if position == "before":
        upper_neighbor = repo.get_upper_neighbor(
            project_id=project_id,
            anchor_display_order=float(anchor_doc.display_order),
        )

        if upper_neighbor:
            new_order = (anchor_doc.display_order + upper_neighbor.display_order) / 2.0
        else:
            new_order = anchor_doc.display_order + 10.0
    else:
        lower_neighbor = repo.get_lower_neighbor(
            project_id=project_id,
            anchor_display_order=float(anchor_doc.display_order),
        )

        if lower_neighbor:
            new_order = (anchor_doc.display_order + lower_neighbor.display_order) / 2.0
        else:
            new_order = anchor_doc.display_order - 10.0

    target_doc.display_order = new_order
    repo.commit()
    return True


def reorder_documents_impl(project_id: int, ordered_ids: list[int], db: Session):
    """Reorder documents in batch using existing order slots."""
    if not ordered_ids:
        return True

    repo = KnowledgeDocumentRepository(db)
    docs = repo.list_project_docs_by_ids(project_id=project_id, doc_ids=ordered_ids)

    if not docs:
        return True

    doc_map = {doc.id: doc for doc in docs}
    current_orders = sorted([doc.display_order for doc in docs], reverse=True)

    for i in range(1, len(current_orders)):
        if current_orders[i] >= current_orders[i - 1]:
            current_orders[i] = current_orders[i - 1] - 1.0

    for i, doc_id in enumerate(ordered_ids):
        if doc_id in doc_map:
            doc_map[doc_id].display_order = current_orders[i]

    repo.commit()
    return True
