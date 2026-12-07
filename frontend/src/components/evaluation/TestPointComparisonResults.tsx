export type TestPoint = { id: string; title: string; detail?: string; requirement_excerpt?: string };
export type TestPointMode = 'requirement_coverage' | 'business_closure';

const outcomes = { covered: '完整覆盖', partial: '部分覆盖', missing: '覆盖缺口', unclear: '待确认', out_of_scope: '未纳入统计' } as const;
const requirementLabels = { explicit: '需求明确', not_specified: '需求未明确', unclear: '需求待确认' } as const;
const requirementFindingLabels = { missing: '遗漏明确需求', unsupported: 'AI 内容无原文依据', contradicted: 'AI 内容与原文冲突' } as const;

type AiQuote = { ai_id: string; excerpt: string };
type KnowledgeQuote = {
  filename: string; excerpt: string;
  anchor: { document_id: number; page_number?: number; line_from?: number; line_to?: number };
};
type Finding = {
  manual_excerpt: string;
  outcome: 'covered' | 'missing' | 'unclear';
  reason: string;
  ai_evidence: AiQuote[];
  requirement_basis: keyof typeof requirementLabels;
  requirement_excerpt: string;
  knowledge_evidence?: KnowledgeQuote[];
  business_scope?: 'business_effect' | 'display_only' | 'unclear';
  failure_scenario?: string;
};
export type ComparisonVerdict = {
  receipt_id: string;
  mode: TestPointMode;
  rows: Array<{ manual_id: string; status: keyof typeof outcomes; assertions: Finding[] }>;
  unreferenced_ai_ids: string[];
  knowledge_retrieval?: { batches: number; available_batches: number };
  requirement_findings?: Array<{
    kind: keyof typeof requirementFindingLabels; reason: string; ai_evidence: AiQuote[]; requirement_excerpt: string;
  }>;
};
export type PointReceipt = ComparisonVerdict & {
  ai_points: TestPoint[]; manual_points: TestPoint[]; created_at?: string;
};

function AiEvidence({ quotes, heading }: { quotes: AiQuote[]; heading: string }) {
  return <div className="test-point-evidence"><strong>{heading}</strong>
    <ul>{quotes.map((e,i) => <li key={i}><span className="test-point-id">{e.ai_id}</span>　<q>{e.excerpt}</q></li>)}</ul>
  </div>;
}

function AssertionEvidence({ item, mode }: { item: Finding; mode: TestPointMode | null }) {
  let status: string = item.outcome === 'covered' ? '已覆盖' : outcomes[item.outcome];
  if (mode === 'requirement_coverage' && item.requirement_basis !== 'explicit') {
    status = item.requirement_basis === 'unclear' ? '需求待确认' : '未纳入需求覆盖';
  }
  if (mode === 'business_closure' && item.business_scope !== 'business_effect') {
    status = item.business_scope === 'display_only' ? '仅展示检查' : '业务影响待确认';
  }
  return <li className="test-point-assertion">
    <p><strong>{status}</strong>　<q>{item.manual_excerpt}</q></p>
    <p>{item.reason}</p>
    {item.failure_scenario && <p><strong>可发现的问题</strong>　{item.failure_scenario}</p>}
    {item.ai_evidence.length > 0 ? <AiEvidence quotes={item.ai_evidence}
      heading={item.outcome === 'covered' ? '直接覆盖的 AI 原句' : '相关 AI 原句'} /> :
      <p className="small text-muted">未找到可对应的 AI 原句。</p>}
    <p className="test-point-basis"><strong>{item.requirement_basis === 'not_specified' && item.knowledge_evidence?.length ? '冻结需求未明确' : requirementLabels[item.requirement_basis]}</strong>
      {item.requirement_excerpt && <>　<q>{item.requirement_excerpt}</q></>}</p>
    {!!item.knowledge_evidence?.length && <div className="test-point-evidence"><strong>项目知识库依据</strong>
      <ul>{item.knowledge_evidence.map(({ filename, excerpt, anchor }, index) => <li key={index}>
        <span className="test-point-id">{filename}　{anchor.page_number ? `第 ${anchor.page_number} 页` : `第 ${anchor.line_from}–${anchor.line_to} 行`}</span>　<q>{excerpt}</q>
      </li>)}</ul>
    </div>}
  </li>;
}

export function TestPointComparisonResults({ receipt, archived, busy, download }: {
  receipt: PointReceipt; archived: boolean; busy: boolean; download: () => void;
}) {
  const rows = new Map(receipt.rows.map(r => [r.manual_id, r]));
  const aiPoints = new Map(receipt.ai_points.map(p => [p.id, p]));
  const findings = receipt.requirement_findings;
  const business = receipt.mode === 'business_closure';
  const legacy = !business && findings === undefined;
  return <section className="test-point-results" aria-label="核对结果">
    <div className="test-point-heading">
      <h4>核对结果</h4>
      <button type="button" className="btn btn-sm btn-outline-secondary" onClick={download} disabled={busy}>下载原始回执</button>
    </div>
    <p className="small text-muted text-break">{archived ? '已保存的核对' : '本次核对'} · 回执 {receipt.receipt_id}
      {receipt.created_at && <> · {new Date(receipt.created_at).toLocaleString('zh-CN')}</>}</p>
    <p className="small" role="status">共 {receipt.manual_points.length} 个人工测试点　{Object.entries(outcomes)
      .filter(([key]) => !legacy || key !== 'out_of_scope').map(([key,name]) =>
      name + ' ' + receipt.rows.filter(r => r.status === key).length + ' 条').join(' · ')}</p>
    <p className="small text-muted">{business ? '闭环统计以能识别实际业务错误的断言为准。' :
      legacy ? '此回执按历史口径统计两稿覆盖。' : '需求覆盖统计以原文明确要求的断言为准。'}</p>
    {receipt.knowledge_retrieval && <p className="small text-muted">
      项目知识库 · {receipt.knowledge_retrieval.available_batches} / {receipt.knowledge_retrieval.batches} 批取得可引用片段
    </p>}
    {findings && <section className="test-point-requirement-findings" aria-label="原文反查">
      <h5>原文反查（{findings.length} 项）</h5>
      {findings.length ? <ul className="test-point-assertions">{findings.map((item, index) =>
        <li className="test-point-assertion" key={index}>
          <p><strong>{requirementFindingLabels[item.kind]}</strong>　{item.reason}</p>
          {item.requirement_excerpt && <blockquote>{item.requirement_excerpt}</blockquote>}
          {item.ai_evidence.length > 0 && <AiEvidence quotes={item.ai_evidence} heading="AI 原句" />}
        </li>)}</ul> : <p className="small text-muted">未发现明确需求遗漏、无依据内容或冲突。</p>}
    </section>}
    <div className="table-responsive" role="region" aria-label="逐条核对表" tabIndex={0}><table className="table table-sm test-point-table">
      <caption className="visually-hidden">逐条人工测试点核对结果</caption>
      <thead><tr><th scope="col">人工测试点原文</th><th scope="col">覆盖情况</th><th scope="col">断言与依据</th></tr></thead>
      <tbody>{receipt.manual_points.map(point => {
        const row = rows.get(point.id)!;
        return <tr key={point.id}>
          <th scope="row"><span className="test-point-id">{point.id}</span> · {point.title}
            {point.detail && <p className="fw-normal">{point.detail}</p>}</th>
          <td><strong>{outcomes[row.status]}</strong></td>
          <td><ul className="test-point-assertions">{row.assertions.map((item,i) =>
            <AssertionEvidence key={i} item={item} mode={legacy ? null : receipt.mode} />)}</ul></td>
        </tr>;
      })}</tbody>
    </table></div>
    <details className="test-point-unreferenced"><summary>未关联的 AI 测试点（{receipt.unreferenced_ai_ids.length}）</summary>
      {receipt.unreferenced_ai_ids.length ? <ul>{receipt.unreferenced_ai_ids.map(id =>
        <li key={id}>{id} · {aiPoints.get(id)?.title}</li>)}</ul> : <p className="small">全部 AI 测试点均被上述核对引用。</p>}
    </details>
  </section>;
}
