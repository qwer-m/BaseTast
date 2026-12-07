import { useId, useState } from 'react';
import { Tab, Tabs } from 'react-bootstrap';
import {
  assertionLabels,
  type CaseSetQuality,
  type EvaluationSource,
  type GeneratedTestCase,
  type RequirementBaseline,
  type TestEvaluationArtifact,
} from './state/types';

type CoverageGroup = RequirementBaseline['groups'][number];

export const coverageVerdictLabels = {
  full: '完整覆盖',
  partial: '部分覆盖',
  missing: '未覆盖',
  unclear: '待澄清',
  excluded: '跳过计分',
  unassessed: '暂无判定',
} as const;

export function getCoverageVerdict(group: CoverageGroup): keyof typeof coverageVerdictLabels {
  if (group.excluded) return 'excluded';
  if (group.assertion?.verdict === 'unclear_requirement') return 'unclear';
  return coverageVerdict(group.agent);
}

function coverageVerdict(value: string) {
  return value === 'full' || value === 'partial' || value === 'missing' ? value : 'unassessed';
}

const differenceLabels: Record<string, string> = {
  missing_points: '人工补足遗漏', modifications: '逻辑修正', hallucinations: '缺少需求依据',
};
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });

type OverviewProps = {
  artifact: TestEvaluationArtifact | null;
  reviewedCount: number | null;
  adoptedCount: number;
  caseCount: number | null;
};

export function CoverageOverview({ artifact, reviewedCount, adoptedCount, caseCount }: OverviewProps) {
  const tabsId = useId();
  const baseline = artifact?.evaluation.requirement_baseline;
  const scoredCount = baseline?.requirement_points.length ?? 0;
  const hasManual = Boolean(artifact?.reference_content?.trim());
  const quality = artifact?.evaluation.quality;
  const comparison = quality?.comparison;
  const hasReviews = reviewedCount !== null && reviewedCount > 0;
  const legacyCoverageNote = baseline?.groups.find(group => !group.excluded && group.agent !== 'full')?.reason;

  const suites = [
    { name: '生成稿', result: quality?.generated, covered: baseline?.generated_coverage_count,
      skipped: baseline?.invalid_cases?.generated_case_ids.length },
    ...(hasManual ? [{ name: '人工稿', result: quality?.manual, covered: baseline?.modified_coverage_count,
      skipped: baseline?.invalid_cases?.manual_refs.length }] : []),
  ];
  const metrics = [
    { key: 'validity', title: '有效率', formula: '有效用例 ÷ 全部用例' },
    { key: 'coverage', title: '覆盖率', formula: '完整覆盖的需求组 ÷ 本轮适用的需求组' },
    { key: 'redundancy', title: '冗余率', formula: '对照人工稿后可删减的生成用例 ÷ 有效生成用例' },
  ] as const;

  return <Tabs id={tabsId} defaultActiveKey="validity" className="coverage-metric-tabs" aria-label="用例质量指标" transition={false}>
    {metrics.map(metric => {
      const note = metric.key === 'redundancy' && comparison === undefined
        ? undefined
        : quality?.explanations[metric.key];
      return <Tab key={metric.key} eventKey={metric.key} title={metric.title} tabIndex={0}>
        <p className="coverage-metric-formula">{metric.formula}</p>
        <dl className="coverage-overview">
          {metric.key === 'redundancy' ? <div className="coverage-overview-stat">
            <dt>生成稿对照人工稿</dt>
            <dd>
              <strong className="coverage-overview-value">{comparison
                ? percent.format(comparison.redundant.length / comparison.matches.length) : '—'}</strong>
              {comparison && <>
                <small>{comparison.redundant.length} / {comparison.matches.length} 条有效生成用例可删减</small>
                <small>{comparison.matches.filter(row => row.manual_refs.length > 0).length} 条生成用例已对齐人工稿</small>
              </>}
            </dd>
          </div> : suites.map(suite => {
            const { count, total, detail } = metricCounts(metric.key, suite.result, suite.covered, scoredCount);
            return <div className="coverage-overview-stat" key={suite.name}>
              <dt>{suite.name}</dt>
              <dd>
                <strong className="coverage-overview-value">{total && count !== undefined ? percent.format(count / total) : '—'}</strong>
                {detail && <small>{detail}</small>}
                {metric.key === 'validity' && Boolean(suite.skipped) && <small>
                  {suite.name === '生成稿' ? `${suite.skipped} 条用例与人工 SKIP 内容一致，计入无效` : `${suite.skipped} 条 SKIP 已计入无效`}
                </small>}
              </dd>
            </div>;
          })}
        </dl>
        <div className="coverage-metric-explanation">
          {note ? <><strong>AI 判定说明</strong><p>{note}</p></>
            : metric.key === 'coverage' && legacyCoverageNote ? <><strong>已有评测依据</strong><p>{legacyCoverageNote}</p></>
            : metric.key === 'redundancy' && artifact ? <p>这份报告没有两稿对照判定，可评测当前版本。</p>
            : <p>{artifact ? '这份报告没有该指标的判定说明，可评测当前版本。' : '评测完成后显示分数和判定说明。'}</p>}
          {metric.key === 'validity' && hasReviews && <small>
            人工复核已采用 {adoptedCount} / {reviewedCount} 条
            {caseCount !== null && `，生成稿共 ${caseCount} 条`}
          </small>}
        </div>
      </Tab>;
    })}
  </Tabs>;
}

function metricCounts(
  metric: 'validity' | 'coverage',
  result: CaseSetQuality | null | undefined,
  covered: number | undefined,
  scoredCount: number,
) {
  if (metric === 'coverage') {
    return { count: covered, total: scoredCount,
      detail: covered === undefined ? '' : `${covered} / ${scoredCount} 组 · ${scoredCount - covered} 组未完整覆盖` };
  }
  if (!result) return { count: undefined, total: undefined, detail: '' };
  return { count: result.valid, total: result.total,
    detail: `${result.valid} / ${result.total} 条 · ${result.invalid.length} 条无效` };
}

type EvidenceProps = {
  source: EvaluationSource | null;
  artifact: TestEvaluationArtifact | null;
};

type Filter = 'all' | 'gaps' | 'unclear' | 'changes' | 'excluded';

export function CoverageEvidence({ source, artifact }: EvidenceProps) {
  const filterId = useId();
  const [filter, setFilter] = useState<Filter>('all');
  if (!artifact) return <p>评测完成后显示逐组覆盖依据。</p>;

  const baseline = artifact.evaluation.requirement_baseline;
  const hasManual = Boolean(artifact.reference_content?.trim());
  const activeFilter = hasManual || filter !== 'changes' ? filter : 'all';
  const boundSource = source?.run_id === artifact.source_run_id ? source : null;
  const cases = new Map(boundSource?.cases.map(testCase => [testCase.case_id, testCase]));
  const visible = baseline.groups.filter(group => {
    const verdict = getCoverageVerdict(group);
    switch (activeFilter) {
      case 'gaps': return verdict !== 'excluded' && verdict !== 'full';
      case 'unclear': return verdict === 'unclear';
      case 'changes': return verdict !== 'excluded' && (group.difference !== 'none' || group.agent !== group.manual);
      case 'excluded': return verdict === 'excluded';
      default: return true;
    }
  });

  return <div>
    <label htmlFor={filterId}>筛选需求覆盖</label>
    <select id={filterId} className="form-select form-select-sm mb-2 w-auto" value={activeFilter}
      onChange={event => setFilter(event.target.value as Filter)}>
      <option value="all">全部需求组</option>
      <option value="gaps">未完整覆盖</option>
      <option value="unclear">待澄清</option>
      {hasManual && <option value="changes">与人工参考稿的差异</option>}
      <option value="excluded">跳过计分</option>
    </select>
    {visible.length > 0 ? <div className="table-responsive benchmark-coverage-rows" role="region" aria-label="逐组需求覆盖" tabIndex={0}>
      <table className="table table-sm align-middle small">
        <caption className="visually-hidden">逐组需求覆盖判定与用例步骤依据</caption>
        <thead><tr>
          <th scope="col">需求组</th>
          <th scope="col">模型初评</th>
          {hasManual && <th scope="col">人工参考稿</th>}
          <th scope="col">评审证据</th>
        </tr></thead>
        <tbody>{visible.map(group => {
          const verdict = getCoverageVerdict(group);
          const assertionCase = group.assertion ? cases.get(group.assertion.case_id) : undefined;
          return <tr key={group.point}>
            <th scope="row">{group.point}</th>
            <td>
              {coverageVerdictLabels[verdict]}
              {group.case_ids.length > 0 && <div className="text-muted">{group.case_ids.join('、')}</div>}
            </td>
            {hasManual && <td>
              {coverageVerdictLabels[verdict === 'excluded' ? verdict : coverageVerdict(group.manual)]}
              {group.manual_refs.length > 0 && <div className="text-muted">{group.manual_refs.join('、')}</div>}
            </td>}
            <td><details>
              <summary aria-label={`查看依据，${group.point}`}>查看依据</summary>
              <CoverageGroupEvidence group={group} testCase={assertionCase} hasManual={hasManual} />
            </details></td>
          </tr>;
        })}</tbody>
      </table>
    </div> : <p role="status">没有符合筛选条件的需求组。</p>}
    {baseline.summary && <details><summary>模型评审摘要</summary><p>{baseline.summary}</p></details>}
    {boundSource?.requirement && <details><summary>本次评测的需求正文</summary>
      <p className="text-break" style={{ whiteSpace: 'pre-wrap' }}>{boundSource.requirement}</p>
    </details>}
  </div>;
}

function CoverageGroupEvidence({ group, testCase, hasManual }: {
  group: CoverageGroup;
  testCase: GeneratedTestCase | undefined;
  hasManual: boolean;
}) {
  const assertion = group.assertion;
  const difference = hasManual ? differenceLabels[group.difference] : undefined;
  const steps = assertion?.steps.flatMap(number => {
    const step = testCase?.steps[number - 1];
    return step ? [{ number, ...step }] : [];
  }) ?? [];

  return <>
    {difference && <strong>{difference}</strong>}
    {group.reason && <p>{group.reason}</p>}
    {assertion ? <>
      <p><strong>{assertionLabels[assertion.verdict]}</strong>　{assertion.fault}</p>
      {assertion.case_id && <p className="small">{assertion.case_id}{testCase && ` · ${testCase.title}`}</p>}
      {steps.length > 0 && <ol className="small ps-4">
        {steps.map(step => <li key={step.number} value={step.number}>
          <div><strong>操作</strong>　{step.action}</div>
          <div><strong>预期</strong>　{step.expected}</div>
        </li>)}
      </ol>}
    </> : <p className="text-muted">本次评测未记录该组的断言依据。</p>}
  </>;
}
