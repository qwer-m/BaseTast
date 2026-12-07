"""用 Run98 冻结状态验证首个并发见证窗口。"""

import asyncio
from copy import deepcopy
import gzip
import json
from pathlib import Path

import pytest
from httpx import Request
from openai import APIError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.db.model_defs import AgentRun
from modules.agent_platform.action_journal import action_state_hash
from modules.agent_platform import generation_review_witnesses as witnesses
from modules.agent_platform.generation_review_witnesses import (
    witness_batches, witness_claim_subset, witness_gaps, witness_model_input, witness_review_input,
)
from modules.agent_platform.registry import ToolExecutionContext
from modules.agent_platform.test_generation_agent import _check_witness_batches, _review_input, request_review
from modules.agent_platform.test_generation_schemas import MAX_WITNESS_CLAIMS


class _RecordingBoundary(RuntimeError):
    """后续输入真实可推导，但原运行未成功派发，因此没有录制响应。"""


def _run98():
    path = Path(__file__).with_name("fixtures") / "run98_witness_dispatch_boundary_real.json.gz"
    recorded = json.loads(gzip.decompress(path.read_bytes()))
    checksum = recorded.pop("sha256")
    assert action_state_hash(recorded) == checksum
    assert (recorded["run"]["id"], recorded["node_id"]) == (98, 469)
    assert action_state_hash(recorded["state"]) == recorded["state_sha256"]
    return recorded


def test_real_run98_dispatches_first_two_witness_batches_together():
    recorded = _run98()
    full = recorded["full_review"]
    request = witness_review_input(_review_input(recorded["state"]), full["response"])
    batches = list(witness_batches(request))
    counts = [len(batch["claims"]) for batch in batches]
    assert sum(counts) == len(request["claims"])
    assert max(counts) <= MAX_WITNESS_CLAIMS and max(counts) - min(counts) <= 1
    assert len(batches) == (sum(counts) + MAX_WITNESS_CLAIMS - 1) // MAX_WITNESS_CLAIMS
    expected = [action_state_hash(witness_model_input(batch)) for batch in batches[:2]]

    async def replay(db, run):
        arrived = []
        both_arrived = asyncio.Event()

        async def read_recorded(*, agent_key, input_payload, item_postprocessor=None,
                                validate_candidate=None, assemble_candidate=None):
            assert agent_key == "test_generation_reviewer" and item_postprocessor is None
            fingerprint = action_state_hash(input_payload)
            arrived.append(fingerprint)
            if fingerprint == full["input_sha256"]:
                assert validate_candidate is not None and assemble_candidate is None
                return validate_candidate(deepcopy(full["response"]))
            assert validate_candidate is None and assemble_candidate is not None
            assert fingerprint in expected
            if len(arrived) == 3:
                both_arrived.set()
            # 旧回执属于不同分批，只验收真实主张派发，不补造新分批的答复。
            await both_arrived.wait()
            raise _RecordingBoundary()

        context = ToolExecutionContext(db=db, user_id=run.user_id, project_id=run.project_id,
            run_id=run.id, node_key="agent_network", run_input=run.input_payload,
            action_input=recorded["action_input"], action_state=deepcopy(recorded["state"]),
            invoke_agent=read_recorded, agent_concurrency=2)
        with pytest.raises(_RecordingBoundary):
            await asyncio.wait_for(request_review(context, {}), timeout=2)
        assert arrived[0] == full["input_sha256"]
        assert arrived[1:] == expected
        assert action_state_hash(context.action_state) == recorded["state_sha256"]

    engine = create_engine("sqlite://")
    try:
        AgentRun.__table__.create(engine)
        with Session(engine) as db:
            run = AgentRun(**recorded["run"])
            db.add(run)
            db.flush()
            asyncio.run(replay(db, run))
    finally:
        engine.dispose()


def test_stream_error_splits_only_its_batch_and_checks_all_recorded_claims(monkeypatch):
    recorded = _run98()
    full = witness_review_input(_review_input(recorded["state"]), recorded["full_review"]["response"])
    first = recorded["first_witness"]
    rows = {row["claim_id"]: row for row in first["response"]["witness_checks"]}
    request = witness_claim_subset(full, [key for key in full["claims"] if key in rows])
    assert action_state_hash(witness_model_input(request)) == first["input_sha256"]
    monkeypatch.setattr(witnesses, "MAX_WITNESS_CLAIMS", (len(rows) + 1) // 2)
    failed, sibling = [list(batch["claims"]) for batch in witness_batches(request)]
    seen = []

    async def invoke(*, agent_key, input_payload, item_postprocessor, assemble_candidate):
        assert agent_key == "test_generation_reviewer" and item_postprocessor is None
        keys = list(input_payload["claims"])
        seen.append(keys)
        if keys == failed:
            # 在真实见证材料上回放重置后 Run #5 的已知流式故障边界。
            error = APIError("模型服务返回流式错误，响应未完成", request=Request("POST", "/chat/completions"), body=None)
            error.model_stream_error_frame = True
            raise error
        return assemble_candidate({"witness_checks": [deepcopy(rows[key]) for key in keys]})

    context = ToolExecutionContext(db=None, user_id=recorded["run"]["user_id"],
        project_id=recorded["run"]["project_id"], run_id=98, node_key="agent_network",
        run_input=recorded["run"]["input_payload"], invoke_agent=invoke, agent_concurrency=2)
    receipt = asyncio.run(_check_witness_batches(context, request, []))
    assert seen == [failed, sibling, failed[:len(failed) // 2], failed[len(failed) // 2:]]
    assert not witness_gaps(request, receipt)
