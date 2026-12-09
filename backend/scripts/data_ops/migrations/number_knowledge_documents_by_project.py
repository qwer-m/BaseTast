"""升级已有 MySQL 知识库。更新服务时暂停上传，执行本模块后启动新版本。"""

from sqlalchemy import inspect, text


def migrate(engine) -> int:
    total = 0
    with engine.begin() as conn:
        columns = {column["name"]: column for column in inspect(conn).get_columns("projects")}
        counter = columns.get("last_knowledge_document_number")
        if counter is None:
            conn.exec_driver_sql("ALTER TABLE projects ADD last_knowledge_document_number INT NULL")
        if counter is None or counter["nullable"]:
            # NULL 标记尚未迁移的项目，编号及计数在同一事务中落库，重跑不会重排已完成的项目。
            projects = conn.exec_driver_sql(
                "SELECT id FROM projects WHERE last_knowledge_document_number IS NULL ORDER BY id FOR UPDATE"
            ).scalars().all()
            for project_id in projects:
                docs = conn.execute(text(
                    "SELECT id FROM knowledge_documents WHERE project_id = :project "
                    "ORDER BY created_at, id FOR UPDATE"
                ), {"project": project_id}).scalars().all()
                if docs:
                    conn.execute(text(
                        "UPDATE knowledge_documents SET project_specific_id = :number, display_order = :weight "
                        "WHERE id = :id"
                    ), [{"id": doc_id, "number": n, "weight": -n} for n, doc_id in enumerate(docs, 1)])
                conn.execute(text(
                    "UPDATE projects SET last_knowledge_document_number = :count WHERE id = :project"
                ), {"project": project_id, "count": len(docs)})
                total += len(docs)

    with engine.begin() as conn:
        if counter is None or counter["nullable"]:
            conn.exec_driver_sql("ALTER TABLE projects MODIFY last_knowledge_document_number INT NOT NULL DEFAULT 0")
        indexes = inspect(conn).get_indexes("knowledge_documents")
        if not any(idx["unique"] and idx["column_names"] == ["project_id", "project_specific_id"] for idx in indexes):
            conn.exec_driver_sql(
                "ALTER TABLE knowledge_documents ADD UNIQUE INDEX uq_knowledge_project_number "
                "(project_id, project_specific_id)"
            )
    return total


if __name__ == "__main__":
    from core.db.database import engine

    print(f"已按项目重新编号 {migrate(engine)} 份知识文档")
