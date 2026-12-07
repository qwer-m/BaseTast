"""按运行依赖删除生成历史，事务由调用方提交。"""

from sqlalchemy import MetaData, Table, delete, func, inspect, or_, select, update
from sqlalchemy.orm import Session

from core.db.model_defs import (
    AgentActionReceiptRecord, AgentApproval, AgentArtifactBlob, AgentContextRecord,
    AgentEvaluationRound, AgentGenerationNumber, AgentJournalBranch, AgentNodeRun,
    AgentRun, AgentRunDispatch, AgentRunEvent, AgentValidatedCallRecord,
    TestPointComparisonReceipt,
)
from .lifecycle import TERMINAL_RUN_STATUSES
from .sources import KNOWLEDGE_DOCUMENT_KIND, document_generation_scope, source_snapshot_columns


class RunDeletionConflict(ValueError):
    """仍有活动运行或保留的历史依赖目标运行。"""


def _dependent_runs(ids):
    return or_(
        AgentRun.parent_run_id.in_(ids),
        AgentRun.input_payload["source_run_id"].as_integer().in_(ids),
        AgentRun.id.in_(select(AgentEvaluationRound.run_id).where(AgentEvaluationRound.source_run_id.in_(ids))),
    )


def delete_knowledge_document_runs(db: Session, *, project_id: int, user_id: int, document_id: int) -> list[int]:
    """调用方持有项目锁。按来源身份找出生成、评测和续跑链。"""
    snapshots = source_snapshot_columns(AgentRun)
    source_kind = func.coalesce(*(item["kind"].as_string() for item in snapshots),
                                AgentRun.input_payload["requirement_source_kind"].as_string(), KNOWLEDGE_DOCUMENT_KIND)
    source_id = func.coalesce(*(item["document_id"].as_integer() for item in snapshots),
                              AgentRun.input_payload["requirement_doc_id"].as_integer())
    numbered = select(AgentGenerationNumber.run_id).where(
        AgentGenerationNumber.project_id == project_id,
        AgentGenerationNumber.source_key == document_generation_scope(KNOWLEDGE_DOCUMENT_KIND, document_id),
    )
    owned = select(AgentRun.id, AgentRun.status).where(AgentRun.project_id == project_id, AgentRun.user_id == user_id)
    rows = db.execute(owned.where(source_kind == KNOWLEDGE_DOCUMENT_KIND, or_(
        source_id == document_id, source_id.is_(None) & AgentRun.id.in_(numbered),
    )).order_by(AgentRun.id).with_for_update()).all()
    runs = dict(rows)
    pending = list(runs)
    while pending:
        dependants = dict(db.execute(owned.where(
            AgentRun.id.not_in(runs), _dependent_runs(pending),
        ).order_by(AgentRun.id).with_for_update()).all())
        runs.update(dependants)
        pending = list(dependants)

    if any(status not in TERMINAL_RUN_STATUSES for status in runs.values()):
        raise RunDeletionConflict("该需求仍有运行中或等待确认的任务，请先结束关联 Run 再删除文档。")
    ids = sorted(runs)
    if ids:
        delete_run_records(db, ids)
        # 产物块按项目和用户去重，同一作用域仍有运行时保留共享内容。
        if db.scalar(owned.with_only_columns(AgentRun.id).limit(1).with_for_update()) is None:
            db.execute(delete(AgentArtifactBlob).where(
                AgentArtifactBlob.project_id == project_id, AgentArtifactBlob.user_id == user_id,
            ))
    return ids


def delete_run_records(db: Session, ids: list[int]) -> None:
    """清理运行、直接产物和数据库依赖。调用方先锁定目标运行。"""
    if db.scalar(select(AgentRun.id).where(AgentRun.id.not_in(ids), _dependent_runs(ids)).limit(1).with_for_update()):
        raise RunDeletionConflict("仍有其他运行引用这些 Run，无法删除。")
    nodes = select(AgentNodeRun.id).where(AgentNodeRun.run_id.in_(ids))
    branches = list(db.scalars(select(AgentJournalBranch.id).where(
        AgentJournalBranch.owner_node_id.in_(nodes),
    ).with_for_update()))
    if branches and db.scalar(select(AgentJournalBranch.id).where(
        AgentJournalBranch.id.not_in(branches), AgentJournalBranch.parent_id.in_(branches),
    ).limit(1).with_for_update()):
        raise RunDeletionConflict("仍有其他运行的检查点引用这些 Run，无法删除。")

    for model in (AgentRunEvent, AgentApproval, AgentRunDispatch, TestPointComparisonReceipt,
                  AgentEvaluationRound, AgentGenerationNumber):
        db.execute(delete(model).where(model.run_id.in_(ids)))
    context_ids = list(db.scalars(select(AgentContextRecord.id).where(
        AgentContextRecord.origin_run_id.in_(ids),
    ).with_for_update()))
    if context_ids:
        db.execute(update(AgentContextRecord).where(
            AgentContextRecord.replaced_by_id.in_(context_ids),
        ).values(replaced_by_id=None))
        db.execute(delete(AgentContextRecord).where(AgentContextRecord.id.in_(context_ids)))
    if branches:
        for model in (AgentActionReceiptRecord, AgentValidatedCallRecord):
            db.execute(delete(model).where(model.branch_id.in_(branches)))
        db.execute(update(AgentJournalBranch).where(AgentJournalBranch.id.in_(branches)).values(parent_id=None))
        db.execute(delete(AgentJournalBranch).where(AgentJournalBranch.id.in_(branches)))
    db.execute(delete(AgentNodeRun).where(AgentNodeRun.run_id.in_(ids)))
    if inspect(db.connection()).has_table("agent_generation_numbers"):
        legacy = Table("agent_generation_numbers", MetaData(), autoload_with=db.connection())
        db.execute(delete(legacy).where(legacy.c.run_id.in_(ids)))
    db.execute(update(AgentRun).where(AgentRun.id.in_(ids)).values(parent_run_id=None))
    db.execute(delete(AgentRun).where(AgentRun.id.in_(ids)))
