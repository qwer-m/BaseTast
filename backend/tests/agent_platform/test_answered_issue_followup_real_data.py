"""回放 CRM Run56 的第二次独审，核对补充追问、业务答复与修稿状态。"""

import gzip
import json
from pathlib import Path

import pytest

from core.db.model_defs import AgentApproval
from modules.agent_platform import test_generation_agent as generation
from modules.agent_platform.action_journal import action_state_hash
from modules.agent_platform.conflict_confirmation import pending_conflicts
from modules.agent_platform.serialization import serialize_approval
from test_confirmation_state_scope_run80_real_data import contexts


@pytest.fixture(scope="module")
def data():
    path = Path(__file__).parent / "fixtures/crm_run56_second_confirmation_real.json.gz"
    return json.loads(gzip.decompress(path.read_bytes()))


def test_review_only_asks_for_remaining_business_decision(contexts, data):
    state, raw = data["pre_review_state"], data["raw_review"]
    assert data["run"]["id"] == 56 and data["receipt_id"] == 1806
    assert action_state_hash(state) == data["pre_state_hash"]
    answered_id, followup_id = data["original_requested"]
    approved = state["approved_decisions"]
    assert [item["original_issue_id"] for item in approved] == [answered_id]
    assert next(row["resolution"] for row in raw["issue_resolutions"] if row["issue_id"] == answered_id) == "needs_human"
    assert raw["business_questions"][0]["source_refs"] == ["EV-0017", approved[0]["evidence_id"]]

    context = contexts(data["run"], state)
    result = generation._apply_review(context, generation._review_input(context.action_state), raw)
    updated = context.action_state
    assert result["verdict"] == "needs_human"
    assert result["needs_human_issue_ids"] == [followup_id]
    assert [row["id"] for row in pending_conflicts(updated)] == [followup_id]
    assert updated["open_issues"][answered_id]["status"] == "open"
    assert answered_id in result["open_issue_ids"]
    assert updated["review"]["raw_result"] == raw
    assert updated["approved_decisions"] == approved
    assert not generation._can_finish(updated)


def test_pending_form_reuses_only_the_matching_answer(data):
    earlier, pending = [AgentApproval(**row) for row in data["approvals"]]
    answered_id, followup_id = data["original_requested"]
    original = earlier.decision_payload["conflict_answers"][answered_id]
    form = serialize_approval(pending, history=[earlier])
    assert form["previous_answers"] == {answered_id: {"approval_id": 26, "answer": original}}
    assert followup_id in {row["id"] for row in form["request_payload"]["items"]}
