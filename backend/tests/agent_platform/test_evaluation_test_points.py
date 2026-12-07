"""重放生成 Run #9 的真实测试点核对回执，验证证据与 ID 记账。"""

import asyncio
import gzip
import json
from pathlib import Path

import pytest
from agents import FunctionTool
from agents.tool_context import ToolContext

from modules.agent_platform.autonomous_tools import AutonomousToolLoop
from modules.agent_platform.evaluation_test_points import (
    PointComparisonMode, _apply_audit, _comparison_points, _knowledge_match_schema, _materialize_points, _proof_candidates,
    _restore_comparison, _submission_error, _validate_proofs, _validate_requirement_findings, _validate_rows,
)
from modules.agent_platform.output_repair import OutputValidationError


@pytest.fixture
def comparison(frozen_run9):
    # 原始输入来自 Run #9 实测的 A5、A12、A13 和业务同事上传的 TP-1、TP-11。
    ai_points = [
        {"id": "A5", "title": "开通一级分销机构免费，合作方案仅开放「一级分销」类型；每开通1个二级分销机构，按其固定1个门店充值¥10000.00，费用由一级分销机构承担。"},
        {"id": "A12", "title": "一级分销机构可由销售代为操作，为名下二级分销机构的门店设置学习卡价格，不能设置非名下机构及其门店的价格；先确定二级分销机构再确定门店，价格记录在门店维度。"},
        {"id": "A13", "title": "切换二级分销机构后自动定位到该机构的门店，并刷新该门店已填写的学习卡价格。"},
    ]
    manual_points = [
        {"id": "TP-1", "title": "ops销售提成变动，每次新建一家二级分销机构会给销售进行10000元业绩，该业绩乘销售的提成比例会给销售额外提成"},
        {"id": "TP-11", "title": "销售身份设置二级分销机构的会员卡价格及价格上限，新开一家二级分销机构，验证新建二级分销机构为该上级一级分销机构预充值账号新增10000"},
    ]
    ai, ai_ids = _comparison_points(ai_points, "AI")
    manual, manual_ids = _comparison_points(manual_points, "MANUAL")
    ref = {original: blind for blind, original in {**ai_ids, **manual_ids}.items()}
    recharge = {"ai_id": ref["A5"], "excerpt": "每开通1个二级分销机构，按其固定1个门店充值¥10000.00，费用由一级分销机构承担"}
    lines = frozen_run9["requirement"].splitlines(keepends=True)
    sales_line = next(i for i, line in enumerate(lines, 1) if "设置的学习卡价格,由销售填写" in line)
    # 对业务方原句的逐项复核。充值与业绩或到账是不同判据，新开机构是触发动作。
    rows = [
        {"manual_id": ref["TP-11"], "assertions": [
            {"manual_excerpt": "销售身份设置二级分销机构的会员卡价格", "outcome": "covered",
             "reason": "销售可代一级机构为所属二级机构门店设价。", "ai_evidence": [
                 {"ai_id": ref["A12"], "excerpt": "销售代为操作，为名下二级分销机构的门店设置学习卡价格"}],
             "requirement_basis": "explicit", "source_from": sales_line, "source_to": sales_line},
            {"manual_excerpt": "及价格上限", "outcome": "unclear", "reason": "价格上限要由销售设置，还是校验系统的三倍边界，需澄清。",
             "ai_evidence": [], "requirement_basis": "unclear", "source_from": len(lines) - 1, "source_to": len(lines)},
            {"manual_excerpt": "为该上级一级分销机构预充值账号新增10000", "outcome": "missing",
             "reason": "门店充值金额与承担方已经写明，上级指定账户到账缺少核验。", "ai_evidence": [recharge],
             "requirement_basis": "not_specified", "source_from": 0, "source_to": 0},
        ]},
        {"manual_id": ref["TP-1"], "assertions": [
            {"manual_excerpt": "每次新建一家二级分销机构会给销售进行10000元业绩", "outcome": "missing",
             "reason": "开通触发门店充值，AI 未核验销售业绩入账。", "ai_evidence": [recharge],
             "requirement_basis": "not_specified", "source_from": 0, "source_to": 0},
            {"manual_excerpt": "该业绩乘销售的提成比例会给销售额外提成", "outcome": "missing",
             "reason": "AI 缺少额外提成计算的判据。", "ai_evidence": [], "requirement_basis": "not_specified",
             "source_from": 0, "source_to": 0},
        ]},
    ]
    return ({"rows": rows}, lines, {p["id"]: p for p in ai}, {p["id"]: p for p in manual},
            ai_ids, manual_ids, ai_points, manual_points)


def test_real_cross_row_references_restore_manual_order_and_distinguish_credit(comparison):
    raw, lines, ai, manual, ai_ids, manual_ids, ai_points, manual_points = comparison
    batches = [_validate_rows({"rows": [row]}, lines, ai, {row["manual_id"]: manual[row["manual_id"]]})
               for row in raw["rows"]]
    result = _restore_comparison(batches, ai_ids, manual_ids, ai_points, manual_points)
    first, last = result["rows"]
    assert [(r["manual_id"], r["status"]) for r in (first, last)] == [("TP-1", "missing"), ("TP-11", "partial")]
    assert [item["ai_id"] for item in first["assertions"][0]["ai_evidence"]] == ["A5"]
    price, boundary, account = last["assertions"]
    assert [item["ai_id"] for item in price["ai_evidence"]] == ["A12"]
    assert [item["ai_id"] for item in account["ai_evidence"]] == ["A5"]
    assert account["outcome"] == "missing" and account["requirement_excerpt"] == ""
    assert price["requirement_excerpt"] == lines[6].strip()
    assert boundary["requirement_excerpt"] == "".join(lines[-2:]).strip()
    assert result["unreferenced_ai_ids"] == ["A13"]


def test_real_sales_credit_is_a_business_gap_outside_explicit_requirements(comparison):
    raw, lines, ai, manual, *_ = comparison
    sales = raw["rows"][1]
    one = {"rows": [sales]}
    manual_scope = {sales["manual_id"]: manual[sales["manual_id"]]}
    assert _validate_rows(one, lines, ai, manual_scope, PointComparisonMode.REQUIREMENT_COVERAGE)["rows"][0]["status"] == "out_of_scope"

    for item, scenario in zip(sales["assertions"], [
        "二级机构开通成功，但销售业绩没有入账。",
        "销售业绩已入账，但对应提成计算少计。",
    ], strict=True):
        item.update(business_scope="business_effect", failure_scenario=scenario)
    checked = _validate_rows(one, lines, ai, manual_scope, PointComparisonMode.BUSINESS_CLOSURE)["rows"][0]
    assert checked["status"] == "missing"
    assert checked["assertions"][0]["failure_scenario"] == sales["assertions"][0]["failure_scenario"]
    sales["assertions"][0]["failure_scenario"] = ""
    with pytest.raises(OutputValidationError, match="可观察后果"):
        _validate_rows(one, lines, ai, manual_scope, PointComparisonMode.BUSINESS_CLOSURE)


def test_requirement_findings_require_frozen_source_for_real_sales_pricing(comparison):
    raw, lines, ai, *_ = comparison
    price = raw["rows"][0]["assertions"][0]
    first, last = price["source_from"], price["source_to"]
    # 当前只有机构充值和门店切换的测试点时，销售代为设价没有承载点。
    reduced_ai = {ref: point for ref, point in ai.items() if ref != price["ai_evidence"][0]["ai_id"]}
    finding = {"kind": "missing", "reason": "遗漏销售为所辖二级机构门店设置学习卡价格的验证。",
               "ai_evidence": [], "source_from": first, "source_to": last}
    validated = _validate_requirement_findings({"findings": [finding]}, lines, reduced_ai)["findings"][0]
    assert validated["requirement_excerpt"] == "".join(lines[first - 1:last]).strip()
    finding["source_from"] = finding["source_to"] = 0
    with pytest.raises(OutputValidationError, match="原文行号"):
        _validate_requirement_findings({"findings": [finding]}, lines, reduced_ai)


@pytest.mark.parametrize("issue", ["missing_row", "duplicate_row", "unknown_ai", "wrong_ai_excerpt", "manual_excerpt",
                                   "no_ai_proof", "source_bounds", "no_source", "spurious_source", "duplicate_assertion"])
def test_invalid_comparison_receipts_are_rejected(comparison, issue):
    raw, lines, ai, manual, *_ = comparison
    rows = raw["rows"]
    price = rows[0]["assertions"][0]
    if issue == "missing_row":
        rows.pop()
    elif issue == "duplicate_row":
        rows.append(rows[0])
    elif issue == "unknown_ai":
        price["ai_evidence"][0]["ai_id"] = rows[0]["manual_id"]
    elif issue == "wrong_ai_excerpt":
        price["ai_evidence"][0]["excerpt"] = lines[6].strip()
    elif issue == "manual_excerpt":
        price["manual_excerpt"] = rows[1]["assertions"][0]["manual_excerpt"]
    elif issue == "no_ai_proof":
        price["ai_evidence"] = []
    elif issue == "source_bounds":
        price["source_to"] = len(lines) + 1
    elif issue == "no_source":
        price["source_from"] = price["source_to"] = 0
    elif issue == "spurious_source":
        price["requirement_basis"] = "not_specified"
    else:
        rows[0]["assertions"].append(price)
    with pytest.raises(OutputValidationError):
        _validate_rows(raw, lines, ai, manual)


def test_displayed_evidence_preserves_exact_width_and_line_breaks(comparison):
    raw, lines, ai, manual, *_ = comparison
    price = raw["rows"][0]["assertions"][0]
    item = price["ai_evidence"][0]
    original = item["excerpt"].replace("，", "，\n")
    point = ai[item["ai_id"]]
    point["detail"] = original
    point["title"] = point["title"].split("；")[1]
    item["excerpt"] = original.replace("，\n", ",")
    reviewed = _validate_rows(raw, lines, ai, manual)
    assert reviewed["rows"][0]["assertions"][0]["ai_evidence"][0]["excerpt"] == original


def test_source_evidence_cannot_supply_a_missing_ai_assertion(comparison):
    raw, lines, ai, manual, *_ = comparison
    item = raw["rows"][0]["assertions"][0]["ai_evidence"][0]
    ai[item["ai_id"]]["requirement_excerpt"] = lines[6].strip()
    item["excerpt"] = lines[6].strip()
    with pytest.raises(OutputValidationError, match="连续片段"):
        _validate_rows(raw, lines, ai, manual)


def test_status_uses_ai_coverage_independently_of_requirement_basis(comparison):
    raw, lines, ai, manual, *_ = comparison
    pricing = raw["rows"][0]
    price, boundary, account = pricing["assertions"]
    # 单独核会员卡定价和账户两项，检验需求未规定的事项仍能独立核对两稿。
    def status_for(items):
        row = {**pricing, "assertions": items}
        return _validate_rows({"rows": [row]}, lines, ai, {row["manual_id"]: manual[row["manual_id"]]})["rows"][0]["status"]

    assert status_for([price]) == "covered"
    assert status_for([boundary, account]) == "unclear"
    assert status_for([account]) == "missing"
    assert status_for([price, account]) == "partial"
    assert status_for([price, boundary]) == "partial"
    # 同两稿对照只含开通费用的实际需求段落，定价仍然吻合，但该段没有定价依据。
    price_without_basis = {**price, "requirement_basis": "not_specified", "source_from": 0, "source_to": 0}
    row = {**pricing, "assertions": [price_without_basis]}
    validated = _validate_rows({"rows": [row]}, lines[3:5], ai, {row["manual_id"]: manual[row["manual_id"]]})
    assert validated["rows"][0]["status"] == "covered"
    assert validated["rows"][0]["assertions"][0]["requirement_excerpt"] == ""


@pytest.fixture
def first_receipt_claims(comparison):
    # 回执 #1 的 27 项断言中恰有这两项给出了正向判定，保留原引文及当时的理由。
    raw, lines, ai, manual, ai_ids, manual_ids, ai_points, manual_points = comparison
    payment = {"id": "TP-9", "title": "销售身份验证普通机构开通，开通一级分销机构，ops后台审核一级分销机构成功开通，无需发起支付"}
    manual_points = [payment, manual_points[-1]]
    blinded, manual_ids = _comparison_points(manual_points, "MANUAL")
    manual = {point["id"]: point for point in blinded}
    ref = {original: blind for blind, original in {**ai_ids, **manual_ids}.items()}
    # A14 和以下连续三行来自该回执冻结的完整材料。
    price_field = {"id": "A14", "title": "学习卡价格覆盖9个卡种：月卡1个、引流卡1个、学期卡4个、计时卡1个、全科单月卡2个；每种包含关联机构价格和成本价，关联机构价格由销售填写，未填写卡种的成本价显示「―」，填写后无需审核直接生效。"}
    ai_points = [*ai_points, price_field]
    blinded, ai_ids = _comparison_points(ai_points, "AI")
    ai = {point["id"]: point for point in blinded}
    ref.update({original: blind for blind, original in ai_ids.items()})
    price_source = ("• 每个卡种包含两项:关联机构价格与成本价。关联机构价格是一级分销机构为其名下\n"
                    "二级分销机构的⻔店设置的学习卡价格,由销售填写;成本价由系统根据关联机构价\n格自动计算,不可修改。")
    source = [lines[3], *price_source.splitlines(keepends=True)]
    payment_claim = {"manual_excerpt": "无需发起支付", "outcome": "missing", "requirement_basis": "explicit",
                     "reason": "AI仅核验开通免费，未明确核验一级分销机构开通流程无需发起支付。",
                     "ai_evidence": [{"ai_id": ref["A5"], "excerpt": "开通一级分销机构免费"}], "source_from": 1, "source_to": 1}
    price_claim = {**raw["rows"][0]["assertions"][0], "source_from": 2, "source_to": 4,
                   "reason": "AI明确检验销售为一级分销机构名下二级分销机构设置学习卡价格，与人工的会员卡价格设置对应。",
                   "ai_evidence": [
                       {"ai_id": ref["A12"], "excerpt": "一级分销机构可由销售代为操作，为名下二级分销机构的门店设置学习卡价格"},
                       {"ai_id": ref["A14"], "excerpt": "关联机构价格由销售填写"}]}
    batches = [_validate_rows({"rows": [{"manual_id": ref["TP-9"], "assertions": [payment_claim]},
                                        {"manual_id": ref["TP-11"], "assertions": [price_claim]}]}, source, ai, manual)]
    candidates, originals = _proof_candidates(batches, manual)
    return batches, candidates, originals, source, ai, ai_ids, manual_ids, ai_points, manual_points


def test_evidence_review_corrects_two_real_false_positives_without_upgrading_the_other_axis(first_receipt_claims):
    batches, candidates, originals, lines, ai, ai_ids, manual_ids, ai_points, manual_points = first_receipt_claims
    payment, price = candidates
    assert (payment["check_ai"], payment["check_basis"]) == (False, True)
    assert (price["check_ai"], price["check_basis"]) == (True, True)
    assert payment["manual_point"]["title"] == manual_points[0]["title"]
    assert "reason" not in payment and "会员卡" in price["manual_excerpt"] and "学习卡" in price["requirement_excerpt"]
    proofs = {"proofs": [
        {"id": payment["id"], "ai_verdict": "keep", "basis_verdict": "not_specified", "ai_evidence": [],
         "source_from": 0, "source_to": 0, "reason": "两稿所据免费规则不能推出不发起支付，需求也未规定该步骤。"},
        {"id": price["id"], "ai_verdict": "unclear", "basis_verdict": "not_specified", "ai_evidence": [],
         "source_from": 0, "source_to": 0, "reason": "AI 和需求仅指学习卡，材料未定义会员卡与学习卡指向同一产品。"},
    ]}
    verified = _validate_proofs(proofs, originals, ai, lines)
    for ref, update in verified["updates"].items():
        originals[ref].update(update)
    result = _restore_comparison(batches, ai_ids, manual_ids, ai_points, manual_points)
    assert [row["status"] for row in result["rows"]] == ["missing", "unclear"]
    for row in result["rows"]:
        assertion = row["assertions"][0]
        assert assertion["requirement_basis"] == "not_specified"
        assert assertion["requirement_excerpt"] == "" and assertion["ai_evidence"]


def test_proof_submission_requires_all_positive_candidates_and_only_the_active_axes(first_receipt_claims):
    _, (payment, price), original, lines, ai, *_ = first_receipt_claims
    keep = {"ai_verdict": "keep", "basis_verdict": "keep", "ai_evidence": [], "source_from": 0, "source_to": 0,
            "reason": ""}
    proofs = [{**keep, "id": payment["id"]}, {**keep, "id": price["id"]}]
    assert _validate_proofs({"proofs": proofs}, original, ai, lines) == {"updates": {}}
    with pytest.raises(OutputValidationError, match="缺少"):
        _validate_proofs({"proofs": proofs[1:]}, original, ai, lines)
    with pytest.raises(OutputValidationError, match="未列入"):
        _validate_proofs({"proofs": [{**proofs[0], "ai_verdict": "unclear"}, proofs[1]]}, original, ai, lines)
    with pytest.raises(OutputValidationError, match="理由"):
        _validate_proofs({"proofs": [proofs[0], {**proofs[1], "basis_verdict": "not_specified"}]}, original, ai, lines)


def test_submission_error_explains_actual_tool_rejection_without_echoing_candidate(comparison):
    raw, lines, ai, manual, *_ = comparison
    raw["rows"].pop()
    for row in raw["rows"]:
        for assertion in row["assertions"]:
            assertion["knowledge_evidence"] = []
    async def parse(_, arguments):
        return json.loads(arguments)

    loop = AutonomousToolLoop(terminal_tool_names={"submit_result"},
                              validate_submission=lambda result: _validate_rows(result, lines, ai, manual),
                              recoverable_errors=(OutputValidationError,), max_tool_calls=2)
    assert "没有提交" in str(_submission_error("测试点核对", loop))
    tool = FunctionTool(name="submit_result", description="提交核对结果", params_json_schema=_knowledge_match_schema(business=False),
                        on_invoke_tool=parse, strict_json_schema=False)
    args = json.dumps(raw, ensure_ascii=False)
    call = ToolContext(context=None, tool_name=tool.name, tool_call_id="run9-replay", tool_arguments=args)
    asyncio.run(loop.wrap_tool(tool, allow_feedback=True).on_invoke_tool(call, args))
    message = str(_submission_error("测试点核对", loop))
    assert "已提交 1 次" in message and "人工侧有 1 个测试点未列入" in message
    assert raw["rows"][0]["manual_id"] not in message


@pytest.fixture
def frozen_run9():
    fixture = Path(__file__).parent / "fixtures" / "run9_round8_quality_inputs_real.json.gz"
    with gzip.open(fixture, "rt", encoding="utf-8") as file:
        return json.load(file)


def test_points_keep_business_text_and_resolve_final_scope_from_frozen_source(frozen_run9):
    lines = frozen_run9["requirement"].splitlines(keepends=True)
    # 原文最后两行组合了价格生效规则和人工确认的三倍边界。
    title = lines[-1].strip().removeprefix("适用范围：")
    raw = {"points": [{"title": title, "source_from": len(lines) - 1, "source_to": len(lines)}]}
    [point] = _materialize_points(raw, lines)["points"]
    assert point == {"id": "A1", "title": title, "detail": "", "requirement_excerpt": "".join(lines[-2:]).strip()}
    assert point["requirement_excerpt"] in frozen_run9["requirement"]
    assert "等于" in point["title"] and "超过" in point["title"]


@pytest.mark.parametrize("first,last", [(0, 1), (3, 2), (1, 1000)])
def test_bad_source_anchor_is_rejected_before_publication(frozen_run9, first, last):
    lines = frozen_run9["requirement"].splitlines(keepends=True)
    raw = {"points": [{"title": lines[-1].strip(), "source_from": first, "source_to": last}]}
    with pytest.raises(OutputValidationError, match="起止行号"):
        _materialize_points(raw, lines)


@pytest.fixture
def ownership_audit():
    # 冻结需求第2页的实际规则。候选漏掉了同一句里的门店直接归属关系。
    lines = [
        "• 普通机构不参与分销层级,其⻔店直接归属该机构。\n",
        "• 审批记得二次确认。\n",
        "• 开通一级分销机构免费,不收取开通费用。",
    ]
    draft = _materialize_points({"points": [
        {"title": "普通机构不参与分销层级。", "source_from": 1, "source_to": 1},
        {"title": "一级分销机构免费开通。", "source_from": 3, "source_to": 3},
    ]}, lines)["points"]
    return lines, draft


def test_audit_repairs_missing_ownership_without_rewriting_other_objectives(ownership_audit):
    lines, draft = ownership_audit
    assert "直接归属" in draft[0]["requirement_excerpt"] and "直接归属" not in draft[0]["title"]
    revised = "普通机构不参与分销层级，其门店直接归属该机构。"
    result = _apply_audit({
        "replacements": [{"id": "A1", "title": revised, "source_from": 1, "source_to": 1}],
        "additions": [{"title": "一级机构审批须二次确认。", "source_from": 2, "source_to": 2}],
        "removals": [],
    }, draft, lines)["points"]
    assert [(p["id"], p["title"]) for p in result] == [
        ("A1", revised), ("A2", draft[1]["title"]), ("A3", "一级机构审批须二次确认。"),
    ]
    assert result[1] == draft[1] and result[0]["requirement_excerpt"] == lines[0].strip()
    assert draft[0]["title"] == "普通机构不参与分销层级。"


def test_clean_audit_preserves_entire_draft(ownership_audit):
    lines, draft = ownership_audit
    assert _apply_audit({"replacements": [], "additions": [], "removals": []}, draft, lines)["points"] == draft


def test_audit_cannot_remove_the_duplicate_and_its_retained_point(ownership_audit):
    lines, draft = ownership_audit
    removals = [{"id": "A1", "reason": "duplicate", "retained_id": "A2"},
                {"id": "A2", "reason": "duplicate", "retained_id": "A1"}]
    with pytest.raises(OutputValidationError, match="会被保留"):
        _apply_audit({"replacements": [], "additions": [], "removals": removals}, draft, lines)


def test_audit_rejects_overlapping_edits_and_invalid_source_lines(ownership_audit):
    lines, draft = ownership_audit
    replacement = {"id": "A1", "title": draft[0]["title"], "source_from": 1, "source_to": len(lines) + 1}
    changes = {"replacements": [replacement], "removals": [], "additions": []}
    with pytest.raises(OutputValidationError, match="起止行号"):
        _apply_audit(changes, draft, lines)
    changes["removals"].append({"id": "A1", "reason": "unsupported", "retained_id": ""})
    with pytest.raises(OutputValidationError, match="同时删除"):
        _apply_audit(changes, draft, lines)


def test_compare_keeps_both_assertions_in_real_manual_point():
    # 人工稿 TP-10 的前半句涉及销售经一级开通二级，后半句回到 OPS 检查分类。
    title = "销售身份通过一级分销机构开通二级分销机构，二级分销机构建立开通，ops后台验证普通机构为加盟机构，分销机构为关联机构"
    [reviewed], original_ids = _comparison_points([{"id": "TP-10", "title": title}], "MANUAL")
    assert reviewed["title"] == title
    assert original_ids[reviewed["id"]] == "TP-10"


@pytest.mark.parametrize("prefix", ["AI", "MANUAL"])
def test_review_input_stays_identical_when_points_are_reordered_and_renumbered(prefix, frozen_run9):
    evidence = {"TC-0001": "按钮位于机构列表", "TC-0006": "审批记得二次确认"}
    source_lines = frozen_run9["requirement"].splitlines()
    points = []
    for case in frozen_run9["generated_cases"]:
        if case["case_id"] not in evidence:
            continue
        excerpt = next(line for line in source_lines if evidence[case["case_id"]] in line)
        for number, step in enumerate(case["steps"], 1):
            points.append({
                "id": f"{case['case_id']}/{number}", "title": case["title"],
                "detail": step["action"] + "\n" + step["expected"], "requirement_excerpt": excerpt,
            })
    # 重复导入同一真实测试点时，两笔原始记录都要能从回执定位。
    points.append({**points[0], "id": "重新导入/" + points[0]["id"]})
    reordered = [{**point, "id": f"第{line}行"} for line, point in enumerate(reversed(points), 1)]

    model_input, original_ids = _comparison_points(points, prefix)
    reordered_input, reordered_ids = _comparison_points(reordered, prefix)
    assert model_input == reordered_input
    assert len(model_input) == len(points) == 5
    for inputs, id_map in ((points, original_ids), (reordered, reordered_ids)):
        source = {point["id"]: point for point in inputs}
        assert set(id_map) == {point["id"] for point in model_input}
        assert set(id_map.values()) == set(source)
        for reviewed in model_input:
            original_id = id_map[reviewed["id"]]
            assert {**reviewed, "id": original_id} == source[original_id]
