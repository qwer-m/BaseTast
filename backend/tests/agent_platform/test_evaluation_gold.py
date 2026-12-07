import json
from copy import deepcopy
from pathlib import Path

import pytest

from modules.agent_platform.evaluation_gold import build_gold_coverage, gold_hash, normalize_gold


@pytest.fixture
def archived_reading():
    # 从已有的两次真实评测选取同一需求的两个操作路径，仅用于验证计算与见证定位。
    path = Path(__file__).with_name("fixtures") / "run92_run93_assertion_evidence_real.json"
    good, partial = json.loads(path.read_text(encoding="utf-8"))
    source_steps = good["generated_cases"][0]["steps"]
    point = {"id": "5.6", "title": good["group"]["point"], "scenarios": [
        {"id": "end", "title": source_steps[2]["action"], "objectives": ["可结束结果查看"]},
        {"id": "next", "title": source_steps[1]["action"], "objectives": [source_steps[1]["expected"]]},
    ]}
    generated = partial["generated_cases"]
    end_case = generated[1]
    end = {"scenario_id": "end", "status": "FULLY_COVERED", "gaps": [],
           "reason": end_case["steps"][1]["action"], "evidence": [
               {"objective": 1, "case_id": end_case["case_id"], "step": 2,
                "source_excerpt": end_case["steps"][1]["expected"]}]}
    missing = {"scenario_id": "next", "status": "NOT_COVERED", "reason": partial["group"]["reason"],
               "gaps": [partial["group"]["assertion"]["fault"]], "evidence": []}
    return {"version": "5.6", "points": [point]}, [end, missing], generated, {row["case_id"] for row in generated}


def test_real_one_of_two_scenarios(archived_reading):
    stats = build_gold_coverage(*archived_reading)
    assert stats["metrics"]["scenario_coverage"] == {"numerator": 1, "denominator": 2, "rate": 0.5}
    assert stats["metrics"]["point_hit"]["rate"] == 1
    assert stats["metrics"]["full_point_coverage"]["rate"] == 0
    assert stats["scenarios"][1]["gaps"]


def test_missing_gold_and_all_excluded(archived_reading):
    baseline, _, generated, ids = archived_reading
    assert build_gold_coverage(None, [], generated, ids)["metrics"]["scenario_coverage"]["rate"] is None
    for scenario in baseline["points"][0]["scenarios"]:
        scenario.update(applicable=False, exclusion_reason="本次只验收同句历史最高分")
    summary = build_gold_coverage(baseline, [], generated, ids)
    assert summary["metrics"]["point_hit"]["denominator"] == 0
    assert summary["metrics"]["scenario_coverage"]["rate"] is None
    assert {row["status"] for row in summary["scenarios"]} == {"NOT_APPLICABLE"}


def test_partial_receipts_never_complete_the_score(archived_reading):
    baseline, receipts, generated, ids = archived_reading
    with pytest.raises(ValueError, match="遗漏"):
        build_gold_coverage(baseline, receipts[:1], generated, ids)
    stats = build_gold_coverage(baseline, receipts[:1], generated, ids, allow_incomplete=True)
    assert (stats["completed"], stats["total"]) == (1, 2)
    assert stats["scenarios"][1]["status"] == "INCOMPLETE"
    assert stats["metrics"]["scenario_coverage"]["rate"] is None


def test_invalid_case_loses_coverage_with_scope_retained(archived_reading):
    baseline, receipts, generated, _ = archived_reading
    stats = build_gold_coverage(baseline, receipts, generated, set())
    assert stats["metrics"]["scenario_coverage"] == {"numerator": 0, "denominator": 2, "rate": 0.0}
    assert stats["scenarios"][0]["status"] == "NOT_COVERED"
    assert stats["scenarios"][0]["gaps"]


def test_unknown_step_or_wrong_excerpt_rejected(archived_reading):
    baseline, receipts, generated, ids = archived_reading
    witness = receipts[0]["evidence"][0]
    witness["source_excerpt"] = generated[0]["steps"][0]["expected"]
    with pytest.raises(ValueError, match="摘录"):
        build_gold_coverage(baseline, receipts, generated, ids)
    witness["case_id"] = "H15"
    with pytest.raises(ValueError, match="不存在"):
        build_gold_coverage(baseline, receipts, generated, ids)


def test_duplicate_baseline_scope_governance_and_version(archived_reading):
    baseline, _, _, _ = archived_reading
    assert gold_hash(normalize_gold(baseline)) == gold_hash(baseline)
    assert gold_hash({**baseline, "version": "修订"}) != gold_hash(baseline)
    renamed = deepcopy(baseline)
    renamed["points"][0]["scenarios"][0]["title"] = "退出查看"
    assert gold_hash(renamed) != gold_hash(baseline)
    rows = baseline["points"][0]["scenarios"]
    rows.append({**rows[0], "id": "finish"})
    with pytest.raises(ValueError, match="相同"):
        normalize_gold(baseline)
    rows[-1]["applicable"] = False
    with pytest.raises(ValueError, match="依据"):
        normalize_gold(baseline)


def test_run9_historical_report_is_addressed_by_source_and_round():
    from fastapi import HTTPException
    from sqlalchemy import text

    from core.db.database import SessionLocal
    from core.db.model_defs import AgentEvaluationRound, AgentRun, User
    from routers.orchestration.evaluation_execute_routes import get_evaluation_source

    with SessionLocal(autoflush=False) as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        origin = db.get(AgentRun, 9)
        archived = db.get(AgentEvaluationRound, 19)
        if (origin is None or archived is None or archived.source_run_id != 9 or archived.round != 8
                or origin.input_payload.get("requirement_doc_id") != 291):
            pytest.skip("本库没有此项集成测试使用的原第八轮历史快照")
        scope = dict(db=db, current_user=db.get(User, origin.user_id), project_id=origin.project_id,
                     generation_number=origin.generation_number, requirement_doc_id=291)
        historical = get_evaluation_source(**scope, evaluation_round=8)["source"]
        assert historical["evaluation"]["evaluation_run_id"] == archived.run_id
        assert historical["evaluation"]["evaluation_round"] == 8
        assert historical["evaluation"]["independent_gold"] is None
        failure = get_evaluation_source(**scope, evaluation_round=4)["source"]
        historical_status = next(row for row in failure["evaluation_rounds"] if row["round"] == 4)
        assert failure["evaluation"] is None
        assert historical_status["report_status"] == "incomplete"
        assert "版本不一致" in historical_status["error"]
        # 原始第4轮在进入首个节点前失败，数据库没有业务阶段和批次完成数。
        assert historical_status["stage"] is None and historical_status["completed_batches"] is None
        with pytest.raises(HTTPException) as error:
            get_evaluation_source(**scope, evaluation_round=-1)
        assert error.value.status_code == 404


def test_run9_round11_unbound_gold_and_invalid_explicit_gold():
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy import text

    from core.db.database import SessionLocal
    from core.db.model_defs import AgentEvaluationRound, AgentRun, User
    from routers.orchestration.evaluation_execute_routes import evaluate_test_cases, get_evaluation_source

    with SessionLocal(autoflush=False) as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        archived = db.get(AgentEvaluationRound, 22)
        origin = db.get(AgentRun, 9)
        if archived is None or archived.source_run_id != 9 or archived.round != 11 or origin is None:
            pytest.skip("本库没有生成 Run #9 第 11 轮的真实归档")
        document_id = origin.input_payload["requirement_doc_id"]
        scope = dict(project_id=origin.project_id, requirement_doc_id=document_id,
                     current_user=db.get(User, origin.user_id), db=db)
        source = get_evaluation_source(**scope, generation_number=9, evaluation_round=11)["source"]
        report = source["evaluation"]
        benchmark = report["evaluation"]["benchmark"]
        assert report["independent_gold"] is None
        assert benchmark["completion"]["numerator"] == benchmark["completion"]["denominator"] == 50
        assert benchmark["gold"]["status"] == "unavailable"
        assert benchmark["gold"]["scenarios"] == []
        assert benchmark["gold"]["metrics"]["scenario_coverage"]["rate"] is None

        with pytest.raises(HTTPException, match="已提供基准") as error:
            asyncio.run(evaluate_test_cases(**scope, reference_content="", baseline_groups="[]", independent_gold="null",
                                           disable_result_cache=False, run_id=origin.id, file=None))
        assert error.value.status_code == 422
