"""针对同一份冻结需求生成、导入和核对测试点。"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Path, UploadFile
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from core.authn.auth import get_current_user
from core.db.database import get_db
from core.db.model_defs import User
from modules.agent_platform.evaluation_test_point_import import import_test_points
from modules.agent_platform.evaluation_test_point_receipts import (
    ReceiptIntegrityError, read_comparison_receipt, save_comparison_receipt,
)
from modules.agent_platform.evaluation_test_points import (
    TEST_POINT_COMPARISON_VERSION, PointComparisonMode, TestPointSubmissionError, compare_test_points, generate_test_points,
)
from modules.agent_platform.request_diagnostics import exception_chain
from modules.agent_platform.retry_policy import model_transport_failure_kind
from modules.agent_platform.sources import SourceSnapshot
from routers.orchestration.evaluation_execute_routes import _evaluation_inputs, _frozen_document_source, _generation_run
from routers.orchestration.evaluation_shared import get_owned_project

router = APIRouter(prefix="/evaluation/test-points")
logger = logging.getLogger(__name__)
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_MODEL_TRANSPORT_ERRORS = {
    "timeout": (504, "评审模型响应超时，尚未收到完整核对结果，请重试"),
    "rate_limit": (429, "评审模型请求被限流，请稍后重试"),
    "connection": (502, "评审模型连接中断，请重试"),
    "upstream_server": (502, "评审模型服务暂时异常，请重试"),
    "upstream_transient": (502, "评审模型响应中断，请重试"),
}


def _model_failure(error: Exception, default_message: str) -> HTTPException:
    for cause in exception_chain(error):
        transport = model_transport_failure_kind(cause)
        if transport in _MODEL_TRANSPORT_ERRORS:
            status, message = _MODEL_TRANSPORT_ERRORS[transport]
            return HTTPException(status_code=status, detail=message)
    return HTTPException(status_code=502, detail=default_message)


class TestPointScope(BaseModel):
    project_id: int = Field(gt=0)
    requirement_doc_id: int = Field(gt=0)
    run_id: int = Field(gt=0)
    mode: PointComparisonMode = PointComparisonMode.REQUIREMENT_COVERAGE


class TestPointItem(BaseModel):
    id: NonEmptyText
    title: NonEmptyText
    detail: str = ""
    requirement_excerpt: str = ""


class TestPointComparison(TestPointScope):
    ai_points: list[TestPointItem] = Field(min_length=1)
    manual_points: list[TestPointItem] = Field(min_length=1)


def _frozen_requirement(db: Session, scope: TestPointScope, user_id: int) -> tuple[str, SourceSnapshot]:
    get_owned_project(scope.project_id, db, user_id)
    run = _generation_run(db, scope.project_id, user_id, scope.run_id)
    source = _frozen_document_source(run, scope.requirement_doc_id)
    requirement, _ = _evaluation_inputs(run, source)
    return requirement, source


@router.post("/import")
async def import_test_point_file(
    file: UploadFile = File(...), current_user: User = Depends(get_current_user),
):
    try:
        return {"points": await run_in_threadpool(import_test_points, file.filename or "", await file.read())}
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/generate")
async def generate_requirement_test_points(
    request: TestPointScope, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    user_id = current_user.id
    requirement, _ = _frozen_requirement(db, request, user_id)
    try:
        points = await generate_test_points(
            requirement, db=db, user_id=user_id, project_id=request.project_id, run_id=request.run_id, mode=request.mode,
        )
    except TestPointSubmissionError as error:
        logger.warning("测试点提取未通过提交校验，来源运行 %s，%s", request.run_id, error)
        raise HTTPException(status_code=502, detail=str(error)) from error
    except Exception as error:
        logger.exception("生成测试点失败，来源运行 %s", request.run_id)
        raise _model_failure(error, "AI 未返回可用的测试点，请重试") from error
    return {"points": points, "mode": request.mode}


@router.post("/compare")
async def compare_requirement_test_points(
    request: TestPointComparison, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    user_id = current_user.id
    requirement, snapshot = _frozen_requirement(db, request, user_id)
    for points in (request.ai_points, request.manual_points):
        if len({point.id for point in points}) != len(points):
            raise HTTPException(status_code=422, detail="同一份测试点清单的编号不能重复")
    ai_points = [item.model_dump() for item in request.ai_points]
    manual_points = [item.model_dump() for item in request.manual_points]
    try:
        result = await compare_test_points(
            requirement, ai_points, manual_points,
            db=db, user_id=user_id, project_id=request.project_id, run_id=request.run_id, mode=request.mode,
        )
    except TestPointSubmissionError as error:
        logger.warning("测试点核对未通过提交校验，来源运行 %s，%s", request.run_id, error)
        raise HTTPException(status_code=502, detail=str(error)) from error
    except Exception as error:
        logger.exception("测试点核对失败，来源运行 %s", request.run_id)
        raise _model_failure(error, "测试点核对处理失败，请重试") from error
    try:
        receipt_id = save_comparison_receipt(
            db, user_id=user_id, project_id=request.project_id, run_id=request.run_id,
            requirement_doc_id=request.requirement_doc_id, requirement=requirement, source_snapshot=snapshot,
            ai_points=ai_points, manual_points=manual_points, result=result,
            comparison_version=TEST_POINT_COMPARISON_VERSION, mode=request.mode,
        )
    except SQLAlchemyError as error:
        logger.exception("测试点核对回执保存失败，来源运行 %s", request.run_id)
        raise HTTPException(status_code=503, detail="无法确认测试点核对回执已保存，请重新查询最新回执") from error
    return {**result, "mode": request.mode, "receipt_id": receipt_id}


def _read_receipt(db: Session, scope: TestPointScope, user_id: int, receipt_id: int | None = None):
    # 当前用户仍须拥有项目。回执以保存时的正文为准，文档后续修订不影响历史回读。
    get_owned_project(scope.project_id, db, user_id)
    try:
        return read_comparison_receipt(db, user_id=user_id, **scope.model_dump(), receipt_id=receipt_id)
    except ReceiptIntegrityError as error:
        logger.exception("测试点核对回执校验失败，来源运行 %s", scope.run_id)
        raise HTTPException(status_code=500, detail=str(error)) from error
    except SQLAlchemyError as error:
        logger.exception("测试点核对回执读取失败，来源运行 %s", scope.run_id)
        raise HTTPException(status_code=503, detail="核对回执暂时无法读取，请重试") from error


@router.get("/receipts/latest")
def latest_test_point_receipt(
    scope: Annotated[TestPointScope, Depends()], db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _read_receipt(db, scope, current_user.id)


@router.get("/receipts/{receipt_id}")
def get_test_point_receipt(
    receipt_id: Annotated[int, Path(gt=0)], scope: Annotated[TestPointScope, Depends()],
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    receipt = _read_receipt(db, scope, current_user.id, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="当前范围内没有该测试点核对回执")
    return receipt
