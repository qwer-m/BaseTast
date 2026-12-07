import { useEffect, useState } from 'react';
import { Modal } from 'react-bootstrap';
import { FaClock } from 'react-icons/fa';
import { getAgentActionLog, type RetrievalHit } from './agentApi';
import { executionName } from './runPresentation';
import type { Activity } from './RunActivityTimeline';
import type { AgentRun } from './types';
import './run-activity-details.css';

type Entry = Record<string, unknown>;
const text = (value: unknown) => typeof value === 'string' ? value : '';
const fields = (value: unknown): Entry => value && typeof value === 'object' ? value as Entry : {};
const strings = (value: unknown): string[] => Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];

export function readPublicDecisions(request: Entry) {
  const decisions: unknown[] = Array.isArray(request.public_decisions) ? request.public_decisions : [];
  return decisions.map((value) => {
    const decision = fields(value);
    const deferred: unknown[] = Array.isArray(decision.deferred_tools) ? decision.deferred_tools : [];
    return {
      callId: text(decision.call_id), tool: text(decision.tool),
      goal: text(decision.goal), basis: text(decision.basis), reason: text(decision.reason),
      references: strings(decision.references),
      deferred: deferred.map(fields).map((row) => ({ tool: text(row.tool), reason: text(row.reason) })),
    };
  });
}

export type ActivityDecision = ReturnType<typeof readPublicDecisions>[number];

function DecisionDetails({ decision, run }: { decision: ActivityDecision; run: AgentRun }) {
  const { goal, basis, references, tool, reason, deferred } = decision;
  return (
    <div className="trace-decision">
      {goal && <div className="trace-goal"><h3>本轮目标</h3><p>{goal}</p></div>}
      {basis && <div className="trace-basis"><h3>模型陈述的依据</h3><p>{basis}</p></div>}
      {references.length > 0 && (
        <div className="trace-references">
          <span>模型引用</span>
          <ul>{references.map((ref, i) => <li key={i}>{ref}</li>)}</ul>
        </div>
      )}
      {(reason || deferred.length > 0) && (
        <section className="trace-tools">
          <h3>工具选择</h3>
          <dl>
            {reason && <div className="trace-tool-choice">
              <dt><span className="trace-choice-label">{tool ? '调用' : '未调用工具'}</span>{tool && executionName(run, 'tools', tool)}</dt>
              <dd>{reason}</dd>
            </div>}
            {deferred.map((item, i) => (
              <div key={i} className="trace-tool-choice">
                <dt><span className="trace-choice-label is-deferred">暂缓</span>{executionName(run, 'tools', item.tool)}</dt>
                <dd>{item.reason}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
    </div>
  );
}

function RequestDetails({ request, run }: { request: Entry; run: AgentRun }) {
  const decisions = readPublicDecisions(request);
  const usage = fields(request.usage);
  const model = text(fields(request.model).name);
  const agent = text(request.agent_name) || text(request.agent_key);
  const available = strings(request.available_tools);
  const selected = strings(request.selected_tools);
  const toolNames = (keys: string[]) => keys.map((key) => executionName(run, 'tools', key)).join('、');
  const retrievalUnexplained = available.includes('retrieve_context') && Array.isArray(request.selected_tools)
    && !selected.includes('retrieve_context') && !decisions.some((d) => d.deferred.some((t) => t.tool === 'retrieve_context' && t.reason));
  const metrics = [
    ['执行者', agent], ['模型', model],
    ['耗时', typeof request.elapsed_seconds === 'number' ? `${request.elapsed_seconds.toFixed(1)} 秒` : ''],
    ['输入 token', typeof usage.input_tokens === 'number' ? usage.input_tokens.toLocaleString('zh-CN') : ''],
    ['输出 token', typeof usage.output_tokens === 'number' ? usage.output_tokens.toLocaleString('zh-CN') : ''],
  ].filter(([, value]) => value);
  return (
    <div className="trace-request">
      {decisions.map((decision, i) => <DecisionDetails decision={decision} run={run} key={i} />)}
      {!decisions.length && request.status === 'response_received' && !request.action_call_id && (
        <p className="trace-note">{request.decision_summary_requested ? '本轮响应未提交可用的决策摘要。' : '此历史轮次未记录模型的决策依据。'}</p>
      )}
      {retrievalUnexplained && <p className="trace-note">本轮可检索项目知识库，模型未调用，也未提交暂缓原因。</p>}
      {metrics.length > 0 && <dl className="trace-metrics">
        {metrics.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>}
      {(available.length > 0 || Array.isArray(request.selected_tools)) && (
        <details className="trace-tool-list" open={decisions.length === 0}>
          <summary>本轮工具清单</summary>
          <dl>
            {available.length > 0 && <div><dt>可选工具</dt><dd>{toolNames(available)}</dd></div>}
            {Array.isArray(request.selected_tools) && <div><dt>返回的调用</dt><dd>{selected.length ? toolNames(selected) : '本轮响应未返回工具调用'}</dd></div>}
          </dl>
        </details>
      )}
    </div>
  );
}

function Notes({ lines }: { lines: string[] }) {
  return <ul className="trace-notes">{lines.map((line, i) => {
    const split = line.indexOf(' · ');
    return <li key={i}>
      {split >= 0 && <span className="trace-note-label">{line.slice(0, split)}</span>}
      <span>{split >= 0 ? line.slice(split + 3) : line}</span>
    </li>;
  })}</ul>;
}

const routeNames: Record<string, string> = {
  original_raw: '原查询 · 原文', original_summary: '原查询 · 摘要', original_keyword: '原查询 · 关键词',
  rewrite_raw: '改写 · 原文', rewrite_summary: '改写 · 摘要', rewrite_keyword: '改写 · 关键词',
};

function RetrievalHitTable({ hits }: { hits: RetrievalHit[] }) {
  return <table className="trace-hits">
    <caption>已返回模型<span>{hits.length} 条片段</span></caption>
    <colgroup><col className="trace-source-col" /><col className="trace-route-col" /><col /><col className="trace-score-col" /></colgroup>
    <thead><tr>{['来源文档', '召回路线', '匹配词', '分数'].map(title => <th scope="col" key={title}>{title}</th>)}</tr></thead>
    <tbody>{hits.map((hit, index) => <tr key={index}>
      <th scope="row" className="trace-source">
        {hit.filename}
        <span className="trace-source-meta">{hit.ref && <code>{hit.ref}</code>}{hit.location}</span>
      </th>
      <td className="trace-routes">
        <span className="trace-mobile-label" aria-hidden="true">召回路线</span>
        {hit.routes.length ? hit.routes.map(route => <span key={route} title={route}>{routeNames[route] ?? route}</span>) : '—'}
      </td>
      <td className="trace-matches">
        {hit.matches.length ? <dl>{hit.matches.map(({ label, terms }) => (
          <div key={label}><dt>{label}</dt><dd>{terms.length ? terms.join('、') : '无匹配词'}</dd></div>
        ))}</dl> : '—'}
      </td>
      <td className="trace-score"><span className="trace-mobile-label" aria-hidden="true">分数</span>{hit.score?.toFixed(3) ?? '—'}</td>
    </tr>)}</tbody>
  </table>;
}

function ActionReceiptDetails({ runId, sequence }: { runId: number; sequence: number }) {
  const [details, setDetails] = useState<Awaited<ReturnType<typeof getAgentActionLog>> | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let stopped = false;
    void getAgentActionLog(runId, sequence).then(
      (receipt) => { if (!stopped) setDetails(receipt); },
      () => { if (!stopped) setFailed(true); },
    );
    return () => { stopped = true; };
  }, [runId, sequence]);
  if (failed) return <p className="trace-note" role="status">行动回执暂时无法读取</p>;
  if (!details) return <p className="trace-note" role="status">正在读取行动回执…</p>;
  if (!details.lines.length && !details.hits.length) return null;
  return <section className="trace-receipt"><h3>工具回执</h3>
    {details.lines.length > 0 && <Notes lines={details.lines} />}
    {details.hits.length > 0 && <RetrievalHitTable hits={details.hits} />}
  </section>;
}

function activityNotes(run: AgentRun, step: Activity) {
  const lines = [...step.lines];
  if (step.tool) {
    if (!step.decisions.some((decision) => decision.tool === step.tool && decision.reason)) {
      lines.unshift(`调用工具 · ${executionName(run, 'tools', step.tool)}`);
    }
    const id = text(step.start.payload.tool_call_id);
    if (id.startsWith('platform_action_') || id.startsWith('platform_finish_')) {
      lines.push('触发来源 · 平台按运行状态自动执行');
      if (step.tool === 'request_review') lines.push('触发条件 · 用例达到目标数量、已登记目标都有覆盖，当前版本需要独立评审。');
      if (step.tool === 'finish_generation') lines.push('触发条件 · 当前版本评审通过、目标数量和覆盖校验通过，且没有未决问题。');
    }
    if (step.receipts.length) lines.push(`专业 Agent 回执 · ${step.receipts.map((r) => executionName(run, 'agents', text(r.payload.agent_key))).filter(Boolean).join('、')}`);
  }
  return lines;
}

export function RunActivityDetails({ run, step, onHide }: { run: AgentRun; step?: Activity; onHide: () => void }) {
  const lines = step ? activityNotes(run, step) : [];
  const isRetrieval = step?.tool === 'retrieve_context';
  return (
    <Modal show={!!step} onHide={onHide} centered scrollable size="lg" dialogClassName="trace-dialog" aria-labelledby="agent-activity-modal-title">
      <Modal.Header closeButton closeLabel="关闭节点详情">
        <div className="trace-header">
          <Modal.Title as="h2" id="agent-activity-modal-title">{step?.title}</Modal.Title>
          {step && <div className="trace-header-meta">
            <span data-status={step.status}>{step.caption}</span>
            <time dateTime={step.start.created_at}><FaClock aria-hidden="true" />{new Date(step.start.created_at).toLocaleTimeString('zh-CN', { hour12: false })}</time>
          </div>}
        </div>
      </Modal.Header>
      {step && <Modal.Body key={step.key} className={isRetrieval ? 'trace-retrieval' : undefined}>
        {step.decisions.map((decision, i) => <DecisionDetails decision={decision} run={run} key={i} />)}
        {lines.length > 0 && <Notes lines={lines} />}
        {step.requests.map((request, i) => <RequestDetails request={request} run={run} key={i} />)}
        {step.tool && (step.status === 'done' || step.status === 'failed') && (
          <ActionReceiptDetails key={step.latest.sequence} runId={run.id} sequence={step.latest.sequence} />
        )}
      </Modal.Body>}
    </Modal>
  );
}
