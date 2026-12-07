from types import SimpleNamespace

from modules.knowledge_base_components.document import document_ops
from modules.knowledge_base_components.document.document_index_service import (
    _clean_content_text,
)


class _FakeQuery:
    def __init__(self, doc):
        self._doc = doc

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return self._doc


def test_index_content_cleanup_removes_invisible_controls_but_preserves_layout() -> None:
    content = "模块标题\x01\n字段\t说明\x7f"

    assert _clean_content_text(content) == "模块标题 \n字段\t说明 "


class _FakeDB:
    def __init__(self, doc):
        self._doc = doc
        self.commit_count = 0

    def query(self, model):
        return _FakeQuery(self._doc)

    def commit(self):
        self.commit_count += 1

    def refresh(self, doc):
        return None


class _FakeModule:
    def __init__(self):
        self.reindex_calls = []

    def calculate_hash(self, content: str) -> str:
        return f"hash::{content}"

    def reindex_project_specific_ids(self, doc_type, project_id, db):
        self.reindex_calls.append((doc_type, project_id))


class _FakeChroma:
    def __init__(self):
        self.delete_calls = []
        self.add_calls = []

    def delete_document(self, doc_id, *, raise_on_error=False):
        self.delete_calls.append(str(doc_id))

    def add_document(self, **kwargs):
        self.add_calls.append(kwargs)


def _build_doc():
    return SimpleNamespace(
        id=12,
        project_specific_id=3,
        project_id=7,
        filename="old.md",
        content="old content",
        content_hash="old_hash",
        doc_type="requirement",
        user_id=101,
        summary=None,
    )


def test_update_short_document_clears_old_summary_and_reindexes_raw(monkeypatch):
    doc = _build_doc()
    doc.summary = "old summary"
    db = _FakeDB(doc)
    module = _FakeModule()
    fake_chroma = _FakeChroma()
    monkeypatch.setattr(document_ops, "chroma_client", fake_chroma)

    result = document_ops.update_document_impl(
        module=module,
        doc_id=12,
        filename="new.md",
        content="updated content",
        doc_type="requirement",
        db=db,
    )

    assert result is doc
    assert fake_chroma.delete_calls == ["12", "12_summary"]
    assert len(fake_chroma.add_calls) == 1
    assert doc.summary is None

    raw_call = fake_chroma.add_calls[0]

    assert raw_call["doc_id"] == "12"
    assert raw_call["chunks"]
    assert "updated content" in "".join(item["chunk_text"] for item in raw_call["chunks"])
    assert raw_call["metadata"]["doc_id"] == 12
    assert raw_call["metadata"]["is_summary"] is False
    assert raw_call["metadata"]["user_id"] == 101


def test_add_document_covers_same_identity_instead_of_creating_duplicate(monkeypatch):
    existing = _build_doc()
    existing.filename = "requirement.pdf"
    db = _FakeDB(existing)
    module = _FakeModule()
    fake_chroma = _FakeChroma()

    class _CoverRepo:
        def __init__(self, db):
            self.db = db
            self.added = db.added

        def find_latest_by_identity(self, **kwargs):
            assert kwargs == {
                "project_id": 7,
                "user_id": 101,
                "doc_type": "requirement",
                "filename": "requirement.pdf",
            }
            return self.db._doc

        def get_by_id(self, doc_id):
            return self.db._doc if doc_id == self.db._doc.id else None

        def commit(self):
            self.db.commit()

        def refresh(self, doc):
            self.db.refresh(doc)

        def add(self, doc):
            self.added.append(doc)

    db.added = []
    monkeypatch.setattr(document_ops, "KnowledgeDocumentRepository", _CoverRepo)
    monkeypatch.setattr(document_ops, "chroma_client", fake_chroma)

    result = document_ops.add_document_impl(
        module=module,
        filename="requirement.pdf",
        content="replacement content",
        doc_type="requirement",
        project_id=7,
        db=db,
        user_id=101,
    )

    assert result is existing
    assert db.added == []
    assert existing.id == 12
    assert existing.content == "replacement content"
    assert existing.content_hash == "hash::replacement content"
    assert fake_chroma.delete_calls == ["12", "12_summary"]
    assert fake_chroma.add_calls[0]["metadata"]["filename"] == "requirement.pdf"
    assert fake_chroma.add_calls[0]["metadata"]["doc_id"] == 12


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

