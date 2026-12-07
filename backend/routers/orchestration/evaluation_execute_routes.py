from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.authn.auth import get_current_user
from core.db.database import get_db
from core.db.model_defs import AgentEvaluationRound, AgentGenerationNumber, AgentNodeRun, AgentRun, AgentWorkflowDefinition, User
from core.processing.file_processing import is_image_filename, parse_file_bytes, parse_image_bytes_with_fallback
from core.processing.workflow import WorkflowKind, WorkflowStage, log_workflow_trace
from modules.agent_platform.evaluation_spreadsheet import evaluation_spreadsheet_reference
from modules.agent_platform.evaluation_gold import gold_hash, normalize_gold
from modules.agent_platform.run_repository import AgentRunRepository
from modules.agent_platform.sources import (
    DOCUMENT_SOURCE_KINDS, KNOWLEDGE_DOCUMENT_KIND, SourceSnapshot, document_generation_scope, persisted_source_snapshot,
)
from modules.agent_platform.serialization import serialize_run
from modules.agent_platform.test_case_evaluation import EvaluationAlreadyRunningError, create_test_case_evaluation_run
from modules.agent_platform.test_case_evaluation_feedback import evaluation_input_identity, evaluation_source_inputs
from modules.knowledge_base_components.document.offline_parse_support import validate_parsed_content
from routers.orchestration.evaluation_shared import get_owned_project, is_attachment_ocr_ok

router = APIRouter()


class ComparisonEvaluationRequest(BaseModel):
    project_id: int = Field(gt=0)
    requirement_doc_id: int = Field(gt=0)
    baseline_run_id: int = Field(gt=0)
    candidate_run_id: int = Field(gt=0)
    candidate_evaluation_id: int = Field(gt=0)
    target_run_id: int = Field(gt=0)
    baseline_groups: list[str] | None = None


@dataclass(frozen=True)
class ComparisonReport:
    run: AgentRun
    artifact: dict[str, Any]
    scorer_hash: str
    exclusions: dict[str, bool]

    @property
    def frozen_groups(self) -> list[str]:
        return self.run.input_payload["baseline_groups"]


def _generation_run(
    db: Session, project_id: int, user_id: int, run_id: int | None = None,
) -> AgentRun:
    query = db.query(AgentRun).join(AgentWorkflowDefinition).filter(
        AgentRun.project_id == project_id, AgentRun.user_id == user_id,
        AgentWorkflowDefinition.workflow_key == "test_generation",
        AgentRun.id == run_id,
    )
    run = query.first()
    if run is None:
        raise HTTPException(status_code=404, detail="当前项目中没有对应的生成运行")
    return run


def _frozen_document_source(run: AgentRun, document_id: int, kind: str | None = None) -> SourceSnapshot:
    snapshot = persisted_source_snapshot(run)
    if snapshot is None or snapshot.document_id != document_id or (kind is not None and snapshot.kind != kind):
        raise HTTPException(status_code=409, detail="该生成运行属于其他需求文档")
    return snapshot


def _evaluation_inputs(run: AgentRun, source: SourceSnapshot | None) -> tuple[str, list[dict[str, Any]]]:
    try:
        requirement, cases, snapshot = evaluation_source_inputs(run)
        if source is not None and source.document_id != snapshot.document_id:
            raise ValueError("该生成运行属于其他需求文档")
        if source is not None and source.content_hash != snapshot.content_hash:
            raise ValueError("该生成运行使用了这份需求文档的其他版本")
    except ValueError as error:
        raise HTTPException(status_code=409, detail=f"无法载入生成稿：{error}") from error
    return requirement, cases


def _public_evaluation(artifact: dict[str, Any], evaluation_round: int) -> dict[str, Any]:
    public = {key: artifact[key] for key in (
        "source_run_id", "evaluation_run_id", "project_id", "upload", "reference_content", "evaluation",
    )}
    return {**public, "evaluation_round": evaluation_round, "independent_gold": artifact.get("independent_gold")}


def _comparison_sources(
    db: Session, project_id: int, user_id: int, document_id: int, baseline_id: int, candidate_id: int,
) -> tuple[AgentRun, AgentRun, str, dict[int, list[dict[str, Any]]]]:
    get_owned_project(project_id, db, user_id)
    if baseline_id == candidate_id:
        raise HTTPException(status_code=422, detail="基准和候选必须选择不同的生成 Run")
    baseline = _generation_run(db, project_id, user_id, baseline_id)
    candidate = _generation_run(db, project_id, user_id, candidate_id)
    source = _frozen_document_source(baseline, document_id)
    _frozen_document_source(candidate, document_id, source.kind)
    baseline_requirement, baseline_cases = _evaluation_inputs(baseline, source)
    candidate_requirement, candidate_cases = _evaluation_inputs(candidate, source)
    if baseline_requirement != candidate_requirement:
        raise HTTPException(status_code=409, detail="两次生成的需求正文、补充说明或已确认口径不同，无法按同一需求比较")
    return baseline, candidate, candidate_requirement, {baseline.id: baseline_cases, candidate.id: candidate_cases}


def _comparison_report(db: Session, source: AgentRun, evaluation_id: int | None) -> ComparisonReport | None:
    if evaluation_id is None:
        latest = ((source.run_context or {}).get("artifacts") or {}).get("test_evaluation")
        evaluation_id = latest.get("evaluation_run_id") if isinstance(latest, dict) else None
        if type(evaluation_id) is not int:
            return None
    run = AgentRunRepository(db).get_owned_run(run_id=evaluation_id, user_id=source.user_id)
    if (run is None or run.project_id != source.project_id
        or (run.input_payload or {}).get("source_run_id") != source.id):
        raise HTTPException(status_code=404, detail="未找到属于该生成版本的评测 Run")
    if run.status != "success":
        return None
    artifact = ((run.run_context or {}).get("artifacts") or {}).get("test_evaluation")
    if (not isinstance(artifact, dict) or artifact.get("evaluation_run_id") != run.id
        or artifact.get("source_run_id") != source.id or artifact.get("project_id") != source.project_id
        or artifact.get("requirement") != run.input_payload.get("requirement")
        or artifact.get("reference_content") != run.input_payload.get("reference_content")):
        raise HTTPException(status_code=409, detail="评测报告与原始评测 Run 不一致")
    if artifact.get("independent_gold") != run.input_payload.get("independent_gold"):
        raise HTTPException(status_code=409, detail="评测报告与本轮独立人工基准快照不一致")
    try:
        identity = evaluation_input_identity(db, evaluation_run=run, source_run_id=source.id)
        groups = artifact["evaluation"]["requirement_baseline"]["groups"]
        exclusions = {group["point"]: group["excluded"] for group in groups}
        baseline = run.input_payload["baseline_groups"]
        if (not exclusions or len(exclusions) != len(groups)
            or (baseline and baseline != list(exclusions))
            or any(type(excluded) is not bool for excluded in exclusions.values())):
            raise ValueError("报告中的验收项或计分范围不完整")
        return ComparisonReport(
            run, _public_evaluation(artifact, run.evaluation_round), identity["evaluation_execution_contract_hash"], exclusions,
        )
    except (KeyError, LookupError, TypeError, ValueError) as error:
        raise HTTPException(status_code=409, detail=f"评测报告缺少可核对的冻结记录：{error}") from error


def _comparison_difference(baseline: ComparisonReport | None, candidate: ComparisonReport | None) -> str | None:
    if candidate is None:
        return "请先评测候选版本，确认验收清单"
    if baseline is None:
        return "基准版本尚无已完成的评测"
    benchmarks = [report.artifact["evaluation"].get("benchmark") or {} for report in (baseline, candidate)]
    if benchmarks[0].get("version") != benchmarks[1].get("version") or benchmarks[0].get("config") != benchmarks[1].get("config"):
        return "两份报告的指标定义或评分规则不同，无法直接比较生成质量"
    if gold_hash(baseline.run.input_payload.get("independent_gold")) != gold_hash(candidate.run.input_payload.get("independent_gold")):
        return "两份报告使用的独立人工基准版本或内容不同"
    if not candidate.frozen_groups or baseline.frozen_groups != candidate.frozen_groups:
        return "两份报告未使用同一份冻结的验收清单"
    if baseline.artifact["reference_content"] != candidate.artifact["reference_content"]:
        return "两份报告使用的人工参考材料不同"
    if not baseline.scorer_hash or baseline.scorer_hash != candidate.scorer_hash:
        return "两份报告的评测工作流或模型配置不同"
    if baseline.exclusions != candidate.exclusions:
        return "两份报告的计分范围不同，请核对人工参考中的跳过项"
    return None


@router.get("/evaluation/source")
def get_evaluation_source(
    project_id: int, requirement_doc_id: int, run_id: int | None = None, generation_number: int | None = None,
    evaluation_round: int | None = None,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
    requirement_source_kind: str = KNOWLEDGE_DOCUMENT_KIND,
):
    get_owned_project(project_id, db, current_user.id)
    if requirement_source_kind not in DOCUMENT_SOURCE_KINDS:
        raise HTTPException(status_code=422, detail="需求来源类型无效")
    if run_id is not None and generation_number is not None:
        raise HTTPException(status_code=422, detail="请只指定一种生成稿标识")
    if run_id is not None:
        run = _generation_run(db, project_id, current_user.id, run_id)
    else:
        query = db.query(AgentRun).join(AgentGenerationNumber, AgentGenerationNumber.run_id == AgentRun.id).filter(
            AgentRun.project_id == project_id, AgentRun.user_id == current_user.id, AgentRun.status == "success",
            AgentGenerationNumber.project_id == project_id,
            AgentGenerationNumber.source_key == document_generation_scope(requirement_source_kind, requirement_doc_id),
        )
        if generation_number is not None:
            query = query.filter(AgentGenerationNumber.number == generation_number)
        run = query.order_by(AgentGenerationNumber.number.desc()).first()
        if run is None:
            if generation_number is not None:
                raise HTTPException(status_code=404, detail="当前需求下没有对应编号的生成稿")
            return {"source": None}
    source = _frozen_document_source(run, requirement_doc_id, requirement_source_kind)
    requirement, cases = _evaluation_inputs(run, source)
    history = db.query(
        AgentEvaluationRound.round, AgentRun.id, AgentRun.status, AgentRun.error_message, AgentRun.current_node_key,
    ).select_from(AgentEvaluationRound).join(AgentRun, AgentRun.id == AgentEvaluationRound.run_id).filter(
        AgentEvaluationRound.source_run_id == run.id, AgentRun.project_id == project_id, AgentRun.user_id == current_user.id,
    ).order_by(AgentEvaluationRound.round.desc()).all()
    unfinished = [row.id for row in history if row.status != "success"]
    progress = {}
    stages = {}
    if unfinished:
        for run_key, node, completed, total in db.query(
            AgentNodeRun.run_id, AgentNodeRun.node_key,
            AgentNodeRun.output_payload["completed_count"].as_integer(),
            AgentNodeRun.output_payload["total_count"].as_integer(),
        ).filter(AgentNodeRun.run_id.in_(unfinished)).order_by(AgentNodeRun.id):
            stages[run_key] = node
            if node == "cases":
                progress[run_key] = (completed, total)
    rounds = [{
        "round": item.round, "status": item.status, "error": item.error_message or "",
        "stage": item.current_node_key or stages.get(item.id),
        "report_status": ("complete" if item.status == "success" else
                          "incomplete" if item.status in {"failed", "cancelled"} else "running"),
        "completed_batches": progress.get(item.id, (None, None))[0],
        "total_batches": progress.get(item.id, (None, None))[1],
    } for item in history]
    selected = next((item for item in history if item.round == evaluation_round), None) if evaluation_round is not None else next(
        (item for item in history if item.status == "success"), None,
    )
    if evaluation_round is not None and selected is None:
        raise HTTPException(status_code=404, detail="该生成稿没有指定的评测轮次")
    evaluation = None
    if selected and selected.status == "success":
        latest = (run.run_context or {}).get("artifacts", {}).get("test_evaluation")
        if isinstance(latest, dict) and latest.get("evaluation_run_id") == selected.id:
            evaluation = latest
        else:
            evaluation = db.query(AgentRun.run_context["artifacts"]["test_evaluation"]).filter(AgentRun.id == selected.id).scalar()
        if not isinstance(evaluation, dict) or evaluation.get("source_run_id") != run.id or evaluation.get("evaluation_run_id") != selected.id:
            raise HTTPException(status_code=409, detail="该轮报告与所选生成稿不一致")
    return {"source": {
        "project_id": project_id, "document_id": source.document_id, "run_id": run.id,
        "generation_number": run.generation_number,
        "evaluation_rounds": rounds,
        "requirement": requirement, "cases": cases,
        "evaluation": _public_evaluation(evaluation, selected.round) if evaluation else None,
    }}


@router.get("/evaluation/comparison")
def get_evaluation_comparison(
    project_id: int, requirement_doc_id: int, baseline_run_id: int, candidate_run_id: int,
    baseline_evaluation_id: int | None = None, candidate_evaluation_id: int | None = None,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    baseline, candidate, _, _ = _comparison_sources(
        db, project_id, current_user.id, requirement_doc_id, baseline_run_id, candidate_run_id,
    )
    baseline_report = _comparison_report(db, baseline, baseline_evaluation_id)
    candidate_report = _comparison_report(db, candidate, candidate_evaluation_id)
    detail = _comparison_difference(baseline_report, candidate_report)
    return {
        "baseline": baseline_report.artifact if baseline_report else None,
        "candidate": candidate_report.artifact if candidate_report else None,
        "comparable": detail is None,
        "detail": detail,
        "baseline_groups": (candidate_report.frozen_groups or list(candidate_report.exclusions)) if candidate_report else [],
    }


@router.post("/evaluation/comparison/evaluate", status_code=202)
def evaluate_comparison_version(
    request: ComparisonEvaluationRequest,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    _, candidate, requirement, cases = _comparison_sources(
        db, request.project_id, current_user.id, request.requirement_doc_id,
        request.baseline_run_id, request.candidate_run_id,
    )
    if request.target_run_id not in cases:
        raise HTTPException(status_code=422, detail="评测对象必须是本次对比的基准或候选版本")
    report = _comparison_report(db, candidate, request.candidate_evaluation_id)
    if report is None:
        raise HTTPException(status_code=409, detail="请先完成候选版本的评测")
    groups = request.baseline_groups
    if groups is not None:
        groups = [group.strip() for group in groups]
        if not groups or not all(groups) or len(groups) != len(set(groups)):
            raise HTTPException(status_code=422, detail="请提供非空且无重复的验收项清单")
    return _start_evaluation(
        db=db, project_id=request.project_id, user_id=current_user.id, run_id=request.target_run_id,
        requirement=requirement, generated_cases=cases[request.target_run_id],
        reference_content=report.artifact["reference_content"], upload=report.run.input_payload["upload"],
        baseline_groups=groups if groups is not None else report.frozen_groups or list(report.exclusions),
        independent_gold=report.run.input_payload.get("independent_gold"),
    )


@router.post("/evaluate-test-cases", status_code=202)
async def evaluate_test_cases(
    reference_content: str = Form(""),
    baseline_groups: str = Form("[]"),
    independent_gold: str | None = Form(None),
    disable_result_cache: bool = Form(False),
    project_id: int = Form(...),
    run_id: int = Form(...),
    requirement_doc_id: int | None = Form(None),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    get_owned_project(project_id, db, current_user.id)
    if (reference_content or "").strip() and file is not None:
        raise HTTPException(status_code=422, detail="人工最终用例只能选择填写文本或上传文件中的一种")

    try:
        groups = json.loads(baseline_groups)
        if (not isinstance(groups, list) or any(not isinstance(g, str) or not g.strip() for g in groups)
                or len(set(groups)) != len(groups)):
            raise ValueError
    except ValueError as error:
        raise HTTPException(status_code=422, detail="评测基线应为无重复的正文要求数组") from error
    try:
        gold = normalize_gold(independent_gold)
        if independent_gold is not None and gold is None:
            raise ValueError("已提供基准，须包含版本和场景")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=f"独立人工基准无效：{error}") from error

    run = _generation_run(db, project_id, current_user.id, run_id)
    source = _frozen_document_source(run, requirement_doc_id) if requirement_doc_id is not None else None
    requirement_text, generated_cases = _evaluation_inputs(run, source)
    final_reference = (reference_content or "").strip()
    upload_persist: dict[str, Any] = {
        "filename": "",
        "content_type": "",
        "size": 0,
        "ocr_source": "not_image",
        "ocr_ok": False,
        "cloud_fallback": False,
        "ocr_error": "",
    }
    if not final_reference and file is not None:
        filename = file.filename or ""
        raw_bytes = await file.read()
        upload_persist.update(
            filename=filename,
            content_type=file.content_type or "",
            size=len(raw_bytes),
        )
        if is_image_filename(filename):
            parsed, ocr_meta = parse_image_bytes_with_fallback(
                filename=filename,
                content_bytes=raw_bytes,
                db=db,
                user_id=current_user.id,
            )
            final_reference = parsed
            upload_persist["ocr_source"] = ocr_meta.get("ocr_source", "unknown")
            upload_persist["cloud_fallback"] = bool(ocr_meta.get("cloud_fallback", False))
            upload_persist["ocr_error"] = ocr_meta.get("error", "") or ocr_meta.get("local_ocr_error", "")
            if upload_persist["ocr_source"] not in {"local", "cloud"} or not is_attachment_ocr_ok(final_reference):
                raise HTTPException(status_code=422, detail="图片未识别到可用的人工用例，请重新上传或填写文本")
            upload_persist["ocr_ok"] = True
        elif filename.lower().endswith((".xls", ".xlsx")):
            try:
                final_reference = evaluation_spreadsheet_reference(filename, raw_bytes)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
        else:
            final_reference = parse_file_bytes(
                filename=filename,
                content_bytes=raw_bytes,
                db=db,
                user_id=current_user.id,
            )
        try:
            validate_parsed_content(final_reference)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    return _start_evaluation(
        db=db, project_id=project_id, user_id=current_user.id, run_id=run_id, requirement=requirement_text,
        generated_cases=generated_cases, reference_content=final_reference, upload=upload_persist,
        baseline_groups=groups, independent_gold=gold, disable_result_cache=disable_result_cache,
    )


def _start_evaluation(
    *, db: Session, project_id: int, user_id: int, run_id: int, requirement: str,
    generated_cases: list[dict[str, Any]], reference_content: str, upload: dict[str, Any],
    baseline_groups: list[str], independent_gold: dict | None = None, disable_result_cache: bool = False,
):
    try:
        evaluation_run = create_test_case_evaluation_run(
            db=db,
            project_id=project_id,
            user_id=user_id,
            source_run_id=run_id,
            requirement=requirement,
            generated_cases=generated_cases,
            reference_content=reference_content,
            upload=upload,
            baseline_groups=baseline_groups,
            independent_gold=independent_gold,
            disable_result_cache=disable_result_cache,
        )
    except EvaluationAlreadyRunningError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"用例 Agent 评测失败：{exc}") from exc

    log_workflow_trace(
        db=db,
        project_id=project_id,
        user_id=user_id,
        kind=WorkflowKind.EVALUATION,
        stage=WorkflowStage.EVALUATE,
        details={
            "action": "evaluate_test_cases",
            "source_run_id": run_id,
            "evaluation_run_id": evaluation_run.id,
        },
    )
    return {"run": serialize_run(evaluation_run)}
