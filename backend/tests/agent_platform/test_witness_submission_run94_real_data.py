"""回放 Run94 第二批见证的三次真实提交与局部补交。"""

import asyncio
import gzip
import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import ValidationError, validate

from modules.agent_platform.action_journal import action_state_hash
from modules.agent_platform.generation_evidence import quote_presentation
from modules.agent_platform.generation_review_witnesses import (
    WitnessSubmission, witness_gaps, witness_model_input, witness_receipt,
)
from modules.agent_platform.output_repair import OutputValidationError
from modules.agent_platform.registry import ToolExecutionContext
from modules.agent_platform.test_generation_schemas import REVIEW_SCHEMA


@pytest.fixture(scope="module")
def recorded():
    path = Path(__file__).with_name("fixtures") / "run94_witness_rejections_real.json.gz"
    data = json.loads(gzip.decompress(path.read_bytes()))
    assert (data["run_id"], data["node_id"]) == (94, 466)
    assert action_state_hash(data["batch"]) == data["input_hash"]
    checksum = data.pop("sha256")
    assert action_state_hash(data) == checksum
    return data


def _anchored(response, model_input):
    """只把真实答复中的原文引文转换为片段编号；不存在的原引文仍无法通过。"""
    result = deepcopy(response)
    for row in result["witness_checks"]:
        allowed = model_input["claims"][row["claim_id"]]["source_ids"]
        for item in [*row["verified"], *row["gaps"]]:
            quote = item.pop("source_quote")
            if "case_id" in item:
                item["behavior"] = quote
            matches = [(identity, fragment) for identity, fragment in model_input["source_fragments"].items()
                       if quote_presentation(quote) in quote_presentation(fragment["text"])]
            matches.sort(key=lambda match: (match[1]["evidence_id"] not in allowed, len(match[1]["text"])))
            item["source_fragment_id"] = matches[0][0] if matches else quote
    return result


def test_real_rejections_report_both_citations_and_only_require_pending_rows(recorded):
    batch = recorded["batch"]
    model_input = witness_model_input(batch)
    assert len(batch["claims"]) == 30
    assert {item["evidence_id"] for item in model_input["sources"]} == {
        identity for claim in batch["claims"].values() for identity in claim["source_ids"]
    }
    assert all("text" not in item and "resolution" not in item for item in model_input["sources"])
    original_sources = {item["evidence_id"]: item.get("resolution") or item["text"] for item in batch["sources"]}
    assert all(fragment["text"] in original_sources[fragment["evidence_id"]]
               for fragment in model_input["source_fragments"].values())

    with pytest.raises(ValidationError):
        validate(recorded["submissions"][0], REVIEW_SCHEMA)
    for response, feedback in zip(recorded["submissions"], recorded["validation_feedback"], strict=True):
        with pytest.raises(OutputValidationError) as rejection:
            witness_gaps(batch, response)
        assert (str(rejection.value), rejection.value.details) == (feedback["message"], feedback["details"])

    assembly = WitnessSubmission(model_input)
    first, second, third = [_anchored(response, model_input) for response in recorded["submissions"]]
    with pytest.raises(OutputValidationError) as rejection:
        assembly.assemble(first)
    details = rejection.value.details
    pending = {"EV-0003/9", "EV-0003/17"}
    assert pending == set(details["remaining_claim_ids"]) == set(details["invalid_claims"])
    assert len(details["already_accepted_claim_ids"]) == 28
    assert details["invalid_claims"]["EV-0003/9"][0]["allowed_source_ids"] == ["EV-0003"]

    for response, remaining in ((second, pending), (third, {"EV-0003/17"})):
        with pytest.raises(OutputValidationError) as rejection:
            assembly.assemble({"witness_checks": [row for row in response["witness_checks"] if row["claim_id"] in pending]})
        pending = set(rejection.value.details["remaining_claim_ids"])
        assert pending == remaining

    # 此测试选择冻结原文中可定位的真实片段，未调用模型重审。
    last = deepcopy(next(row for row in third["witness_checks"] if row["claim_id"] == "EV-0003/17"))
    last["verified"][0]["source_fragment_id"] = "EV-0003#20"
    completed = assembly.assemble({"witness_checks": [last]})
    assert list(model_input["claims"]) == [row["claim_id"] for row in completed["witness_checks"]]
    original = {row["claim_id"]: row for row in first["witness_checks"]}
    assert all(row == original[row["claim_id"]] for row in completed["witness_checks"]
               if row["claim_id"] not in {"EV-0003/9", "EV-0003/17"})
    shared = original["EV-0003/10"]["verified"]
    assert len({item["source_fragment_id"] for item in shared}) < len({item["behavior"] for item in shared})
    validate(completed, REVIEW_SCHEMA)
    assert WitnessSubmission(model_input).assemble(completed) == completed
    gaps = witness_gaps(batch, witness_receipt(model_input, completed))
    assert set(gaps) == {"EV-0003/1"}
    assert "未实际核对一级分销机构归属平台" in gaps["EV-0003/1"][0]


def test_unknown_and_repeated_claims_and_bad_steps_cannot_enter_receipt(recorded):
    model_input = witness_model_input(recorded["batch"])
    first = _anchored(recorded["submissions"][0], model_input)
    rows = [deepcopy(row) for row in first["witness_checks"] if row["claim_id"] not in {"EV-0003/9", "EV-0003/17"}]
    initial, malformed, wrong_step, duplicate = rows[:4]
    malformed["verified"][0].pop("source_fragment_id")
    wrong_step["verified"][0]["expected_step"] = 1 + len(
        model_input["cases"][wrong_step["verified"][0]["case_id"]]["steps"]
    )
    assembly = WitnessSubmission(model_input)
    with pytest.raises(OutputValidationError) as rejection:
        assembly.assemble({"witness_checks": [initial, malformed, wrong_step, duplicate, duplicate]})
    details = rejection.value.details
    assert details["already_accepted_claim_ids"] == [initial["claim_id"]]
    assert set(details["invalid_claims"]) == {row["claim_id"] for row in (malformed, wrong_step, duplicate)}
    assert details["invalid_claims"][malformed["claim_id"]][0]["missing_fields"] == ["source_fragment_id"]
    assert "真实步骤" in details["invalid_claims"][wrong_step["claim_id"]][0]["message"]

    with pytest.raises(OutputValidationError) as rejection:
        assembly.assemble({"witness_checks": [initial, {**initial, "claim_id": "EV-0001/1"}]})
    details = rejection.value.details
    assert details["repeated_accepted_claim_ids"] == [initial["claim_id"]]
    assert details["unknown_claim_ids"] == ["EV-0001/1"]
    assert set(details["remaining_claim_ids"]) == set(model_input["claims"]) - {initial["claim_id"]}


def test_parallel_witnesses_keep_distinct_assemblers_and_input_order(recorded):
    batch = recorded["batch"]
    full_input = witness_model_input(batch)
    recorded_rows = _anchored(recorded["submissions"][0], full_input)["witness_checks"]
    rows = [row for row in recorded_rows if row["claim_id"] not in {"EV-0003/9", "EV-0003/17"}]
    groups = [rows[:14], rows[14:]]
    inputs = [witness_model_input({**batch, "claims": {row["claim_id"]: batch["claims"][row["claim_id"]]
                for row in group}}) for group in groups]
    keys = [action_state_hash(item) for item in inputs]
    candidates = dict(zip(keys, groups, strict=True))

    async def replay():
        second_finished = asyncio.Event()
        finished = []

        async def read_recorded(*, agent_key, input_payload, item_postprocessor, assemble_candidate):
            assert agent_key == "test_generation_reviewer" and item_postprocessor is None
            key = action_state_hash(input_payload)
            if key == keys[0]:
                await second_finished.wait()
            result = assemble_candidate({"witness_checks": candidates[key]})
            finished.append(key)
            if key == keys[1]:
                second_finished.set()
            return result

        context = ToolExecutionContext(db=None, user_id=0, project_id=0, run_id=recorded["run_id"],
            node_key="agent_network", run_input={}, invoke_agent=read_recorded, agent_concurrency=2)
        outputs = await asyncio.wait_for(context.invoke_agents(agent_key="test_generation_reviewer", inputs=inputs,
            candidate_assemblers=[WitnessSubmission(item).assemble for item in inputs]), timeout=2)
        assert finished == list(reversed(keys))
        assert outputs == [{"witness_checks": group} for group in groups]

    asyncio.run(replay())
