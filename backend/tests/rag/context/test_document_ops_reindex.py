from modules.knowledge_base_components.document import document_ops
from modules.knowledge_base_components.document.document_index_service import (
    _clean_content_text,
)


def test_index_content_cleanup_removes_invisible_controls_but_preserves_layout() -> None:
    content = "模块标题\x01\n字段\t说明\x7f"

    assert _clean_content_text(content) == "模块标题 \n字段\t说明 "


def test_delete_document_uses_document_id_and_source_type(monkeypatch, tmp_path):
    from gzip import decompress
    from json import loads
    from pathlib import Path
    from secrets import token_urlsafe

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from core.authn.auth import get_password_hash
    from core.cache_layer.chroma_client import ChromaClient
    from core.db.model_defs import AgentGenerationNumber, AgentRun, AgentWorkflowDefinition, Base, KnowledgeDocument, Project, User
    from modules.agent_platform.sources import GENERATION_DOCUMENT_KIND, KNOWLEDGE_DOCUMENT_KIND, SourceSnapshot
    from routers.system.common import delete_knowledge

    fixture = Path(__file__).parents[2] / "agent_platform/fixtures/run77_task_requirement_source_real.json.gz"
    recording = loads(decompress(fixture.read_bytes()))["data"]
    real_run = next(row for row in recording["runs"] if row["id"] == recording["current_run_id"])
    assets = tmp_path / "assets"
    monkeypatch.setenv("DOCUMENT_ASSET_DIR", str(assets))
    monkeypatch.setattr(document_ops, "chroma_client", ChromaClient(str(tmp_path / "chroma")))
    engine = create_engine("sqlite+pysqlite:///:memory:")
    engine.dialect.type_compiler_instance.visit_LONGTEXT = lambda _value, **_kwargs: "TEXT"
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.connection().exec_driver_sql("PRAGMA foreign_keys = ON")
        owner = User(id=real_run["user_id"], username="运行删除验收", hashed_password=get_password_hash(token_urlsafe(32)))
        db.add(owner)
        db.flush()
        project = Project(id=real_run["project_id"], user_id=owner.id, name="需求删除验收")
        db.add(project)
        db.flush()
        workflow = AgentWorkflowDefinition(project_id=project.id, user_id=owner.id,
                                           workflow_key="test_generation", name="测试用例生成", definition={})
        source = KnowledgeDocument(**recording["document"])
        db.add_all([workflow, source])
        db.flush()
        assert source.id != source.project_specific_id
        for ident in (source.id, source.project_specific_id):
            path = assets / str(ident) / "document.txt"
            path.parent.mkdir(parents=True)
            path.write_text(source.content, encoding="utf-8")
        runs = {}
        for kind in (KNOWLEDGE_DOCUMENT_KIND, GENERATION_DOCUMENT_KIND):
            snapshot = SourceSnapshot.from_document(source, kind=kind)
            run = AgentRun(project_id=project.id, user_id=owner.id, workflow_definition_id=workflow.id,
                           status="success", input_payload={**real_run["input_payload"], "requirement_source_kind": kind},
                           run_context={"artifacts": {"requirement_source": snapshot.to_dict()}})
            db.add(run)
            db.flush()
            runs[kind] = run.id
            db.add(AgentGenerationNumber(project_id=project.id, run_id=run.id, source_key=snapshot.generation_scope, number=1))
        db.commit()

        document_id, display_id = source.id, source.project_specific_id
        assert delete_knowledge(document_id, db=db, current_user=owner) == {
            "success": True, "deleted_run_ids": [runs[KNOWLEDGE_DOCUMENT_KIND]],
        }
        assert not (assets / str(document_id)).exists()
        assert (assets / str(display_id) / "document.txt").exists()
        assert db.get(KnowledgeDocument, document_id) is None
        assert list(db.scalars(select(AgentGenerationNumber.run_id))) == [runs[GENERATION_DOCUMENT_KIND]]
    engine.dispose()

