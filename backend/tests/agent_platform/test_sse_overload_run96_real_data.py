"""回放实际观察到的模型断流、过载及支付错误。"""

import asyncio
import hashlib

import pytest
from agents.exceptions import UserError
from httpx import RemoteProtocolError, Request, Response
from openai import APIError, APIStatusError

from modules.agent_platform.output_repair import OutputValidationError
from modules.agent_platform.request_diagnostics import safe_exception_evidence, safe_transport_message, unwrap_sdk_execution_error
from modules.agent_platform.retry_policy import model_transport_failure_kind
from modules.agent_platform.runtime import _agent_failure_kind, _is_retryable_agent_error
from modules.agent_platform.sdk_adapter import _UsageObservedStream


# Run96 / node 467 / request 8。实际 Celery 异常正文与 SDK SSE 堆栈于 2026-11-23 核对。
_RUN96_ERROR = "Our servers are currently overloaded. Please try again later."


def test_run96_stream_error_uses_existing_transient_retry_budget():
    # Redis 留下错误短句，没有完整的上游错误体或请求地址。
    error = APIError(_RUN96_ERROR, request=Request("POST", "/chat/completions"), body=None)
    assert model_transport_failure_kind(error) == "upstream_transient"
    assert _agent_failure_kind(error) == "upstream_transient"
    assert _is_retryable_agent_error(error)
    assert safe_exception_evidence(error) == [{"error_type": "APIError", "stream_error_reason": "upstream_overloaded"}]
    assert "模型服务暂时过载" in safe_transport_message(error)
    assert _RUN96_ERROR not in safe_transport_message(error)


def test_reset_run2_peer_disconnect_is_retryable_through_sdk_tool_wrapper():
    # 2026-11-24 重置后的 Run2 / node 475 第三批生成，持久化了实际传输层异常。
    error = RemoteProtocolError("peer closed connection without sending complete message body (incomplete chunked read)")
    wrapper = UserError("Error running tool")
    wrapper.__cause__ = error
    recovered = unwrap_sdk_execution_error(wrapper)
    assert recovered is error and _is_retryable_agent_error(recovered)
    assert _agent_failure_kind(recovered) == "connection"
    assert safe_exception_evidence(recovered) == [{"error_type": "RemoteProtocolError", "transport_failure_kind": "connection"}]
    assert "模型响应连接中断" in safe_transport_message(recovered)


def test_bare_api_error_requires_observed_stream_frame_for_retry():
    # 复用 Run96 已获知的错误文本局部，验证实际 SDK 流读取边界，而非按文字猜测故障。
    error = APIError(_RUN96_ERROR.split(". ", 1)[1], request=Request("POST", "/chat/completions"), body=None)

    class RecordedSDKError:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise error

    assert not _is_retryable_agent_error(error)
    with pytest.raises(APIError) as stopped:
        asyncio.run(anext(_UsageObservedStream(RecordedSDKError(), None)))
    assert stopped.value is error and _is_retryable_agent_error(error)
    assert _agent_failure_kind(error) == "upstream_transient"
    assert safe_exception_evidence(error) == [{
        "error_type": "APIError",
        "stream_error_reason": "upstream_stream_interrupted",
        "stream_message_sha256": hashlib.sha256(error.message.encode("utf-8")).hexdigest(),
    }]


def test_sse_retry_requires_explicit_overload_evidence_and_keeps_run47_payment_terminal():
    request = Request("POST", "/chat/completions")
    # 宽泛的建议取自同一真实错误，单独出现仍不足以判断为过载。
    unknown = APIError(_RUN96_ERROR.split(". ", 1)[1], request=request, body=None)
    assert model_transport_failure_kind(unknown) is None
    assert not _is_retryable_agent_error(unknown)
    assert safe_exception_evidence(unknown) == [{"error_type": "APIError"}]

    # Run47 / node 378 持久诊断记录实际状态 402，应用未保存原始响应正文。
    payment = APIStatusError("HTTP 402", response=Response(402, request=request), body=None)
    assert model_transport_failure_kind(payment) is None
    assert not _is_retryable_agent_error(payment)
    assert safe_exception_evidence(payment)[0]["http_status"] == 402
    assert "余额或支付额度不足" in safe_transport_message(payment)

    # Run94 第二批见证首次拒收的业务校验。
    business = OutputValidationError("动作或缺口须绑定该分支所据的原文短句")
    assert model_transport_failure_kind(business) is None
    assert _agent_failure_kind(business) == "output_validation"
