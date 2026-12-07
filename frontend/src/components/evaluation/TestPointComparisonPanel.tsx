import { useEffect, useId, useRef, useState } from 'react';
import { Nav, Tab } from 'react-bootstrap';
import { api, getErrorText } from '../../utils/api';
import type { EvaluationSource } from './state/types';
import { TestPointComparisonResults, type ComparisonVerdict, type PointReceipt, type TestPoint, type TestPointMode } from './TestPointComparisonResults';

type Operation = 'generate' | 'import' | 'compare' | 'lookup' | 'download';
type ManualFile = { name: string; points: TestPoint[]; importing?: boolean; error?: string };
const emptyPoints: TestPoint[] = [];
const modes = [
  { key: 'requirement_coverage', label: '显示需求覆盖' },
  { key: 'business_closure', label: '业务完整闭环' },
] as const;
const pendingText = {
  generate: '正在从需求提取测试点并核对业务规则…', compare: '正在核对两份测试点…',
  lookup: '正在读取已保存的核对回执…', download: '正在下载原始回执…',
};

function PointList({ points, title, showDetail = false }: { points: TestPoint[]; title: string; showDetail?: boolean }) {
  return <ul className="test-point-list" aria-label={title} tabIndex={0}>{points.map(p => <li key={p.id}>
    <span className="test-point-id">{p.id}</span> {p.title}
    {showDetail && p.detail && <p>{p.detail}</p>}
  </li>)}</ul>;
}

function checkedReceipt(receipt: PointReceipt, mode: TestPointMode) {
  if (receipt.mode !== mode) throw new Error('核对回执与当前校对方式不一致。');
  const ids = new Set(receipt.rows.map(row => row.manual_id));
  if (!receipt.receipt_id || ids.size !== receipt.rows.length || ids.size !== receipt.manual_points.length
      || receipt.manual_points.some(point => !ids.has(point.id))) {
    throw new Error('核对回执中有缺失或重复的人工测试点。');
  }
  return receipt;
}

function saveReceipt(blob: Blob, id: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = '测试点核对-' + id + '.json';
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export function TestPointComparisonTabs({ source }: { source: EvaluationSource | null }) {
  const id = useId();

  return <Tab.Container id={id} defaultActiveKey={modes[0].key} transition={false} mountOnEnter>
    <Nav className="benchmark-report-tabs test-point-mode-tabs" aria-label="测试点校对方式">
      {modes.map(mode => <Nav.Item key={mode.key}>
        <Nav.Link as="button" type="button" eventKey={mode.key}>{mode.label}</Nav.Link>
      </Nav.Item>)}
    </Nav>
    <Tab.Content>
      {modes.map(mode => <Tab.Pane key={mode.key} eventKey={mode.key} tabIndex={0}>
        {source ? <TestPointComparisonPanel source={source} mode={mode.key} /> :
          <p>选择需求文档并载入对应的生成 Run 后，即可核对测试点。</p>}
      </Tab.Pane>)}
    </Tab.Content>
  </Tab.Container>;
}

function TestPointComparisonPanel({ source, mode }: {
  source: EvaluationSource;
  mode: TestPointMode;
}) {
  const id = useId();
  const [ai, setAi] = useState<TestPoint[]>([]);
  const [manualFile, setManualFile] = useState<ManualFile | null>(null);
  const manual = manualFile?.points ?? emptyPoints;
  const fileInput = useRef<HTMLInputElement>(null);
  const [savedResult, setResult] = useState<{ receipt: PointReceipt; archived: boolean } | null>(null);
  const result = savedResult && (savedResult.archived || savedResult.receipt.manual_points === manual) ? savedResult : null;
  const [receiptId, setReceiptId] = useState('');
  const [lookupNotice, setLookupNotice] = useState('');
  const [pending, setPending] = useState<Operation | null>(null);
  const [failure, setFailure] = useState<{ message: string; lookupId?: string } | null>(null);
  const activeRequest = useRef<symbol | null>(null);
  useEffect(() => () => { activeRequest.current = null; }, []);
  const scope = { project_id: source.project_id, requirement_doc_id: source.document_id, run_id: source.run_id, mode };
  const busy = !!pending || !!manualFile?.importing;
  const compareHint = !ai.length ? '先生成 AI 测试点。' : !manual.length ? '导入人工测试点后即可开始核对。' : '';
  const lookupInvalid = Boolean(failure?.lookupId && failure.lookupId === receiptId.trim());
  function receiptUrl(key: string) {
    const params = new URLSearchParams(Object.entries(scope).map(([k,v]) => [k,String(v)]));
    return '/api/evaluation/test-points/receipts/' + encodeURIComponent(key) + '?' + params.toString();
  }

  async function run(operation: Operation, input?: File | string) {
    if (activeRequest.current || manualFile?.importing) return;
    const request = Symbol();
    activeRequest.current = request;
    setPending(operation);
    setFailure(null);
    setLookupNotice('');
    if (operation !== 'download') setResult(null);
    try {
      if (operation === 'compare') {
        const verdict = await api.post<ComparisonVerdict>('/api/evaluation/test-points/compare', {
          ...scope, ai_points: ai, manual_points: manual,
        });
        if (request === activeRequest.current) setResult({
          receipt: checkedReceipt({ ...verdict, ai_points: ai, manual_points: manual }, mode), archived: false,
        });
      } else if (operation === 'generate') {
        const result = await api.post<{points: TestPoint[]; mode: TestPointMode}>('/api/evaluation/test-points/generate', scope);
        if (result.mode !== mode) throw new Error('生成的测试点与当前校对方式不一致。');
        if (!result.points.length) throw new Error('这次没有提取出测试点，请核对需求文档后重试。');
        if (request === activeRequest.current) setAi(result.points);
      } else if (operation === 'lookup' && typeof input === 'string') {
        const receipt = await api.get<PointReceipt | null>(receiptUrl(input));
        if (request !== activeRequest.current) return;
        if (receipt) setResult({ receipt: checkedReceipt(receipt, mode), archived: true });
        else setLookupNotice('当前校对方式还没有保存的测试点回执。');
      } else if (operation === 'download' && result) {
        const key = result.receipt.receipt_id;
        const blob = await api.getBlob(receiptUrl(key));
        if (request === activeRequest.current) saveReceipt(blob, key);
      } else if (operation === 'import' && input instanceof File) {
        setManualFile({ name: input.name, points: [], importing: true });
        const form = new FormData();
        form.append('file', input);
        const result = await api.upload<{points: TestPoint[]}>('/api/evaluation/test-points/import', form);
        if (!result.points.length) throw new Error('文件中没有可识别的测试点，请检查表头或文本内容。');
        if (request === activeRequest.current) setManualFile({ name: input.name, points: result.points });
      }
    } catch (e) {
      if (request === activeRequest.current) {
        const message = getErrorText(e);
        if (operation === 'import' && input instanceof File) setManualFile({ name: input.name, points: [], error: message });
        else setFailure({ message, lookupId: operation === 'lookup' && typeof input === 'string' && input !== 'latest' ? input : undefined });
      }
    } finally {
      if (request === activeRequest.current) {
        activeRequest.current = null;
        setPending(null);
      }
    }
  }
  return <section className="test-point-comparison" aria-label="需求测试点核对">
    <div className="test-point-columns">
      <section aria-labelledby={id + 'ai'}><div className="test-point-heading"><h4 id={id + 'ai'}>AI 测试点</h4>
        <button type="button" className="btn btn-sm btn-outline-primary" disabled={busy} onClick={() => void run('generate')}>生成测试点</button>
      </div>
        {ai.length > 0 ? <PointList points={ai} title="AI 测试点清单" /> : <p className="small text-muted">本次尚未生成测试点。</p>}
      </section>
      <section aria-labelledby={id + 'manual'}><div className="test-point-heading"><h4 id={id + 'manual'}>人工测试点</h4>
        <button type="button" className="btn btn-sm btn-outline-primary" disabled={busy}
          aria-describedby={id + 'file-status'} onClick={() => fileInput.current?.click()}>
          {manualFile ? '重新选择文件' : '选择文件'}
        </button>
      </div>
        <input ref={fileInput} type="file" hidden aria-label="导入人工测试点" accept=".xlsx,.txt,.md" disabled={busy}
          aria-invalid={Boolean(manualFile?.error)} aria-describedby={id + 'file-status'}
          onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void run('import', file); }} />
        {manualFile?.error ? <p id={id + 'file-status'} role="alert" className="small text-danger text-break">
          {manualFile.name} · 导入失败。{manualFile.error}
        </p> : <p id={id + 'file-status'} role="status" className="small text-break">
          {manualFile ? manualFile.name + (manualFile.importing ? ' · 正在读取…' : ' · 已导入 ' + manual.length + ' 个测试点') : '尚未导入文件。'}
        </p>}
        {manual.length > 0 && <PointList points={manual} title="人工测试点清单" showDetail />}
      </section>
    </div>
    <div className="test-point-submit">
      <button type="button" className="btn btn-primary btn-sm" disabled={busy || !!compareHint}
        aria-describedby={compareHint ? id + 'hint' : undefined} onClick={() => void run('compare')}>开始核对</button>
      <button type="button" className="btn btn-outline-secondary btn-sm" disabled={busy}
        onClick={() => void run('lookup', 'latest')}>查看最近核对</button>
      {compareHint && <span id={id + 'hint'} className="small text-muted">{compareHint}</span>}
    </div>
    <details className="test-point-lookup"><summary>按编号回查</summary>
      <form className="test-point-lookup-form" onSubmit={e => { e.preventDefault(); if (receiptId.trim()) void run('lookup', receiptId.trim()); }}>
        <label htmlFor={id + 'receipt'}>回执编号</label>
        <input id={id + 'receipt'} className="form-control form-control-sm" value={receiptId} required
          aria-invalid={lookupInvalid} aria-describedby={lookupInvalid ? id + 'error' : undefined}
          disabled={busy} onChange={e => { setReceiptId(e.target.value); if (failure?.lookupId) setFailure(null); }} />
        <button type="submit" className="btn btn-sm btn-outline-primary" disabled={busy}>查看回执</button>
      </form>
    </details>
    {lookupNotice && <p role="status">{lookupNotice}</p>}
    {pending && pending !== 'import' && <p role="status">{pendingText[pending]}</p>}
    {failure && <p role="alert" id={id + 'error'} className="text-danger">{failure.message}</p>}
    {result && <TestPointComparisonResults receipt={result.receipt} archived={result.archived} busy={busy}
      download={() => void run('download')} />}
  </section>;
}
