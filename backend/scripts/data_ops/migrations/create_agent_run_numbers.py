"""安装工作台需求和新编号表。只有指定旧运行上界并确认后才清除历史。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.orm import Session

from core.db.database import SessionLocal
from core.db.model_defs import (
    AgentArtifactBlob,
    AgentEvaluationRound, AgentGenerationDocument, AgentGenerationNumber, AgentJournalBranch,
    AgentNodeRun, AgentRun, AgentWorkflowDefinition, Project,
)
from modules.agent_platform.lifecycle import ACTIVE_RUN_STATUSES
from modules.agent_platform.run_deletion import delete_run_records


WORKFLOWS = ("test_generation", "test_case_evaluation")


def clear_legacy_runs(db: Session, through_run_id: int, *, apply: bool) -> None:
    """按显式上界清除旧任务。排除仍在执行和已在新规则下编号的任务。"""
    run_query = select(AgentRun.id, AgentRun.project_id, AgentRun.status).join(
        AgentWorkflowDefinition, AgentWorkflowDefinition.id == AgentRun.workflow_definition_id,
    ).where(AgentWorkflowDefinition.workflow_key.in_(WORKFLOWS), AgentRun.id <= through_run_id)
    projects = sorted(set(db.scalars(run_query.with_only_columns(AgentRun.project_id))))
    if projects and apply:
        list(db.scalars(select(Project.id).where(Project.id.in_(projects)).order_by(Project.id).with_for_update()))
    rows = db.execute(run_query.with_for_update() if apply else run_query).all()
    ids = [row.id for row in rows]
    print(f"旧运行范围：{len(ids)} 条，上界 {through_run_id}")
    if not ids:
        return
    if any(row.status in ACTIVE_RUN_STATUSES for row in rows):
        raise RuntimeError("有旧任务正在运行或等待确认，请先结束该任务")
    if db.scalar(select(AgentGenerationNumber.run_id).where(AgentGenerationNumber.run_id.in_(ids)).limit(1)):
        raise RuntimeError("指定范围内有新规则下的生成编号")
    if db.scalar(select(AgentRun.id).where(
            AgentRun.id.not_in(ids), AgentRun.parent_run_id.in_(ids)).limit(1)):
        raise RuntimeError("仍有保留运行引用旧运行，无法单独清除")
    if db.scalar(select(AgentEvaluationRound.run_id).where(
            AgentEvaluationRound.run_id.not_in(ids), AgentEvaluationRound.source_run_id.in_(ids)).limit(1)):
        raise RuntimeError("仍有保留评测引用旧生成稿，无法单独清除")
    nodes = select(AgentNodeRun.id).where(AgentNodeRun.run_id.in_(ids))
    branches = list(db.scalars(select(AgentJournalBranch.id).where(AgentJournalBranch.owner_node_id.in_(nodes))))
    if branches and db.scalar(select(AgentJournalBranch.id).where(
            AgentJournalBranch.id.not_in(branches), AgentJournalBranch.parent_id.in_(branches)).limit(1)):
        raise RuntimeError("仍有保留检查点引用旧运行，无法单独清除")
    if not apply:
        return

    delete_run_records(db, ids)
    if db.scalar(select(func.count()).select_from(AgentRun)) == 0:
        deleted = db.execute(delete(AgentArtifactBlob)).rowcount
        print(f"已清除旧运行产物块 {deleted} 个")
    db.commit()
    print(f"已清除旧运行 {len(ids)} 条及其关联用例、评测、检查点和校对回执")


def migrate(*, apply: bool, through_run_id: int | None) -> None:
    with SessionLocal() as db:
        models = (AgentGenerationDocument, AgentGenerationNumber, AgentEvaluationRound)
        for model in models:
            if apply:
                model.__table__.create(bind=db.bind, checkfirst=True)
            else:
                exists = inspect(db.bind).has_table(model.__tablename__)
                print(f"{model.__tablename__} {'已存在' if exists else '待创建'}")
        schema = inspect(db.bind)
        table = AgentGenerationDocument.__tablename__
        if schema.has_table(table) and "current_slot" not in {column["name"] for column in schema.get_columns(table)}:
            print("工作台需求表待升级为可保留活动引用")
            if apply:
                with db.bind.begin() as connection:
                    connection.execute(text(
                        "ALTER TABLE agent_generation_documents ADD current_slot INT NULL DEFAULT 1, "
                        "DROP INDEX uq_agent_generation_current_document, "
                        "ADD UNIQUE INDEX uq_agent_generation_current_document (project_id, user_id, current_slot)"
                    ))
        if through_run_id is not None:
            clear_legacy_runs(db, through_run_id, apply=apply)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--clear-legacy-through-run-id", type=int, metavar="ID")
    args = parser.parse_args()
    if args.clear_legacy_through_run_id is not None and args.clear_legacy_through_run_id < 1:
        parser.error("旧运行上界必须是正整数")
    migrate(apply=args.apply, through_run_id=args.clear_legacy_through_run_id)
