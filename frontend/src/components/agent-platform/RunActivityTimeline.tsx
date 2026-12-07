import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { FaCheck, FaClock, FaTimes } from 'react-icons/fa';
import { getAgentRunEvents } from './agentApi';
import { executionAgentHasTool, executionName } from './runPresentation';
import type { AgentRun, AgentRunEvent } from './types';

import { readPublicDecisions, RunActivityDetails, type ActivityDecision } from './RunActivityDetails';

export type Activity = {
  key: string;
  start: AgentRunEvent;
  latest: AgentRunEvent;
  orderTime: number;
  title: string;
  status: 'running' | 'done' | 'failed' | 'waiting';
  caption: string;
  lines: string[];
  decisions: ActivityDecision[];
  tool?: string;
  receipts: AgentRunEvent[];
  requests: Record<string, unknown>[];
};

const tools: Record<string, [string, string]> = {
  read_source: ['查阅需求', '正在读取需求'],
  retrieve_context: ['检索上下文', '正在搜索相关资料'],
  record_business_impact: ['业务影响范围', '正在核验范围和依据'],
  append_cases: ['编写用例', '正在写入本批用例'],
  patch_cases: ['修订用例', '正在修改用例'],
  request_review: ['独立评审', '正在核查用例'],
  finish_generation: ['交付校验', '正在校验交付条件'],
};

function eventText(value: unknown) {
  return typeof value === 'string' ? value : '';
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
}

function projectActivities(run: AgentRun, events: AgentRunEvent[], caseCount: number, entryAgentKey: string) {
  const steps: Activity[] = [];
  const actions = new Map<string, Activity>();
  const failures = new Map<number, string>();
  const nodeStarts = new Map<number, AgentRunEvent>();
  const modelStarts = new Map<string, AgentRunEvent>();
  const nodes = new Map(run.nodes.map((node) => [node.id, node]));
  const requests = new Map<string, { nodeId: number; value: Record<string, unknown> }>();
  const deferredRetrieval = new Set<string>();
  const rememberRequest = (nodeId: number, value: Record<string, unknown>) => {
    const started = eventText(value.started_at);
    if (!started || typeof value.sequence !== 'number') return null;
    const key = `${nodeId}:${started}:${value.sequence}`;
    requests.set(key, { nodeId, value });
    return key;
  };
  for (const node of run.nodes) {
    if (!Array.isArray(node.sdk_state.model_requests)) continue;
    for (const request of node.sdk_state.model_requests) rememberRequest(node.id, record(request));
  }
  const push = (start: AgentRunEvent, title: string, status: Activity['status'], caption: string, lines: string[] = [], tool?: string) => {
    const step: Activity = {
      key: String(start.sequence), start, latest: start, orderTime: Date.parse(start.created_at),
      title, status, caption, lines, tool, decisions: [], receipts: [], requests: [],
    };
    steps.push(step);
    return step;
  };

  for (const event of events) {
    const { event_type: type, payload } = event;
    const callId = eventText(payload.tool_call_id);
    if (type.startsWith('model_request_') && event.node_run_id !== null) {
      const key = rememberRequest(event.node_run_id, payload);
      if (key && type === 'model_request_started') modelStarts.set(key, event);
    } else if (type === 'node_started' && event.node_run_id !== null) {
      nodeStarts.set(event.node_run_id, event);
    } else if (type.startsWith('agent_action_') && callId) {
      const scope = `${event.node_run_id}:${callId}`;
      const tool = eventText(payload.tool_key);
      const [title, caption] = tools[tool] ?? [executionName(run, 'tools', tool), '正在执行'];
      let activity = actions.get(scope);
      if (!activity) {
        activity = push(event, title, 'running', caption, [], tool);
        actions.set(scope, activity);
      }
      activity.latest = event;
      if (type === 'agent_action_completed' || type === 'agent_action_failed') {
        const failed = type === 'agent_action_failed';
        activity.status = failed ? 'failed' : 'done';
        activity.caption = failed ? '执行失败' : '已完成';
      }
    } else if (type === 'agent_specialist_result_saved') {
      actions.get(`${event.node_run_id}:${eventText(payload.parent_tool_call_id)}`)?.receipts.push(event);
    } else if (type === 'run_started' && steps.length === 0) {
      const target = run.input_payload.case_budget;
      const artifacts = run.run_context.artifacts as { requirement_source?: { filename?: string } } | undefined;
      const filename = eventText(artifacts?.requirement_source?.filename);
      const lines = filename ? [`需求来源 · ${filename}`] : [];
      if (typeof target === 'number') lines.push(`本次计划生成 ${target} 条用例`);
      push(event, '需求与目标', 'done', '已载入生成目标', lines);
    } else if (type === 'node_failed' && event.node_run_id !== null) {
      failures.set(event.node_run_id, eventText(payload.message));
    } else if (type === 'node_retry_scheduled') {
      const reason = event.node_run_id === null ? null : failures.get(event.node_run_id);
      const lines = reason ? [reason] : [];
      if (typeof payload.next_attempt === 'number') lines.push(`已安排第 ${payload.next_attempt} 次执行`);
      push(event, '恢复执行', 'done', '已安排重试', lines);
    } else if (type === 'run_completed') {
      const number = payload.generation_number;
      push(event, '最终交付', 'done', caseCount ? `已交付 ${caseCount} 条用例` : '已交付',
        typeof number === 'number' ? [`生成 Run #${number}`] : []);
    } else if (type === 'run_failed' || type === 'run_cancelled') {
      const title = type === 'run_failed' ? '运行失败' : '运行取消';
      push(event, title, 'failed', '已结束', run.error_message ? [run.error_message] : []);
    }
  }

  for (const [key, { nodeId, value }] of requests) {
    for (const decision of readPublicDecisions(value)) {
      if (value.agent_key === entryAgentKey) {
        for (const tool of decision.deferred) {
          const reason = eventText(tool.reason);
          if (tool.tool === 'retrieve_context' && reason) deferredRetrieval.add(reason);
        }
      }
      const actualAction = actions.get(`${nodeId}:${decision.callId}`);
      if (actualAction && actualAction.tool === decision.tool) {
        actualAction.decisions.push(decision);
      }
    }
    const action = actions.get(`${nodeId}:${eventText(value.action_call_id)}`);
    if (action) {
      action.requests.push(value);
      continue;
    }
    const finished = value.status === 'response_received';
    const interrupted = value.status === 'ended_without_model_response' || failures.has(nodeId) || !!run.finished_at;
    const status = finished ? 'done' : interrupted ? 'failed' : 'running';
    const recordedStart = modelStarts.get(key);
    const attemptStart = nodeStarts.get(nodeId);
    const attemptStartedAt = nodes.get(nodeId)?.started_at;
    const requestStartedAt = eventText(value.started_at);
    // 同一节点的两个开始时间提供时区偏移。按分钟取整避免把写库延迟算入偏移。
    const clockOffset = attemptStart && attemptStartedAt
      ? Math.round((Date.parse(attemptStart.created_at) - Date.parse(attemptStartedAt)) / 60_000) * 60_000
      : 0;
    const historicalOrder = Date.parse(requestStartedAt) + clockOffset;
    const start = {
      id: 0, run_id: run.id, node_run_id: nodeId, sequence: 0,
      event_type: 'model_request_started', payload: value, ...recordedStart, created_at: requestStartedAt,
    };
    const title = value.agent_key === entryAgentKey ? '主模型调用' : '专业模型调用';
    const step = push(start, title, status, finished ? '已收到响应' : interrupted ? '响应中断' : '正在等待模型响应');
    step.orderTime = recordedStart ? Date.parse(recordedStart.created_at) : historicalOrder;
    step.key = key;
    step.requests.push(value);
  }
  steps.sort((left, right) => left.orderTime - right.orderTime || left.start.sequence - right.start.sequence);

  const retrievals = [...actions.values()].filter((activity) => activity.tool === 'retrieve_context').length;
  const goal = steps.find((step) => step.start.event_type === 'run_started');
  if (goal && executionAgentHasTool(run, entryAgentKey, 'retrieve_context')) {
    const ended = events.some((event) => ['run_completed', 'run_failed', 'run_cancelled'].includes(event.event_type));
    if (retrievals) {
      goal.lines.push(`已调用上下文检索 ${retrievals} 次。访问的来源及命中文档见对应节点。`);
    } else {
      goal.lines.push(ended ? 'RAG 知识库 · 本次执行未访问，无文档命中记录。'
        : 'RAG 知识库 · 目前尚无访问记录。');
      goal.lines.push(...[...deferredRetrieval].map((reason) => `模型陈述的暂缓理由 · ${reason}`));
      if (ended && !deferredRetrieval.size) goal.lines.push('本次执行未记录暂缓检索的理由。');
    }
  }
  const active = steps[steps.length - 1];
  if (active === goal && active && run.status === 'running') {
    active.status = 'running';
    active.caption = '正在处理生成目标';
  }
  for (const step of actions.values()) {
    if (step.status === 'running' && (step !== active || run.finished_at)) {
      step.status = 'waiting';
      step.caption = '无完成回执';
    } else if (step.status === 'running' && run.status === 'waiting_approval') {
      step.status = 'waiting';
      step.caption = '等待人工确认';
    }
    if (step.receipts.length && step.status !== 'failed' && step.status !== 'waiting') {
      step.caption = `已收到 ${step.receipts.length} 份回执`;
    }
  }
  return steps;
}

type Props = {
  run: AgentRun;
  entryAgentKey: string;
  caseCount: number;
  entryStage: ReactNode;
};

export function RunActivityTimeline({ run, entryAgentKey, caseCount, entryStage }: Props) {
  const [events, setEvents] = useState<AgentRunEvent[]>([]);
  const [error, setError] = useState(false);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const cursor = useRef(0);
  const list = useRef<HTMLOListElement>(null);
  const [columns, setColumns] = useState(1);
  const live = ['pending', 'running', 'waiting_approval'].includes(run.status);
  const steps = useMemo(() => projectActivities(run, events, caseCount, entryAgentKey), [run, events, caseCount, entryAgentKey]);
  const recent = steps[steps.length - 1];
  const selected = steps.find((step) => step.key === selectedKey);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    async function readEvents() {
      try {
        const page = await getAgentRunEvents(run.id, cursor.current);
        if (stopped) return;
        cursor.current = page.next_sequence;
        if (page.items.length) setEvents((current) => [...current, ...page.items]);
        setError(false);
        if (page.has_more) {
          void readEvents();
          return;
        }
      } catch {
        if (stopped) return;
        setError(true);
      }
      if (live) timer = window.setTimeout(readEvents, 2000);
    }
    void readEvents();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [run.id, live]);

  useLayoutEffect(() => {
    const element = list.current;
    if (!element) return;
    // 读取网格实际排出的列数，折返方向与卡片宽度始终由同一份布局决定。
    const measure = () => {
      const tracks = getComputedStyle(element).gridTemplateColumns;
      setColumns(tracks === 'none' ? 1 : tracks.split(' ').length);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  return (
    <section className="agent-activity" id="agent-model-trace" aria-label="模型调用轨迹">
      {entryStage && <div className="agent-activity-entry">{entryStage}</div>}
      <ol className="agent-activity-list" ref={list}>
        {steps.map((step, index) => {
          const offset = index % columns;
          const reversed = Math.floor(index / columns) % 2 === 1;
          const next = offset === columns - 1 ? 'down' : reversed ? 'left' : 'right';
          return (
            <li key={step.key} className="agent-activity-step"
              data-next={index < steps.length - 1 ? next : undefined}
              style={{ '--trace-shift': reversed ? columns - 1 - 2 * offset : 0 } as CSSProperties}>
              <button
                type="button"
                className="agent-activity-node"
                data-status={step.status}
                aria-pressed={selectedKey === step.key}
                aria-haspopup="dialog"
                onClick={() => setSelectedKey(step.key)}
              >
                <span className="agent-activity-marker" aria-hidden="true">
                  {step.status === 'done' ? <FaCheck /> : step.status === 'failed' ? <FaTimes />
                    : step.status === 'waiting' ? <FaClock /> : <span className="agent-activity-spinner" />}
                </span>
                <span className="agent-activity-copy">
                  <strong>{step.title}</strong>
                  <small className="agent-activity-caption">{step.caption}</small>
                </span>
              </button>
            </li>
          );
        })}
      </ol>
      {!steps.length && !error ? <p className="agent-activity-message">{live ? '等待首条运行记录' : '暂无运行记录'}</p> : null}
      {error ? <p className="agent-activity-message" role="status">运行事件读取失败</p> : null}
      <span className="visually-hidden" role="status">{recent ? `${recent.title}，${recent.caption}` : ''}</span>
      <RunActivityDetails run={run} step={selected} onHide={() => setSelectedKey(null)} />
    </section>
  );
}
