"""用真实归档 PDF 验证正文、侧栏和原始版式坐标。"""

import json

import pypdf
import pytest

from modules.agent_platform.generation_evidence import (
    build_evidence_catalog, inspect_generation_source, quote_presentation,
)
from modules.agent_platform.sources import SourceSnapshot
from modules.knowledge_base_components.document.document_asset_service import (
    document_page_text,
    load_document_manifest,
    prepare_document_assets,
    resolve_document_asset_dir,
)


def test_exported_comments_do_not_interrupt_body_quotes(tmp_path, monkeypatch):
    document_id = 291
    try:
        manifest = load_document_manifest(document_id)
    except FileNotFoundError:
        pytest.skip("本地没有真实 Run #94 的归档 PDF")
    original = resolve_document_asset_dir() / str(document_id) / manifest["source_path"]
    source = {"document_id": document_id, "kind": "knowledge_document", "content_hash": manifest["source_sha256"]}
    catalog = build_evidence_catalog(source, "")
    pages = {item["page_number"]: item for item in catalog["items"] if item["kind"] == "text"}
    assert [number for number, item in pages.items() if item.get("layout_sidebars")] == [2, 3, 4]
    second = pages[2]
    assert second["evidence_id"] == "EV-0003"
    body = quote_presentation(second["text"])
    assert "所属一级" in body
    assert "⻔店新增流程产生" in body
    assert "列表右上⻆" in quote_presentation(second["layout_sidebars"][0]["text"])

    for number, item in pages.items():
        raw = document_page_text(document_id, number)
        if not item.get("source_spans"):
            assert item["text"] == raw
            continue
        represented = []
        for region in [item, *item.get("layout_sidebars", [])]:
            for part in region["source_spans"]:
                source_span, text_span = part["source_span"], part["text_span"]
                positions = range(source_span["start"], source_span["end"])
                assert raw[positions.start:positions.stop] == region["text"][text_span["start"]:text_span["end"]]
                represented.extend(positions)
        assert len(represented) == len(set(represented))
        assert {index for index, char in enumerate(raw) if not char.isspace()} <= set(represented)

    monkeypatch.setenv("DOCUMENT_ASSET_DIR", str(tmp_path))
    reconstructed = prepare_document_assets(
        document_id=document_id, source_path=str(original), original_filename=manifest["original_filename"],
    )["manifest"]
    for old, new in zip(manifest["pages"], reconstructed["pages"], strict=True):
        for key in ("text_sha256", "image_sha256", "blocks", "marks"):
            assert old[key] == new[key]
    # 从真实副本删除派生几何，验证旧版清单能从同一源 PDF 安全得到相同投影。
    fresh = build_evidence_catalog(source, "")
    for page in reconstructed["pages"]:
        page.pop("reading_sidebars")
    (tmp_path / str(document_id) / "manifest.json").write_text(
        json.dumps(reconstructed, ensure_ascii=False), encoding="utf-8",
    )
    assert build_evidence_catalog(source, "") == fresh == catalog


def test_archived_renewal_pdf_keeps_table_columns_aligned_and_warns_about_image_pages(tmp_path, monkeypatch):
    document_id = 277
    try:
        manifest = load_document_manifest(document_id)
    except FileNotFoundError:
        pytest.skip("本地没有真实门店续费需求 PDF")
    original = resolve_document_asset_dir() / str(document_id) / manifest["source_path"]
    snapshot = SourceSnapshot(kind="knowledge_document", document_id=document_id,
                              content_hash=manifest["source_sha256"], filename=manifest["original_filename"])
    catalog = build_evidence_catalog(snapshot.to_dict(), "")
    pages = {item["page_number"]: item for item in catalog["items"] if item["kind"] == "text"}
    second = pages[2]
    assert second["table_ids"] == ["P0002-GRID0001"]
    row = next(line for line in second["text"].splitlines() if "\t" in line)
    cells = [quote_presentation(cell) for cell in row.split("\t")]
    assert len(cells) == 5
    assert cells[0] == "独家到期降级"
    assert cells[2:] == ["降级后按单店标准", "到期次日起2年", "降级后按单店批量续约"]
    assert 8 not in pages and "第 8 页" in catalog["warnings"][0]

    monkeypatch.setenv("DOCUMENT_ASSET_DIR", str(tmp_path))
    unavailable = inspect_generation_source(snapshot)
    assert unavailable["ready"] is False and "缺少原始页面资产" in unavailable["error"]

    # 从归档 PDF 取真实的无文字层页面，单独归档检查整份没有正文时的准入。
    excerpt = tmp_path / original.name
    writer = pypdf.PdfWriter()
    writer.add_page(pypdf.PdfReader(original).pages[7])
    writer.write(excerpt)
    image_manifest = prepare_document_assets(
        document_id=document_id, source_path=str(excerpt), original_filename=manifest["original_filename"],
    )["manifest"]
    unavailable = inspect_generation_source(SourceSnapshot(
        kind="knowledge_document", document_id=document_id, content_hash=image_manifest["source_sha256"],
        filename=manifest["original_filename"],
    ))
    assert unavailable["ready"] is False and "没有可提取的需求文字" in unavailable["error"]
