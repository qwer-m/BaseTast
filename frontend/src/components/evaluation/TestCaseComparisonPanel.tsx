import { useEffect, useRef, useState, type FormEvent } from 'react';
import { getErrorText } from '../../utils/api';
import { coverageVerdictLabels, getCoverageVerdict } from './TestCaseEvaluationReport';
import { QualityComparison } from './HistoricalRoundComparison';
import { fetchEvaluationComparison, fetchEvaluationSource, startComparisonEvaluation, waitForEvaluation } from './state/evaluationService';
import type { EvaluationSource, RequirementBaseline, TestEvaluationArtifact } from './state/types';

type Comparison = Awaited<ReturnType<typeof fetchEvaluationComparison>>;
type CoverageGroup = RequirementBaseline['groups'][number];
type Props = {
  source: EvaluationSource | null;
  report: TestEvaluationArtifact | null;
  onBusyChange: (busy: boolean) => void;
  onCandidateEvaluated: (artifact: TestEvaluationArtifact) => void;
};

export function TestCaseComparisonPanel({ source, report, onBusyChange, onCandidateEvaluated }: Props) {
  const [runText, setRunText] = useState('');
  const [baseline, setBaseline] = useState<EvaluationSource | null>(null);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [checklist, setChecklist] = useState('');
  const [status, setStatus] = useState('');
  const [error, setError] = useState<{ text: string; field?: 'baseline' | 'checklist' } | null>(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const completedCandidate = useRef<{ evaluationId: number; checklist: string } | null>(null);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);

  const list = checklist.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const sameChecklist = list.length === comparison?.baselineGroups.length && list.every((item, i) => item === comparison.baselineGroups[i]);
  const loaded = baseline && comparison?.candidate?.evaluation_run_id === report?.evaluation_run_id;
  const resultReady = loaded && comparison?.comparable && sameChecklist;

  function scope(baseId: number, candidateEvaluationId: number, candidate: EvaluationSource) {
    return { project_id: candidate.project_id, requirement_doc_id: candidate.document_id, baseline_run_id: baseId,
      candidate_run_id: candidate.run_id, candidate_evaluation_id: candidateEvaluationId };
  }

  async function load(event: FormEvent) {
    event.preventDefault();
    if (!source || !report || busy) return;
    setError(null);
    setBaseline(null);
    setComparison(null);
    setChecklist('');
    completedCandidate.current = null;
    const id = Number(runText);
    if (!/^[1-9]\d*$/.test(runText) || !Number.isSafeInteger(id) || id === source.generation_number) {
      setError({ text: '请输入不同于候选版本的生成 Run 正整数编号。', field: 'baseline' });
      return;
    }
    setBusy(true);
    onBusyChange(true);
    setStatus('正在核对生成版本和历史评测…');
    try {
      const base = await fetchEvaluationSource(source.project_id, source.document_id, id);
      if (!base) throw new Error('基准 Run 缺少已交付的用例');
      const found = await fetchEvaluationComparison(scope(base.run_id, report.evaluation_run_id, source));
      if (!live.current) return;
      setBaseline(base);
      setComparison(found);
      setChecklist(found.baselineGroups.join('\n'));
    } catch (failure) {
      if (live.current) setError({ text: getErrorText(failure), field: 'baseline' });
    } finally {
      if (live.current) { setBusy(false); setStatus(''); onBusyChange(false); }
    }
  }

  async function evaluateBoth(event: FormEvent) {
    event.preventDefault();
    if (!source || !report || !baseline || busy) return;
    if (!list.length || new Set(list).size !== list.length) {
      setError({ text: '验收清单至少需要一项，各项文字应唯一。', field: 'checklist' });
      return;
    }
    setError(null);
    setBusy(true);
    onBusyChange(true);
    try {
      let selection = scope(baseline.run_id, report.evaluation_run_id, source);
      const previous = completedCandidate.current;
      if (previous?.evaluationId !== report.evaluation_run_id || previous?.checklist !== list.join('\n')) {
        setStatus(`正在提交候选 Run #${source.generation_number} 的评测…`);
        const { run } = await startComparisonEvaluation(selection, source.run_id, list);
        if (!live.current) return;
        setStatus(`正在评测候选版本 · 第 ${run.evaluation_round} 轮`);
        const artifact = await waitForEvaluation(source.project_id, source.run_id, run.id, () => live.current);
        if (!artifact || !live.current) return;
        completedCandidate.current = { evaluationId: artifact.evaluation_run_id, checklist: list.join('\n') };
        onCandidateEvaluated(artifact);
        setComparison(old => old && { ...old, comparable: false, candidate: artifact, baselineGroups: list });
        selection = scope(baseline.run_id, artifact.evaluation_run_id, source);
      }
      setStatus(`正在提交基准 Run #${baseline.generation_number} 的评测…`);
      const { run } = await startComparisonEvaluation(selection, baseline.run_id, list);
      if (!live.current) return;
      setStatus(`正在评测基准版本 · 第 ${run.evaluation_round} 轮`);
      const artifact = await waitForEvaluation(source.project_id, baseline.run_id, run.id, () => live.current);
      if (!artifact || !live.current) return;
      const found = await fetchEvaluationComparison(selection, artifact.evaluation_run_id);
      if (!live.current) return;
      setComparison(found);
      if (found.comparable) completedCandidate.current = null;
    } catch (failure) {
      if (live.current) setError({ text: getErrorText(failure) });
    } finally {
      if (live.current) { setBusy(false); setStatus(''); onBusyChange(false); }
    }
  }

  if (!source || !report) return <p>载入候选生成 Run 并完成评测后，可选择基准版本。</p>;
  return <div aria-busy={busy}>
    <p className="small text-muted">候选生成 Run #{source.generation_number} · 第 {report.evaluation_round} 轮评测</p>
    <form className="benchmark-binding benchmark-compare-binding" onSubmit={load}>
      <label htmlFor="benchmark-baseline-run">基准生成 Run 编号</label>
      <input id="benchmark-baseline-run" className="form-control" value={runText} inputMode="numeric" required autoComplete="off"
        aria-invalid={error?.field === 'baseline'} aria-describedby={error?.field === 'baseline' ? 'benchmark-compare-error' : undefined}
        disabled={busy} onChange={e => { setRunText(e.target.value); setBaseline(null); setError(null); }} />
      <button type="submit" className="btn btn-outline-primary btn-sm" disabled={busy}>载入基准</button>
    </form>
    {loaded && <form onSubmit={evaluateBoth}>
      <label htmlFor="benchmark-checklist">两版共用的验收清单（每行一项）</label>
      <textarea id="benchmark-checklist" aria-invalid={error?.field === 'checklist'}
        aria-describedby={error?.field === 'checklist' ? 'benchmark-checklist-help benchmark-compare-error' : 'benchmark-checklist-help'}
        rows={5} className="form-control" value={checklist} disabled={busy}
        onChange={e => { setChecklist(e.target.value); setError(null); }} />
      <p id="benchmark-checklist-help" className="small text-muted">初始清单来自候选报告，可按原文及已确认口径修订。开始后按此清单评测两个版本。</p>
      {!resultReady && <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !list.length}>按确认清单评测两版</button>}
      {!busy && comparison?.detail && <p className="small text-muted">{comparison.detail}</p>}
    </form>}
    {status && <p role="status">{status}</p>}
    {error && <p id="benchmark-compare-error" role="alert" className="text-danger">{error.text}</p>}
    {resultReady && baseline && comparison?.baseline && comparison.candidate && <>
      <QualityComparison prior={comparison.baseline} current={comparison.candidate}
        priorTitle={'基准 #' + baseline.generation_number} currentTitle={'候选 #' + source.generation_number} />
      <ComparisonEvidence baseline={baseline} candidate={source}
        baselineReport={comparison.baseline} candidateReport={comparison.candidate} /></>}
  </div>;
}

const ranks = { missing: 0, partial: 1, full: 2 };

function changeOf(previous: CoverageGroup, current: CoverageGroup) {
  const before = getCoverageVerdict(previous);
  const after = getCoverageVerdict(current);
  if (before === 'excluded' || after === 'excluded') return { label: '跳过计分', order: 4 };
  if (before === 'unclear' || after === 'unclear') return { label: '待澄清', order: 2 };
  if (before in ranks && after in ranks) {
    const change = ranks[after as keyof typeof ranks] - ranks[before as keyof typeof ranks];
    if (change < 0) return { label: '覆盖退步', order: 0 };
    if (change > 0) return { label: '覆盖改善', order: 1 };
  }
  return { label: '—', order: 3 };
}

function ComparisonEvidence({ baseline, candidate, baselineReport, candidateReport }: {
  baseline: EvaluationSource; candidate: EvaluationSource;
  baselineReport: TestEvaluationArtifact; candidateReport: TestEvaluationArtifact;
}) {
  const before = new Map(baselineReport.evaluation.requirement_baseline.groups.map(row => [row.point, row]));
  const rows = candidateReport.evaluation.requirement_baseline.groups.flatMap(current => {
    const previous = before.get(current.point);
    return previous ? [{ previous, current, change: changeOf(previous, current) }] : [];
  }).sort((a, b) => a.change.order - b.change.order);
  return <div className="table-responsive benchmark-coverage-rows mt-3" role="region" aria-label="逐项版本对比" tabIndex={0}>
    <table className="table table-sm align-top small">
      <thead><tr><th scope="col">验收项</th><th scope="col">变化</th>
        <th scope="col">基准 #{baseline.generation_number} · 第 {baselineReport.evaluation_round} 轮</th>
        <th scope="col">候选 #{candidate.generation_number} · 第 {candidateReport.evaluation_round} 轮</th></tr></thead>
      <tbody>{rows.map(({ previous, current, change }) => <tr key={current.point}>
        <th scope="row">{current.point}</th><td>{change.label}</td>
        <td><VersionEvidence group={previous} cases={baseline.cases} /></td>
        <td><VersionEvidence group={current} cases={candidate.cases} /></td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function VersionEvidence({ group, cases }: { group: CoverageGroup; cases: EvaluationSource['cases'] }) {
  const evidence = group.assertion;
  const witness = cases.find(row => row.case_id === evidence?.case_id);
  return <details>
    <summary>{coverageVerdictLabels[getCoverageVerdict(group)]}</summary>
    <p>{group.reason}</p>
    {evidence && <p>{evidence.fault}</p>}
    {witness && <p>{witness.case_id} · {witness.title}</p>}
    {witness && evidence?.steps.map(number => {
      const step = witness.steps[number - 1];
      return step && <p key={number}>步骤 {number} · {step.action}<br />预期：{step.expected}</p>;
    })}
  </details>;
}
