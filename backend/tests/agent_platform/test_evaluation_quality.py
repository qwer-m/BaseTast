"""用 Run #9 第八轮的原文片段和真实用例，对指标公式做可控的重复、缺证和分级变形测试。"""

from copy import deepcopy
import gzip
import json
from pathlib import Path

import pytest
from jsonschema import ValidationError

from modules.agent_platform.evaluation_quality import (
    SCORING_CONFIG, _score_expression, _score_priority, build_quality, prepare_targets, validate_quality_batch, validate_targets,
)


@pytest.fixture
def original():
    path = Path(__file__).with_name("fixtures") / "run9_round8_quality_inputs_real.json.gz"
    return json.loads(gzip.decompress(path.read_bytes()))


QUOTES = {
    1: "按钮位于机构列表", 4: "开通一级分销机构免费", 5: "H5也同步有", 6: "审批记得二次确认",
    18: "按其固定1个⻔店充值", 25: "走现有的审批流程", 33: "未填写的卡种", 34: "成本价由关联机构价格计算且不可手改",
    36: "等于系统成本价三倍时允许生效", 37: "超过系统成本价三倍时不能生效",
}


def annotated(original, numbers):
    by_id = {r["case_id"]: r for r in original["generated_cases"]}
    cases, rows = [], []
    for number in numbers:
        case = by_id[f"TC-{number:04d}"]
        cases.append(deepcopy(case))
        rows.append({
            "case_id": case["case_id"], "validity": "VALID", "reason_code": "SUPPORTED",
            "requirement_excerpt": QUOTES[number], "case_excerpt": case["title"], "reason": QUOTES[number],
            "targets": [{"step": i, "goal": s["expected"]} for i, s in enumerate(case["steps"], 1)],
            "expression": {"levels": [3, 3, 3, 3, 3], "defects": [], "reason": "操作和断言均可定位"},
            "priority": {"acceptable": [case["priority"]], "reason": "测试公式采用原始用例这一分级作为已知对照"},
        })
    inputs = {**original, "generated_cases": cases}
    review = {"cases": rows, "reviewed_case_ids": [row["case_id"] for row in rows], "equivalences": [], "unresolved": []}
    return inputs, review


def test_six_independent_cases_and_four_exact_copies(original):
    inputs, review = annotated(original, [1, 4, 5, 6, 18, 25])
    # 复制真实业务内容，仅更换编号以构造题定的十条测试集合。
    for index in range(4):
        source, receipt = inputs["generated_cases"][index], review["cases"][index]
        new_id = source["case_id"] + "-copy"
        inputs["generated_cases"].append({**source, "case_id": new_id})
        review["cases"].append({**receipt, "case_id": new_id})
        review["reviewed_case_ids"].append(new_id)
        for step, atom in enumerate(receipt["targets"], 1):
            review["equivalences"].append({"targets": [f"{source['case_id']}@{step}", f"{new_id}@{step}"],
                                            "reason": atom["goal"]})
    scored = build_quality(review, inputs)
    metrics = scored["metrics"]
    assert metrics["validity_rate"]["value"] == 1
    assert metrics["case_redundancy_rate"]["value"] == .4
    assert metrics["unique_validity_rate"]["value"] == .6
    removed = [r for r in scored["cases"] if r["redundancy_status"] == "REDUNDANT"]
    assert len(removed) == 4
    assert all(set(r["retained_by"]) <= set(scored["retained_case_ids"]) for r in removed)


def test_real_h5_skip_can_have_independent_value(original):
    inputs, review = annotated(original, [5, 6])
    row = build_quality(review, inputs)["cases"][0]
    assert (row["human_review_status"], row["validity_status"], row["redundancy_status"]) == ("SKIPPED", "VALID", "UNIQUE")


def test_skipped_case_can_be_removable(original):
    inputs, review = annotated(original, [5])
    case = inputs["generated_cases"][0]
    kept = {**case, "case_id": case["case_id"] + "-copy"}
    inputs["generated_cases"].insert(0, kept)
    manual = json.loads(inputs["reference_content"])
    for m in manual["manual_cases"]:
        if m["ref"] == "H5":
            m["source_case_ids"] = [case["case_id"]]
    inputs["reference_content"] = json.dumps(manual)
    review["cases"].insert(0, {**review["cases"][0], "case_id": kept["case_id"]})
    review["reviewed_case_ids"].append(kept["case_id"])
    for index in range(1, len(case["steps"]) + 1):
        review["equivalences"].append({"targets": [f"{case['case_id']}@{index}", f"{kept['case_id']}@{index}"],
                                       "reason": "相同原始步骤及断言"})
    row = build_quality(review, inputs)["cases"][1]
    assert (row["human_review_status"], row["validity_status"], row["redundancy_status"]) == ("SKIPPED", "VALID", "REDUNDANT")


def test_store_attribution_overlap_preserves_charge_and_approval(original):
    inputs, review = annotated(original, [18, 25])
    review["equivalences"] = [{"targets": ["TC-0018@2", "TC-0025@2"], "reason": "开通结果均核对二级机构只有一家直属门店"}]
    scored = build_quality(review, inputs)
    assert scored["metrics"]["case_redundancy_rate"]["value"] == 0
    assert scored["metrics"]["atomic_redundancy_rate"]["value"] == .25
    assert [r["redundancy_status"] for r in scored["cases"]] == ["PARTIALLY_REDUNDANT"] * 2


def test_price_thresholds_and_unmatched_cases_keep_independent_value(original):
    inputs, review = annotated(original, [33, 36, 37])
    inputs["reference_content"] = ""
    result = build_quality(review, inputs)
    assert len(result["retained_case_ids"]) == 3
    assert all(row["human_review_status"] == "UNREVIEWED" for row in result["cases"])
    assert result["metrics"]["human_adoption_rate"]["value"] is None


def test_expression_penalties_and_risk_downgrade_do_not_change_validity(original):
    inputs, review = annotated(original, [18])
    inputs["generated_cases"][0]["priority"] = "P2"
    review["cases"][0]["expression"].update(levels=[1, 2, 2, 3, 2], defects=["REPETITIVE_DESCRIPTION"])
    result = build_quality(review, inputs)
    assert result["metrics"]["validity_rate"]["value"] == 1
    assert result["metrics"]["expression_quality_score"]["value"] < 100
    assert result["metrics"]["priority_quality_score"]["value"] == 0
    assert result["cases"][0]["priority"]["status"] == "SEVERELY_UNDER_PRIORITIZED"
    assert result["metrics"]["severe_priority_underestimation_rate"]["value"] == 1


def test_tri_state_and_invalid_reason_partition(original):
    inputs, review = annotated(original, [18, 25])
    review["reviewed_case_ids"] = []
    for row, status, code in zip(review["cases"], ["INVALID", "UNDETERMINED"],
                                 ["BUSINESS_RULE_CONTRADICTION", "AMBIGUOUS_REQUIREMENT"], strict=True):
        row.update(validity=status, reason_code=code, targets=[])
        row["expression"]["levels"] = []
        row["priority"]["acceptable"] = []
    metrics = build_quality(review, inputs)["metrics"]
    assert metrics["invalid_rate"]["value"] == metrics["undetermined_rate"]["value"] == .5
    assert metrics["case_redundancy_rate"]["value"] is None
    assert metrics["p0_recall"]["value"] is None


def test_empty_report_has_no_quality_percentages(original):
    inputs, review = annotated(original, [])
    assert all(item["value"] is None for item in build_quality(review, inputs)["metrics"].values())


@pytest.mark.parametrize("failure", ["missing", "duplicate", "excerpt", "step", "malformed"])
def test_missing_and_invalid_receipts_require_retry(original, failure):
    inputs, review = annotated(original, [18, 25])
    rows = review["cases"]
    if failure == "missing":
        rows.pop()
    elif failure == "duplicate":
        rows[-1] = rows[0]
    elif failure == "excerpt":
        rows[0]["requirement_excerpt"] = rows[1]["case_id"]
    elif failure == "step":
        rows[0]["targets"][0]["step"] = 100
    else:
        rows[0].pop("expression")
    with pytest.raises((ValueError, ValidationError)):
        validate_quality_batch({"cases": rows}, inputs)


def test_three_equivalent_cases_cannot_all_be_removed(original):
    inputs, review = annotated(original, [33])
    first = inputs["generated_cases"][0]
    for suffix in ["b", "c"]:
        ref = first["case_id"] + suffix
        inputs["generated_cases"].append({**first, "case_id": ref})
        review["cases"].append({**review["cases"][0], "case_id": ref})
        review["reviewed_case_ids"].append(ref)
    review["equivalences"] = [{"targets": [ref + "@1" for ref in review["reviewed_case_ids"]], "reason": first["title"]}]
    result = build_quality(review, inputs)
    assert len(result["retained_case_ids"]) == 1
    assert sum(row["redundancy_status"] == "REDUNDANT" for row in result["cases"]) == 2


def test_unresolved_atomic_targets_and_incomplete_cross_batch_receipt(original):
    inputs, review = annotated(original, [18, 25])
    review["unresolved"] = [{"target": "TC-0018@2", "reason": "保留双方业务角色差异待核对"}]
    assert build_quality(review, inputs)["cases"][0]["redundancy_status"] == "UNDETERMINED"
    review["reviewed_case_ids"].pop()
    with pytest.raises(ValueError, match="全部有效用例"):
        validate_targets({k: v for k, v in review.items() if k != "cases"}, prepare_targets(review["cases"], inputs))


def test_multiple_priority_references_and_missing_assignment():
    priority = {"acceptable": ["P1", "P2"], "reason": "允许两个级别"}
    assert _score_priority(priority, "P2", SCORING_CONFIG)["status"] == "MATCHED"
    high = _score_priority(priority, "P0", SCORING_CONFIG)
    assert (high["status"], high["penalty"]) == ("OVER_PRIORITIZED", 2)
    assert _score_priority(priority, None, SCORING_CONFIG)["penalty"] == 5


def test_archived_run9_round11_expression_weights_follow_dimension_names():
    # 第 11 轮 TC-0015 的真实回执与 MySQL 返回的权重键顺序。
    expression = {"levels": [3, 3, 2, 3, 3], "defects": ["ABSTRACT_EXPRESSION"],
                  "reason": "“设备、合同、旧缴费金额”等归类略泛，但完整保留字段集合可用于核对排除。"}
    archived_weights = {"clarity": 20, "structure": 10, "conciseness": 30, "terminology": 15, "professionalism": 25}
    assert _score_expression(expression, {**SCORING_CONFIG, "expression_weights": archived_weights})["score"] == 96
