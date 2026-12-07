import { api } from '../../../utils/api';
import { isBenchmark } from './benchmark';
import { getAgentRun, getAgentRunSummary, parseAgentRunResponse } from '../../agent-platform/agentApi';
import type { AgentRun } from '../../agent-platform/types';
import { GENERATION_REQUIREMENT_KIND } from '../../agent-platform/types';
import { assertionLabels } from './types';
import type {
  DefectAnalysis,
  EvaluationSource,
  GeneratedTestCase,
  QualityMetrics,
  QualityReportPayload,
  RequirementBaseline,
  TestEvaluationArtifact,
} from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function hasExactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  const actualKeys = Object.keys(value);
  return actualKeys.length === keys.length
    && keys.every((key) => Object.prototype.hasOwnProperty.call(value, key));
}

function isRatio(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1;
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

const REPORT_SUMMARY_MAX_LENGTH = 1000;

function isBoundedText(value: unknown, maxLength: number): value is string {
  // 与后端 JSON Schema 一致，按 Unicode 字符计数，避免扩展汉字或 emoji 被重复计数。
  return typeof value === 'string' && value.length > 0 && Array.from(value).length <= maxLength;
}

function isTextList(value: unknown): value is string[] {
  return Array.isArray(value)
    && value.every((item) => typeof item === 'string' && item.trim().length > 0);
}

function isNullableRatio(value: unknown): value is number | null {
  return value === null || isRatio(value);
}

function isQualityMetrics(value: unknown): value is QualityMetrics {
  if (!isRecord(value) || !hasExactKeys(value, ['precision', 'recall', 'f1_score', 'coverage_jaccard'])) {
    return false;
  }
  return isNullableRatio(value.precision)
    && isNullableRatio(value.recall)
    && isNullableRatio(value.f1_score)
    && isNullableRatio(value.coverage_jaccard);
}

function isDefectAnalysis(value: unknown): value is DefectAnalysis {
  if (!isRecord(value) || !hasExactKeys(value, ['missing_points', 'hallucinations', 'modifications'])) {
    return false;
  }
  return isTextList(value.missing_points)
    && isTextList(value.hallucinations)
    && isTextList(value.modifications);
}

function isAssertionEvidence(value: unknown): boolean {
  return isRecord(value) && typeof value.verdict === 'string' && Object.prototype.hasOwnProperty.call(assertionLabels, value.verdict)
    && typeof value.case_id === 'string' && Array.isArray(value.steps)
    && value.steps.every(n => isNonNegativeInteger(n) && n > 0)
    && typeof value.fault === 'string' && value.fault.trim().length > 0;
}

function isRequirementBaseline(value: unknown): value is RequirementBaseline {
  const keys = [
    'groups', 'requirement_points',
    'ai_requirement_gaps',
    'human_requirement_gaps',
    'ai_unanchored_points',
    'human_added_value',
    'both_missing_points',
    'covered_by_both',
    'generated_coverage_count',
    'modified_coverage_count',
    'generated_coverage_rate',
    'modified_coverage_rate',
    'summary',
  ];
  if (!isRecord(value)) return false;
  const invalid = value.invalid_cases;
  if (invalid !== undefined) {
    keys.push('invalid_cases');
    if (!isRecord(invalid) || !isTextList(invalid.generated_case_ids) || !isTextList(invalid.manual_refs)) return false;
  }
  if (!hasExactKeys(value, keys)) return false;
  return Array.isArray(value.groups) && value.groups.every((g) =>
    isRecord(g) && typeof g.point === 'string' && typeof g.reason === 'string'
    && typeof g.excluded === 'boolean' && typeof g.difference === 'string'
    && ['full', 'partial', 'missing'].includes(String(g.agent))
    && ['full', 'partial', 'missing'].includes(String(g.manual))
    && (g.assertion === undefined || isAssertionEvidence(g.assertion))
    && isTextList(g.case_ids) && isTextList(g.manual_refs))
    && isTextList(value.requirement_points)
    && isTextList(value.ai_requirement_gaps)
    && isTextList(value.human_requirement_gaps)
    && isTextList(value.ai_unanchored_points)
    && isTextList(value.human_added_value)
    && isTextList(value.both_missing_points)
    && isTextList(value.covered_by_both)
    && isNonNegativeInteger(value.generated_coverage_count)
    && isNonNegativeInteger(value.modified_coverage_count)
    && isNullableRatio(value.generated_coverage_rate)
    && isNullableRatio(value.modified_coverage_rate)
    && isBoundedText(value.summary, REPORT_SUMMARY_MAX_LENGTH);
}

function isCaseSetQuality(value: unknown): boolean {
  if (!isRecord(value) || !isNonNegativeInteger(value.total) || !isNonNegativeInteger(value.valid)) return false;
  return Array.isArray(value.invalid) && value.invalid.length + value.valid === value.total
    && value.invalid.every(row => isRecord(row) && isBoundedText(row.ref, 200) && isBoundedText(row.reason, 200));
}

function isCaseComparison(value: unknown): boolean {
  if (!isRecord(value) || !Array.isArray(value.matches) || !Array.isArray(value.redundant)) return false;
  return value.matches.every(row => isRecord(row) && isBoundedText(row.ref, 200) && isTextList(row.manual_refs))
    && value.redundant.length <= value.matches.length
    && value.redundant.every(row => isRecord(row) && isBoundedText(row.ref, 200)
      && isBoundedText(row.reason, 200) && isTextList(row.covered_by) && row.covered_by.length > 0);
}

function isQualityReportPayload(value: unknown): value is QualityReportPayload {
  if (!isRecord(value)) return false;
  const keys = ['metrics', 'defect_analysis', 'requirement_baseline', 'summary'];
  if (value.benchmark !== undefined) {
    keys.push('benchmark');
    if (!isBenchmark(value.benchmark)) return false;
  }
  if (value.quality !== undefined) {
    keys.push('quality');
    const quality = value.quality;
    if (!isRecord(quality) || !isCaseSetQuality(quality.generated)
      || (quality.manual !== null && !isCaseSetQuality(quality.manual))
      || (quality.comparison != null && !isCaseComparison(quality.comparison))
      || !isRecord(quality.explanations)
      || !hasExactKeys(quality.explanations, ['validity', 'coverage', 'redundancy'])
      || !Object.values(quality.explanations).every(note => isBoundedText(note, 200))) return false;
  }
  if (!hasExactKeys(value, keys)) return false;
  return isQualityMetrics(value.metrics)
    && isDefectAnalysis(value.defect_analysis)
    && isRequirementBaseline(value.requirement_baseline)
    && isBoundedText(value.summary, REPORT_SUMMARY_MAX_LENGTH);
}

function isGeneratedTestCase(value: unknown): value is GeneratedTestCase {
  if (!isRecord(value)) return false;
  return typeof value.case_id === 'string'
    && typeof value.title === 'string'
    && typeof value.module === 'string'
    && (value.priority == null || value.priority === 'P0' || value.priority === 'P1' || value.priority === 'P2')
    && Array.isArray(value.preconditions)
    && value.preconditions.every((item) => typeof item === 'string')
    && Array.isArray(value.steps)
    && value.steps.every((step) => isRecord(step)
      && typeof step.action === 'string' && typeof step.expected === 'string')
    && typeof value.test_input === 'string';
}

export function readTestEvaluationArtifact(
  run: AgentRun, sourceRunId: number, evaluationRunId?: number,
): TestEvaluationArtifact | null {
  const artifacts = run.run_context.artifacts;
  const artifact = isRecord(artifacts) ? artifacts.test_evaluation : null;
  return parseEvaluation(isRecord(artifact) ? { ...artifact, evaluation_round: run.evaluation_round,
    independent_gold: run.input_payload.independent_gold ?? artifact.independent_gold } : artifact,
    run.project_id, sourceRunId, evaluationRunId);
}

function parseEvaluation(evaluation: unknown, projectId: number, sourceRunId: number, evaluationRunId?: number): TestEvaluationArtifact | null {
  if (evaluation == null) return null;
  if (!isRecord(evaluation)
    || evaluation.project_id !== projectId
    || evaluation.source_run_id !== sourceRunId
    || !isNonNegativeInteger(evaluation.evaluation_run_id) || evaluation.evaluation_run_id < 1
    || !isNonNegativeInteger(evaluation.evaluation_round) || evaluation.evaluation_round < 1
    || (evaluationRunId !== undefined && evaluation.evaluation_run_id !== evaluationRunId)
    || typeof evaluation.reference_content !== 'string'
    || !isQualityReportPayload(evaluation.evaluation)
    || !isRecord(evaluation.upload)
    || typeof evaluation.upload.filename !== 'string'
  ) throw new Error('质量评估产物格式或运行身份无效');
  return {
    independent_gold: isRecord(evaluation.independent_gold) && typeof evaluation.independent_gold.version === 'string'
      && Array.isArray(evaluation.independent_gold.points)
      ? { version: evaluation.independent_gold.version, points: evaluation.independent_gold.points } : null,
    source_run_id: sourceRunId,
    evaluation_run_id: evaluation.evaluation_run_id,
    evaluation_round: evaluation.evaluation_round,
    reference_content: evaluation.reference_content,
    evaluation: evaluation.evaluation,
    upload: { filename: evaluation.upload.filename },
  };
}

export async function fetchEvaluationSource(projectId: number, documentId: number, generationNumber?: number, round?: number): Promise<EvaluationSource | null> {
  const params = new URLSearchParams({ project_id: String(projectId), requirement_doc_id: String(documentId),
    requirement_source_kind: GENERATION_REQUIREMENT_KIND });
  if (generationNumber !== undefined) params.set('generation_number', String(generationNumber));
  if (round !== undefined) params.set('evaluation_round', String(round));
  const { source } = await api.get<{ source: unknown }>(`/api/evaluation/source?${params}`);
  if (source === null && generationNumber === undefined) return null;
  if (!isRecord(source) || source.project_id !== projectId || source.document_id !== documentId
    || !isNonNegativeInteger(source.run_id)
    || !isNonNegativeInteger(source.generation_number) || source.generation_number < 1
    || (generationNumber !== undefined && source.generation_number !== generationNumber)
    || typeof source.requirement !== 'string' || !Array.isArray(source.cases)
    || !source.cases.every(isGeneratedTestCase)) {
    throw new Error('生成用例或需求来源与本次选择不一致');
  }
  const rounds = source.evaluation_rounds;
  if (rounds !== undefined && (!Array.isArray(rounds) || !rounds.every(item =>
    isRecord(item) && isNonNegativeInteger(item.round) && item.round > 0 && typeof item.status === 'string'))) {
    throw new Error('评测轮次清单格式无效');
  }
  const evaluation = parseEvaluation(source.evaluation, projectId, source.run_id);
  if (round !== undefined && (evaluation ? evaluation.evaluation_round !== round :
    !rounds?.some(row => row.round === round && row.status !== 'success'))) throw new Error('历史报告与选定的评测轮次不一致');
  return { project_id: projectId, document_id: documentId, run_id: source.run_id, generation_number: source.generation_number, requirement: source.requirement,
    cases: source.cases, evaluation_rounds: rounds ?? [], evaluation };
}

export async function evaluateTestCasesRequest(formData: FormData): Promise<{ run: AgentRun }> {
  return parseAgentRunResponse(
    await api.upload<unknown>('/api/evaluate-test-cases', formData),
    '创建测试用例评估运行响应',
  );
}

export async function waitForEvaluation(
  projectId: number, sourceRunId: number, evaluationId: number, isActive: () => boolean,
): Promise<TestEvaluationArtifact | null> {
  for (let attempt = 0; attempt < 600 && isActive(); attempt++) {
    await new Promise(resolve => window.setTimeout(resolve, 2000));
    if (!isActive()) return null;
    const { run: status } = await getAgentRunSummary(evaluationId);
    if (status.project_id !== projectId) throw new Error('评测项目不匹配');
    if (['failed', 'cancelled'].includes(status.status)) throw new Error(status.error_message || '评测运行已终止');
    if (status.status !== 'success') continue;
    const { run: completed } = await getAgentRun(evaluationId);
    const result = readTestEvaluationArtifact(completed, sourceRunId, evaluationId);
    if (!result) throw new Error('评测运行缺少用例质量报告');
    return result;
  }
  if (!isActive()) return null;
  throw new Error('等待评测超时，请稍后重新载入生成稿查看结果');
}

type ComparisonScope = {
  project_id: number; requirement_doc_id: number; baseline_run_id: number; candidate_run_id: number;
  candidate_evaluation_id: number;
};

export async function fetchEvaluationComparison(scope: ComparisonScope, baselineEvaluationId?: number) {
  const params = new URLSearchParams(Object.entries(scope).map(([key, value]) => [key, String(value)]));
  if (baselineEvaluationId !== undefined) params.set('baseline_evaluation_id', String(baselineEvaluationId));
  const result = await api.get<unknown>(`/api/evaluation/comparison?${params}`);
  if (!isRecord(result) || typeof result.comparable !== 'boolean' || !isTextList(result.baseline_groups)
    || (result.detail !== null && typeof result.detail !== 'string')) throw new Error('版本对比数据格式无效');
  return {
    comparable: result.comparable,
    detail: result.detail,
    baselineGroups: result.baseline_groups,
    baseline: parseEvaluation(result.baseline, scope.project_id, scope.baseline_run_id, baselineEvaluationId),
    candidate: parseEvaluation(result.candidate, scope.project_id, scope.candidate_run_id, scope.candidate_evaluation_id),
  };
}

export async function startComparisonEvaluation(scope: ComparisonScope, targetRunId: number, groups: string[]) {
  return parseAgentRunResponse(
    await api.post<unknown>('/api/evaluation/comparison/evaluate', { ...scope, target_run_id: targetRunId, baseline_groups: groups }),
    '创建版本对比评测运行响应',
  );
}
