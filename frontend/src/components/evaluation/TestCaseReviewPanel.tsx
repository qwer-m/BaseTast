import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, getErrorText } from '../../utils/api';
import type { EvaluationSource, GeneratedTestCase } from './state/types';

const verdictLabels = { adopt: '可采用', revise: '需修改', invalid: '无效' } as const;
type Verdict = keyof typeof verdictLabels;
type CaseReview = { case_id: string; verdict: Verdict; reason: string };
type ReviewResponse = { run_id: number; reviews: CaseReview[] };

export function useCaseReviews(source: EvaluationSource | null) {
  const [reviews, setReviews] = useState<CaseReview[] | null>(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const projectId = source?.project_id;
  const runId = source?.run_id;
  const endpoint = projectId && runId ? `/api/evaluation/case-reviews?project_id=${projectId}&run_id=${runId}` : '';

  useEffect(() => {
    if (!endpoint) return;
    let active = true;
    setError('');
    api.get<ReviewResponse>(endpoint).then(response => {
      if (active && response.run_id === runId) setReviews(response.reviews);
    }).catch(reason => { if (active) setError(getErrorText(reason)); });
    return () => { active = false; };
  }, [endpoint, runId, reload]);

  async function save(caseId: string, verdict: Verdict | null, reason: string) {
    const response = await api.put<ReviewResponse>(endpoint, { case_id: caseId, verdict, reason });
    if (response.run_id !== runId) throw new Error('复核结果与所选生成 Run 不一致');
    setReviews(response.reviews);
  }

  return { reviews, error, save, retry: () => setReload(n => n + 1) };
}

type ReviewState = ReturnType<typeof useCaseReviews>;

export function GeneratedCaseSteps({ testCase }: { testCase: GeneratedTestCase }) {
  return <div className="small py-2">
    <div>{testCase.module} · {testCase.priority ?? '缺少优先级'}</div>
    {!!testCase.preconditions.length && <div>前置条件：{testCase.preconditions.join('；')}</div>}
    {testCase.test_input && <div>测试输入：{testCase.test_input}</div>}
    <ol>{testCase.steps.map((step, i) => <li key={i}>{step.action}<div>预期：{step.expected}</div></li>)}</ol>
  </div>;
}

export function TestCaseReviewPanel({ source, state }: { source: EvaluationSource | null; state: ReviewState }) {
  const [selected, setSelected] = useState('');
  const [saving, setSaving] = useState(false);
  if (!source) return <p>载入已交付用例的生成 Run 后可以复核。</p>;
  if (!source.cases.length) return <p>本轮原始生成稿共有 0 条用例。</p>;
  if (state.error) return <p role="alert">{state.error} <button type="button" className="btn btn-link btn-sm" onClick={state.retry}>重试读取</button></p>;
  if (!state.reviews) return <p role="status">正在读取人工复核记录…</p>;
  const byCase = new Map(state.reviews.map(row => [row.case_id, row]));
  const testCase = source.cases.find(row => row.case_id === selected) ?? source.cases[0];
  return <>
    <p className="small text-muted">已复核 {state.reviews.length} / {source.cases.length} 条用例</p>
    <label htmlFor="benchmark-review-case">选择要复核的用例</label>
    <select id="benchmark-review-case" className="form-select mb-2" value={testCase.case_id}
      disabled={saving} onChange={e => setSelected(e.target.value)}>
      {source.cases.map(row => {
        const verdict = byCase.get(row.case_id)?.verdict;
        return <option value={row.case_id} key={row.case_id}>{row.case_id} · {verdict ? verdictLabels[verdict] : '待复核'} · {row.title}</option>;
      })}
    </select>
    <GeneratedCaseSteps testCase={testCase} />
    <ReviewForm key={testCase.case_id} testCase={testCase} review={byCase.get(testCase.case_id)}
      save={state.save} busy={saving} onBusyChange={setSaving} />
  </>;
}

function ReviewForm({ testCase, review, save, busy, onBusyChange }: {
  testCase: GeneratedTestCase; review?: CaseReview; save: ReviewState['save'];
  busy: boolean; onBusyChange: (busy: boolean) => void;
}) {
  const [verdict, setVerdict] = useState<Verdict | ''>(review?.verdict ?? '');
  const [reason, setReason] = useState(review?.reason ?? '');
  const submitting = useRef(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function persist(next: Verdict | null) {
    if (submitting.current) return;
    submitting.current = true;
    onBusyChange(true);
    setError('');
    setNotice('');
    try {
      await save(testCase.case_id, next, next ? reason.trim() : '');
      if (!next) { setVerdict(''); setReason(''); }
      setNotice(next ? '已保存人工复核结论。' : '已撤销复核结论，可重新判定。');
    } catch (failure) {
      setError(getErrorText(failure));
    } finally {
      submitting.current = false;
      onBusyChange(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (verdict && !busy) void persist(verdict);
  }

  return <form className="benchmark-review-form" onSubmit={submit} aria-busy={busy}>
    <label htmlFor="benchmark-review-verdict">人工结论</label>
    <select id="benchmark-review-verdict" className="form-select" value={verdict} required disabled={busy}
      onChange={e => { setVerdict(e.target.value as Verdict | ''); setNotice(''); }}>
      <option value="">请选择结论</option>
      {Object.entries(verdictLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
    <label htmlFor="benchmark-review-reason">复核说明（选填）</label>
    <textarea id="benchmark-review-reason" className="form-control" rows={2} maxLength={1000} disabled={busy} value={reason}
      onChange={e => { setReason(e.target.value); setNotice(''); }} />
    <div className="d-flex flex-wrap gap-2 mt-3">
      <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>{busy ? '正在保存…' : '保存复核'}</button>
      {review && <button type="button" className="btn btn-outline-secondary btn-sm" disabled={busy} onClick={() => void persist(null)}>撤销复核</button>}
    </div>
    {error && <p role="alert" className="text-danger">{error}</p>}
    {notice && <p role="status">{notice}</p>}
  </form>;
}
