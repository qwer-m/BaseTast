export type Metric = { numerator: number; denominator: number; value: number | null };

export type BenchmarkCase = {
  case_id: string;
  validity_status: string;
  reason_code: string;
  reason: string;
  evidence: Array<{ source_type: string; source_id: string; source_excerpt: string }>;
  redundancy_status: string;
  retained_by: string[];
  targets: Array<{ id: string; goal: string; step: number; cluster: string; related_case_ids: string[]; reason: string; unresolved: boolean }>;
  human_review_status: string;
  human_review_reason?: string;
  manual_refs: string[];
  expression: { levels: number[]; defects: string[]; reason: string; score: number | null };
  priority: { assigned: string | null; acceptable: string[]; reason: string; status: string; penalty: number | null };
};

export type Benchmark = {
  version: string;
  status: string;
  completion: Metric;
  metrics: Record<string, Metric>;
  cases: BenchmarkCase[];
  revision_mapping: Array<{ manual_ref: string | null; case_ids: string[]; change_types: string[]; reason: string }>;
  requirement_groups: { full: number; partial: number; missing: number; total: number };
  config: Record<string, unknown>;
  diagnostics?: Record<string, unknown>;
  gold: {
    version: string | null; content_hash: string | null; status: string;
    metrics: Record<string, { numerator: number; denominator: number; rate: number | null }>;
    scenarios: Array<{ id: string; point_id: string; title: string; context: string; objectives: string[];
      applicable: boolean; exclusion_reason: string; status: string; case_ids: string[]; gaps: string[]; reason: string;
      evidence: Array<{ objective: number; case_id: string; step: number; source_excerpt: string }> }>;
  };
};

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const isFiniteNumber = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const isNullableNumber = (v: unknown) => v === null || isFiniteNumber(v);
const strings = (v: unknown) => Array.isArray(v) && v.every(item => typeof item === 'string');
const isMetric = (v: unknown) => isObject(v) && isFiniteNumber(v.numerator) && isFiniteNumber(v.denominator)
  && v.denominator >= 0 && isNullableNumber(v.value);

function isBenchmarkCase(v: unknown): boolean {
  if (!isObject(v)) return false;
  const ex = v.expression;
  const pr = v.priority;
  return ['case_id', 'validity_status', 'reason_code', 'reason', 'redundancy_status', 'human_review_status']
    .every(k => typeof v[k] === 'string')
    && Array.isArray(v.evidence) && v.evidence.every(e => isObject(e) && typeof e.source_type === 'string'
      && typeof e.source_id === 'string' && typeof e.source_excerpt === 'string')
    && Array.isArray(v.targets) && v.targets.every(t => isObject(t) && typeof t.goal === 'string' && strings(t.related_case_ids))
    && strings(v.retained_by) && strings(v.manual_refs)
    && isObject(ex) && Array.isArray(ex.levels) && strings(ex.defects) && typeof ex.reason === 'string' && isNullableNumber(ex.score)
    && isObject(pr) && strings(pr.acceptable) && typeof pr.reason === 'string' && typeof pr.status === 'string'
    && (pr.assigned === null || typeof pr.assigned === 'string') && isNullableNumber(pr.penalty);
}

export function isBenchmark(v: unknown): v is Benchmark {
  return isObject(v) && typeof v.version === 'string' && typeof v.status === 'string' && isMetric(v.completion)
    && isObject(v.metrics) && Object.values(v.metrics).every(isMetric)
    && Array.isArray(v.cases) && v.cases.every(isBenchmarkCase)
    && Array.isArray(v.revision_mapping) && v.revision_mapping.every(r => isObject(r)
      && (r.manual_ref === null || typeof r.manual_ref === 'string') && strings(r.case_ids) && strings(r.change_types) && typeof r.reason === 'string')
    && isObject(v.requirement_groups) && Object.values(v.requirement_groups).every(isFiniteNumber)
    && isObject(v.config) && isObject(v.gold) && typeof v.gold.status === 'string'
    && isObject(v.gold.metrics) && Object.values(v.gold.metrics).every(m =>
      isObject(m) && isFiniteNumber(m.numerator) && isFiniteNumber(m.denominator) && isNullableNumber(m.rate))
    && Array.isArray(v.gold.scenarios) && v.gold.scenarios.every(s => isObject(s) && typeof s.id === 'string'
      && strings(s.objectives) && strings(s.case_ids) && strings(s.gaps) && Array.isArray(s.evidence));
}

export const statusLabels: Record<string, string> = {
  complete: '评测完成', incomplete: '评测未完成', degraded: '部分评测完成',
  VALID: '有效', INVALID: '无效', UNDETERMINED: '无法判定',
  UNIQUE: '独立', REDUNDANT: '整条冗余', PARTIALLY_REDUNDANT: '部分冗余', NOT_APPLICABLE: '不适用',
  ACCEPTED: '已采纳', MODIFIED: '修改后采纳', SKIPPED: '人工 SKIP', REJECTED: '已拒绝', UNREVIEWED: '未复核',
  MATCHED: '分配合理', OVER_PRIORITIZED: '优先级过高', UNDER_PRIORITIZED: '优先级过低',
  SEVERELY_UNDER_PRIORITIZED: '严重低估风险', MISSING_PRIORITY: '缺少优先级',
  FULLY_COVERED: '完整覆盖', PARTIALLY_COVERED: '部分覆盖', NOT_COVERED: '未覆盖',
  INCOMPLETE: '技术评测未完成',
};
const pct = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });
const decimal = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 });
export const percentage = (v: number | null | undefined) => v == null ? 'N/A' : pct.format(v);
export const score = (v: number | null | undefined) => v == null ? 'N/A' : decimal.format(v) + ' 分';
export const label = (v: string) => statusLabels[v] ?? v;
