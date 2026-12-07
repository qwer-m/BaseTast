"""Evaluation router entrypoint."""

from fastapi import APIRouter

from routers.orchestration.evaluation_case_review_routes import router as case_review_router
from routers.orchestration.evaluation_execute_routes import router as execute_router
from routers.orchestration.evaluation_history_routes import router as history_router
from routers.orchestration.evaluation_test_point_routes import router as test_point_router

router = APIRouter(tags=["Evaluation"])
router.include_router(execute_router)
router.include_router(history_router)
router.include_router(case_review_router)
router.include_router(test_point_router)
