import { useState } from 'react';
import { Nav, Tab } from 'react-bootstrap';
import { CoverageEvidence, CoverageOverview } from './TestCaseEvaluationReport';
import { BenchmarkOverview, GoldEvidence } from './BenchmarkReport';
import { RoundProgress } from './HistoricalRoundComparison';
import { TestCaseFeedbackPanel } from './TestCaseFeedbackPanel';
import { TestPointComparisonTabs } from './TestPointComparisonPanel';
import { GeneratedCaseSteps, useCaseReviews } from './TestCaseReviewPanel';
import { useEvaluationActions } from './state/useEvaluationActions';
import type { useEvaluationResources } from './state/useEvaluationResources';
import './benchmark.css';

type Props = { resources: ReturnType<typeof useEvaluationResources>; onLog: (message: string) => void };

export function TestCaseCoveragePanel({ resources: r, onLog }: Props) {
  const { document, source, bound } = r;
  const a = useEvaluationActions(source, onLog, r.refreshSource);
  const busy = a.busy;
  const reference = a.draft;
  const archived = a.artifact ?? null;
  const referenceFilename = reference.file?.name || archived?.upload.filename;
  const report = bound && !a.busy ? archived : null;
  const boundSource = bound ? source : null;
  const benchmark = report?.evaluation.benchmark;
  const { reviews } = useCaseReviews(archived?.evaluation.benchmark ? null : boundSource);
  const latestAttempt = boundSource?.evaluation_rounds[0];
  const [reportTab, setReportTab] = useState('overview');
  return <main className="benchmark workbench-shell" aria-label="测试用例质量评估">
    <div className="benchmark-materials">
      <section className="benchmark-card ui-section-card">
        <h3>需求文档</h3>
        <label htmlFor="benchmark-document">生成需求</label>
        <select id="benchmark-document" className="form-select" value={document?.id ?? ''}
          disabled={busy || !r.documents.length} onChange={e => r.bind(Number(e.target.value))}>
          {!document && <option value="">请选择需求文档</option>}
          {r.documents.map(doc => <option value={doc.id} key={doc.id}>{doc.filename} · #{doc.id}</option>)}
        </select>
        {document?.parse_status === 'failed' && <p role="alert">{document.parse_error || '需求解析失败'}</p>}
        {document && ['pending','parsing'].includes(document.parse_status) && <p role="status">正在解析需求文档…</p>}
        {r.documentError && <p role="alert">{r.documentError} <button className="btn btn-link btn-sm" onClick={r.retryDocuments}>重试读取</button></p>}
      </section>
      <section className="benchmark-card ui-section-card">
        <h3>生成的测试用例</h3>
        {bound && source ? <>
          <p className="benchmark-count">{source.cases.length} <small>条用例</small></p>
          <div className="benchmark-cases">{source.cases.map(c => <details key={c.case_id}>
            <summary>{c.case_id} · {c.title}</summary>
            <GeneratedCaseSteps testCase={c} />
          </details>)}</div></> : <p className="text-muted">关联生成 Run 后显示已交付的用例。</p>}
      </section>
      <section className="benchmark-card ui-section-card benchmark-reference">
        <h3>人工评测材料</h3>
        <label htmlFor="benchmark-reference-file">上传人工修改稿（选填）</label>
        <input key={reference.file?.name ?? 'empty'} id="benchmark-reference-file" type="file" className="form-control"
          disabled={busy || !bound} onChange={e => a.edit({ file: e.target.files?.[0] ?? null, text: '' })} />
        {bound && referenceFilename && <p className="small text-muted">{referenceFilename}</p>}
        {bound && (reference.file || reference.text) && <div>
          <button type="button" className="btn btn-link btn-sm px-0" disabled={busy} onClick={() => a.edit({ file: null, text: '' })}>移除人工对照稿</button>
        </div>}
        <form className="benchmark-binding" onSubmit={e => { e.preventDefault(); r.applyRun(); }}>
          <label htmlFor="benchmark-run">生成 Run 编号</label>
          <input id="benchmark-run" className="form-control" inputMode="numeric" autoComplete="off" value={r.runText}
            aria-invalid={Boolean(r.runError)} aria-describedby={bound ? undefined : 'benchmark-run-status'} disabled={!document || busy || document.parse_status !== 'success'}
            onChange={e => r.changeRunText(e.target.value)} />
          <button type="submit" className="btn btn-primary" disabled={busy || document?.parse_status !== 'success' || r.loading}>载入 Run</button>
          <button type="button" className="btn btn-outline-secondary" disabled={busy || document?.parse_status !== 'success' || r.loading}
            onClick={() => document && r.bind(document.id)}>使用最新 Run</button>
          {!bound && <div id="benchmark-run-status" role="status" className={r.runError ? 'text-danger' : 'text-muted'}>
            {r.runError || (r.loading ? '正在核对运行与需求版本…' :
              r.runText ? '请载入此 Run 以核对来源。' : document?.parse_status === 'success' ? '该文档暂无已交付用例的生成 Run。' : '请先选择已解析的需求文档。')}
          </div>}
        </form>
      </section>
    </div>
    <section className="benchmark-card ui-section-card benchmark-criteria" aria-labelledby="benchmark-report-heading">
      <div className="benchmark-report-heading">
        <h3 id="benchmark-report-heading">评测结果</h3>
        {boundSource && <small className="text-muted">生成 Run #{boundSource.generation_number}{report && ` · 第 ${report.evaluation_round} 轮评测`}</small>}
      </div>
      <Tab.Container id="benchmark-report" activeKey={reportTab} onSelect={key => key && setReportTab(key)} transition={false}>
        <div className="benchmark-report-toolbar">
          <Nav className="benchmark-report-tabs" aria-label="评测结果视图">
            <Nav.Item><Nav.Link as="button" type="button" eventKey="overview">评测总览</Nav.Link></Nav.Item>
            <Nav.Item><Nav.Link as="button" type="button" eventKey="coverage">测试点校对</Nav.Link></Nav.Item>
          </Nav>
          {reportTab !== 'coverage' && <button type="button" className="btn btn-primary btn-sm" disabled={!bound || busy}
            aria-describedby={bound ? undefined : 'benchmark-run-status'} onClick={() => void a.evaluate()}>
            {a.busy ? '正在评测…' : '评测当前版本'}
          </button>}
        </div>
        {a.busy && a.evaluationRound && <p role="status">第 {a.evaluationRound} 轮评测</p>}
        {a.error && <p role="alert" className="text-danger">{a.error}</p>}
        {!a.busy && latestAttempt && latestAttempt.status !== 'success' && <RoundProgress row={latestAttempt} />}
        <Tab.Content>
          <Tab.Pane eventKey="overview">
            {benchmark && boundSource ? <BenchmarkOverview data={benchmark} rounds={boundSource.evaluation_rounds} /> : <>
              {report && <p className="small text-muted">历史评测口径 · 按本轮归档的定义展示</p>}
              <CoverageOverview artifact={report} caseCount={boundSource?.cases.length ?? null}
              reviewedCount={boundSource ? reviews?.length ?? null : null}
              adoptedCount={reviews?.filter(row => row.verdict === 'adopt').length ?? 0} />
            </>}
            {report && boundSource && <details>
              <summary>本轮归档的需求覆盖依据</summary>
              {benchmark && benchmark.gold.scenarios.length > 0 && <GoldEvidence data={benchmark} />}
              <CoverageEvidence key={report.evaluation_run_id} artifact={report} source={boundSource} />
              {report.reference_content.trim() && <details>
                <summary>业务差异反馈确认</summary>
                <TestCaseFeedbackPanel projectId={boundSource.project_id}
                  sourceRunId={report.source_run_id} generationNumber={boundSource.generation_number} evaluationRunId={report.evaluation_run_id} />
              </details>}
            </details>}
          </Tab.Pane>
          <Tab.Pane eventKey="coverage">
            <TestPointComparisonTabs key={boundSource ? [boundSource.project_id, boundSource.document_id, boundSource.run_id].join('/') : undefined}
              source={boundSource} />
          </Tab.Pane>
        </Tab.Content>
      </Tab.Container>
    </section>
  </main>;
}
