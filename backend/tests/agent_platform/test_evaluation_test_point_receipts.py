"""用 Run #9 的冻结正文、两稿原句及独立人工复核验证回执读写。"""

import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

from core.db.model_defs import Project, TestPointComparisonReceipt as Receipt
from modules.agent_platform.evaluation_test_point_receipts import (
    ReceiptIntegrityError, read_comparison_receipt, save_comparison_receipt,
)
from modules.agent_platform.evaluation_test_points import PointComparisonMode
from modules.agent_platform.run_contract import input_payload_hash
from modules.agent_platform.sources import SourceSnapshot
from routers.orchestration.evaluation_test_point_routes import TestPointScope as Scope, _read_receipt, router


SCOPE = {"user_id": 1, "project_id": 9, "run_id": 9, "requirement_doc_id": 291}


@pytest.fixture
def storage(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'receipts.db'}")
    Receipt.__table__.create(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def audited_inputs():
    frozen = Path(__file__).parent / "fixtures" / "run9_round8_quality_inputs_real.json.gz"
    requirement = json.loads(gzip.decompress(frozen.read_bytes()))["requirement"]
    snapshot = SourceSnapshot(
        kind="knowledge_document", document_id=291, filename="机构管理｜分销机构体系产品需求文档.pdf",
        content_hash="908bfbc73df5e45b5574bfcc30c06e40b0bb89668a5bd5ec0d726d9c6f150f78",
        doc_type="requirement",
    )
    # 原表 TP-3 与 19 点中的 A5。此处记录人工对原稿的复核，写入隔离库验证存储。
    ai_title = ("开通一级分销机构免费，合作方案仅开放「一级分销」类型；每开通1个二级分销机构，"
                "按其固定1个门店充值¥10000.00，费用由一级分销机构承担。")
    manual_title = ("二级分销机构新建后，二级分销人员登录ta进行购卡，购卡时没有钱，"
                    "需由一级分销机构负责人进行冲豆，冲豆价值等于实际二级分销机构到账余额")
    assertion = {
        "manual_excerpt": "冲豆价值等于实际二级分销机构到账余额", "outcome": "missing",
        "ai_evidence": [{"ai_id": "A5", "excerpt": "费用由一级分销机构承担"}],
        "reason": "开通费用承担方已写明，余额不足时的冲豆与实收增量尚未核对。",
        "requirement_basis": "not_specified", "requirement_excerpt": "",
    }
    return {
        "requirement": requirement, "source_snapshot": snapshot, "comparison_version": "independent-manual-audit",
        "ai_points": [{"id": "A5", "title": ai_title}], "manual_points": [{"id": "TP-3", "title": manual_title}],
        "result": {"rows": [{"manual_id": "TP-3", "status": "missing", "assertions": [assertion]}],
                   "unreferenced_ai_ids": []},
    }


def test_concurrent_comparisons_keep_independent_frozen_receipts(storage, audited_inputs):
    def save_one():
        with Session(storage) as db:
            return save_comparison_receipt(db, **SCOPE, **audited_inputs)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: save_one(), range(3)))
    assert len(set(results)) == 3
    with Session(storage) as db:
        latest = read_comparison_receipt(db, **SCOPE)
        assert latest["receipt_id"] == str(max(map(int, results)))
        for receipt_id in results:
            record = read_comparison_receipt(db, **SCOPE, receipt_id=int(receipt_id))
            assert record["receipt_id"] == receipt_id
            assert record["comparison_version"] == audited_inputs["comparison_version"]
            assert record["source_snapshot"] == audited_inputs["source_snapshot"].to_dict()
            for key in ("requirement", "ai_points", "manual_points"):
                assert record[key] == audited_inputs[key]
            for key in ("rows", "unreferenced_ai_ids"):
                assert record[key] == audited_inputs["result"][key]
        for key in SCOPE:
            other = {**SCOPE, key: SCOPE[key] + 1}
            assert read_comparison_receipt(db, **other) is None
            assert read_comparison_receipt(db, **other, receipt_id=int(results[0])) is None


def test_damaged_receipt_is_distinct_from_missing(storage, audited_inputs):
    with Session(storage) as db:
        assert read_comparison_receipt(db, **SCOPE) is None
        receipt_id = save_comparison_receipt(db, **SCOPE, **audited_inputs)
        db.execute(update(Receipt).where(Receipt.id == int(receipt_id)).values(payload={}))
        db.commit()
        with pytest.raises(ReceiptIntegrityError, match="完整性校验失败"):
            read_comparison_receipt(db, **SCOPE, receipt_id=int(receipt_id))


def test_latest_and_numbered_receipts_are_isolated_by_mode(storage, audited_inputs):
    explicit = PointComparisonMode.REQUIREMENT_COVERAGE
    business = PointComparisonMode.BUSINESS_CLOSURE
    with Session(storage) as db:
        old_id = int(save_comparison_receipt(db, **SCOPE, **audited_inputs, mode=explicit))
        old = db.get(Receipt, old_id)
        legacy = {key: value for key, value in old.payload.items() if key != "mode"}
        legacy["schema_version"] = "test-point-comparison-v2"
        old.payload, old.payload_hash = legacy, input_payload_hash(legacy)
        db.commit()
        assert read_comparison_receipt(db, **SCOPE, mode=explicit)["mode"] == explicit
        assert read_comparison_receipt(db, **SCOPE, mode=business) is None
        business_id = save_comparison_receipt(db, **SCOPE, **audited_inputs, mode=business)
        assert read_comparison_receipt(db, **SCOPE, mode=business)["receipt_id"] == business_id
        assert read_comparison_receipt(db, **SCOPE, mode=explicit)["receipt_id"] == str(old_id)
        assert read_comparison_receipt(db, **SCOPE, mode=business, receipt_id=old_id) is None
        assert read_comparison_receipt(db, **SCOPE, mode=explicit, receipt_id=int(business_id)) is None


def test_history_checks_project_ownership_without_reloading_current_document(storage, audited_inputs):
    Project.__table__.create(storage)
    scope = Scope(project_id=9, requirement_doc_id=291, run_id=9)
    with Session(storage) as db:
        db.add(Project(id=9, user_id=1, name="CRM"))
        first = save_comparison_receipt(db, **SCOPE, **audited_inputs)
        assert _read_receipt(db, scope, 1)["receipt_id"] == first
        assert _read_receipt(db, scope, 1, int(first))["requirement"] == audited_inputs["requirement"]
        with pytest.raises(HTTPException) as rejected:
            _read_receipt(db, scope, 2, int(first))
        assert rejected.value.status_code == 404


def test_receipt_routes_require_authenticated_session():
    app = FastAPI()
    app.include_router(router)
    query = {key: value for key, value in SCOPE.items() if key != "user_id"}
    with TestClient(app) as client:
        for suffix in ("latest", "1"):
            assert client.get(f"/evaluation/test-points/receipts/{suffix}", params=query).status_code == 401
