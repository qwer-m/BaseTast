from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.authn.auth import get_current_user
from core.db.database import get_db
from core.db.model_defs import AgentRun, AgentWorkflowDefinition, User
from modules.agent_platform.artifacts import set_run_artifact
from modules.agent_platform.run_repository import AgentRunRepository
from modules.agent_platform.test_case_evaluation_feedback import evaluation_source_inputs
from routers.orchestration.evaluation_shared import get_owned_project

router = APIRouter()

_ARTIFACT_KEY = "test_case_reviews"
CaseVerdict = Literal["adopt", "revise", "invalid"]


class CaseReviewUpdate(BaseModel):
    case_id: str
    verdict: CaseVerdict | None
    reason: str = Field(default="", max_length=1000)


class CaseReview(BaseModel):
    case_id: str
    verdict: CaseVerdict
    reason: str
    updated_at: str


class CaseReviewResult(BaseModel):
    run_id: int
    reviews: list[CaseReview]


def _review_run(
    db: Session, project_id: int, user_id: int, run_id: int, *, for_update: bool = False,
) -> tuple[AgentRun, list[str]]:
    get_owned_project(project_id, db, user_id)
    repo = AgentRunRepository(db)
    lookup = repo.get_run_for_update if for_update else repo.get_owned_run
    run = lookup(run_id=run_id, user_id=user_id)
    if run is None or run.project_id != project_id:
        raise HTTPException(status_code=404, detail="当前项目中没有这次生成运行")
    workflow = db.get(AgentWorkflowDefinition, run.workflow_definition_id)
    if workflow is None or workflow.workflow_key != "test_generation":
        raise HTTPException(status_code=404, detail="当前项目中没有这次生成运行")
    try:
        _, cases, _ = evaluation_source_inputs(run)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return run, [case["case_id"] for case in cases]


def _saved_reviews(run: AgentRun) -> dict[str, dict[str, Any]]:
    return (run.run_context or {}).get("artifacts", {}).get(_ARTIFACT_KEY, {})


def _result(run_id: int, case_ids: list[str], reviews: dict[str, dict[str, Any]]) -> CaseReviewResult:
    return CaseReviewResult(
        run_id=run_id,
        reviews=[CaseReview(case_id=case_id, **reviews[case_id]) for case_id in case_ids if case_id in reviews],
    )


@router.get("/evaluation/case-reviews", response_model=CaseReviewResult)
def get_case_reviews(
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseReviewResult:
    run, case_ids = _review_run(db, project_id, current_user.id, run_id)
    return _result(run_id, case_ids, _saved_reviews(run))


@router.put("/evaluation/case-reviews", response_model=CaseReviewResult)
def put_case_review(
    project_id: int,
    run_id: int,
    review: CaseReviewUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CaseReviewResult:
    run, case_ids = _review_run(db, project_id, current_user.id, run_id, for_update=True)
    if review.case_id not in case_ids:
        raise HTTPException(status_code=404, detail="生成产物中没有这条用例")

    saved = _saved_reviews(run)
    reviews = dict(saved)
    reason = review.reason.strip()
    previous = saved.get(review.case_id)
    if review.verdict is None:
        reviews.pop(review.case_id, None)
    elif previous is None or (previous["verdict"], previous["reason"]) != (review.verdict, reason):
        reviews[review.case_id] = {
            "verdict": review.verdict,
            "reason": reason,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    if reviews != saved:
        set_run_artifact(run, _ARTIFACT_KEY, reviews)
        db.commit()
    return _result(run_id, case_ids, reviews)
