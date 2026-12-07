import { useEffect, useId, useState } from 'react';
import { getErrorText } from '../../utils/api';
import { fetchEvaluationSource } from './state/evaluationService';
import type { EvaluationRound, EvaluationSource, TestEvaluationArtifact } from './state/types';
import { percentage, score } from './state/benchmark';

const states: Record<string,string> = {failed:'评测失败',cancelled:'已取消',running:'正在评测',pending:'等待评测',waiting_approval:'等待确认'};
const stages: Record<string,string> = {
  prepare:'冻结评测输入', cases:'逐批用例评审', evaluate:'需求与基准覆盖评审', persist:'汇总与保存',
  targets:'原子目标归并', assemble:'整理有效用例与原子目标',
};
export function RoundProgress({ row }: { row: EvaluationRound }) {
  return <div role="status" className="benchmark-round-progress">
    <p>第 {row.round} 轮 · {states[row.status] ?? row.status}
      {row.stage && ' · ' + (stages[row.stage] ?? row.stage)}</p>
    {row.completed_batches != null && row.total_batches != null ?
      <p>用例评审批次 {row.completed_batches} / {row.total_batches} · 完成率 {percentage(row.total_batches ? row.completed_batches / row.total_batches : null)}</p>
      : <p className="small text-muted">本轮暂无可核对的批次完成率。</p>}
    {row.error && <details><summary>技术错误详情</summary><p className="text-danger text-break">{row.error}</p></details>}
  </div>;
}

function values(report: TestEvaluationArtifact) {
  const b = report.evaluation.benchmark;
  const legacy = report.evaluation.quality;
  const groups = report.evaluation.requirement_baseline;
  const valid = legacy?.generated;
  const compared = legacy?.comparison;
  return [
    percentage(b ? b.metrics.validity_rate?.value : valid?.total ? valid.valid / valid.total : null),
    percentage(b?.gold.metrics.scenario_coverage?.rate),
    percentage(groups.generated_coverage_rate),
    percentage(b ? b.metrics.case_redundancy_rate?.value : compared?.matches.length ? compared.redundant.length / compared.matches.length : null),
    percentage(b?.metrics.atomic_redundancy_rate?.value),
    score(b?.metrics.expression_quality_score?.value), score(b?.metrics.priority_quality_score?.value),
  ];
}

export function QualityComparison({ prior, current, priorTitle, currentTitle }: {
  prior: TestEvaluationArtifact; current: TestEvaluationArtifact; priorTitle: string; currentTitle: string;
}) {
  const labels = ['有效率','基准场景覆盖率','完整需求组覆盖率','整条用例冗余率','原子目标冗余率','表达质量','优先级合理性'];
  const old = values(prior);
  const latest = values(current);
  const metricVersion = (a: TestEvaluationArtifact) => a.evaluation.benchmark?.version ?? '历史口径';
  return <><div className="table-responsive"><table className="table table-sm"><thead><tr><th scope="col">指标</th>
    <th scope="col">{priorTitle} · {metricVersion(prior)}</th><th scope="col">{currentTitle} · {metricVersion(current)}</th></tr></thead>
    <tbody>{labels.map((l,i) => <tr key={l}><th scope="row">{l}</th><td>{old[i]}</td><td>{latest[i]}</td></tr>)}</tbody></table></div>
    {metricVersion(prior) !== metricVersion(current) && <p className="small">两轮指标定义不同，请分别按各轮口径解读。</p>}
    {prior.evaluation.benchmark?.gold.content_hash !== current.evaluation.benchmark?.gold.content_hash && <p className="small">两轮使用的独立基准不同，请分别核对各自的覆盖范围。</p>}
  </>;
}

export function HistoricalRoundComparison({ source, current }: { source: EvaluationSource; current: TestEvaluationArtifact }) {
  const [round,selectRound] = useState('');
  const [prior,setPrior] = useState<TestEvaluationArtifact | null>(null);
  const [error,setError] = useState('');
  const id = useId();
  const history = source.evaluation_rounds.filter(r => r.round !== current.evaluation_round);
  if (source.evaluation && source.evaluation.evaluation_round < current.evaluation_round &&
    !history.some(r => r.round === source.evaluation!.evaluation_round)) {
    history.unshift({ round: source.evaluation.evaluation_round, status: 'success' });
  }
  const selected = history.find(r => String(r.round) === round);
  useEffect(() => {
    let active = true;
    setPrior(null);
    setError('');
    if (round && selected?.status === 'success') fetchEvaluationSource(source.project_id,source.document_id,source.generation_number,Number(round))
      .then(found => { if (active) setPrior(found?.evaluation ?? null); })
      .catch(e => { if (active) setError(getErrorText(e)); });
    return () => { active = false; };
  },[round,source.project_id,source.document_id,source.generation_number,selected?.status]);
  if (!history.length) return null;
  return <section className="benchmark-history" aria-labelledby={id + '-title'}>
    <h4 id={id + '-title'}>同一生成稿的评测记录</h4>
    <label htmlFor={id}>对照当前第 {current.evaluation_round} 轮</label>
    <select id={id} className="form-select form-select-sm w-auto" value={round} onChange={e => selectRound(e.target.value)}>
      <option value="">选择对照轮次</option>{history.map(r => <option key={r.round} value={r.round}>第 {r.round} 轮{states[r.status] && ' · ' + states[r.status]}</option>)}
    </select>
    {error && <p role="alert">{error}</p>}
    {selected && selected.status !== 'success' && <RoundProgress row={selected} />}
    {round && selected?.status === 'success' && !prior && !error && <p role="status">正在载入历史评测…</p>}
    {prior && prior.evaluation_round === Number(round) && <><p className="small text-muted">两轮都使用生成稿 #{source.generation_number}。分数差异反映评测规则、基准或判定的变化。</p>
      <QualityComparison prior={prior} current={current} priorTitle={'第 ' + prior.evaluation_round + ' 轮'} currentTitle={'第 ' + current.evaluation_round + ' 轮'} />
    </>}
  </section>;
}
