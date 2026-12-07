import { useEffect, useMemo, useRef, useState } from 'react';
import { Badge, Button, Modal } from 'react-bootstrap';
import { FiBell } from 'react-icons/fi';
import { getErrorText } from '../../utils/api';
import { emitFeedback } from '../../utils/feedback';
import { decideAgentApproval, listPendingAgentConfirmations } from '../agent-platform/agentApi';
import { AgentConflictModal } from '../pages/AgentConflictModal';
import { useApprovalDesktopNotifications } from './useApprovalDesktopNotifications';

type Feed = Awaited<ReturnType<typeof listPendingAgentConfirmations>>;
const POLL_INTERVAL = 5000;

function usePendingConfirmations() {
  const [items, setItems] = useState<Feed | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const refresh = () => setRevision(previous => previous + 1);

  useEffect(() => {
    let active = true;
    let loading = false;
    let timer: number | undefined;
    async function load() {
      if (!active || loading) return;
      window.clearTimeout(timer);
      loading = true;
      try {
        const pending = await listPendingAgentConfirmations();
        if (active) {
          setItems(pending);
          setError('');
        }
      } catch (failure) {
        if (active) setError(getErrorText(failure) || '读取待确认事项失败');
      } finally {
        loading = false;
        if (active) timer = window.setTimeout(() => void load(), POLL_INTERVAL);
      }
    }
    function onVisible() {
      if (document.visibilityState === 'visible') void load();
    }
    void load();
    window.addEventListener('focus', onVisible);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      active = false;
      window.clearTimeout(timer);
      window.removeEventListener('focus', onVisible);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [revision]);

  function complete(approvalId: number) {
    setItems(previous => previous?.filter(item => item.approval.id !== approvalId) ?? null);
    refresh();
  }

  return { items, error, refresh, complete };
}

export function PendingConfirmationCenter({ userId }: { userId: number }) {
  const feed = usePendingConfirmations();
  const [showList, setShowList] = useState(false);
  const [selected, setSelected] = useState<Feed[number] | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [permissionPending, setPermissionPending] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const count = feed.items?.length ?? 0;

  function openApproval(approvalId: number) {
    if (selected) return;
    const item = feed.items?.find(entry => entry.approval.id === approvalId);
    if (!item) {
      feed.refresh();
      setShowList(true);
      return;
    }
    setShowList(false);
    setSubmitError(null);
    setSelected(item);
  }

  const approvalIds = useMemo(
    () => feed.error ? null : feed.items?.map(item => item.approval.id) ?? null,
    [feed.error, feed.items],
  );
  const desktop = useApprovalDesktopNotifications({ userId, approvalIds, onOpen: openApproval });

  function closeApproval() {
    setSelected(null);
    window.requestAnimationFrame(() => triggerRef.current?.focus());
  }

  async function submit(answers: Record<string, string>) {
    if (!selected) return false;
    const { approval } = selected;
    setSubmitError(null);
    try {
      const result = await decideAgentApproval(approval.id, true, '', answers);
      feed.complete(approval.id);
      if (result.status === 'already_decided') {
        emitFeedback({ level: 'info', message: `生成任务 的待确认事项已处理。` });
      } else {
        emitFeedback({ level: 'success', message: `生成任务 的答复已提交，任务已重新入队。` });
      }
      return true;
    } catch (failure) {
      setSubmitError(getErrorText(failure));
      return false;
    }
  }

  async function enableDesktop() {
    setPermissionPending(true);
    try {
      await desktop.enable();
    } finally {
      setPermissionPending(false);
    }
  }

  return <>
    <Button ref={triggerRef} variant="light" size="sm" title="待确认"
      className="btn-light-pro d-flex align-items-center gap-2 bg-body shadow-sm text-secondary"
      aria-label={count ? `待确认，${count} 条` : '待确认'} aria-haspopup="dialog"
      onClick={() => { feed.refresh(); setShowList(true); }}>
      <FiBell aria-hidden="true" />
      <span className="d-none d-lg-inline">待确认</span>
      {count > 0 && <Badge bg="warning" text="dark" aria-hidden="true">{count}</Badge>}
    </Button>
    <span className="visually-hidden" role="status">{count > 0 && `有 ${count} 条生成事项待确认`}</span>

    {showList && <Modal show onHide={() => setShowList(false)} animation={false} centered scrollable
      aria-labelledby="pending-confirmations-title">
      <Modal.Header closeButton closeLabel="关闭">
        <Modal.Title as="h2" id="pending-confirmations-title">待确认{count ? ` · ${count} 条` : ''}</Modal.Title>
      </Modal.Header>
      <Modal.Body>
        {feed.error && <p role="alert" className="text-danger">{feed.error}
          <Button variant="link" size="sm" onClick={feed.refresh}>重试</Button>
        </p>}
        {!feed.error && feed.items === null && <p role="status">正在读取待确认事项…</p>}
        {feed.items?.length === 0 && !feed.error && <p className="mb-0">暂无待确认事项。</p>}
        {!!count && <ul className="list-group">
          {feed.items?.map(({ approval, projectName, questionCount }) => (
            <li className="list-group-item d-flex flex-wrap align-items-center justify-content-between gap-2" key={approval.id}>
              <div className="text-break">
                <strong>{projectName}</strong>
                <div className="text-body-secondary small">生成任务 · {questionCount} 项待确认</div>
              </div>
              <Button variant="outline-primary" size="sm" aria-label={`查看当前生成任务 的待确认问题`}
                onClick={() => openApproval(approval.id)}>查看问题</Button>
            </li>
          ))}
        </ul>}
      </Modal.Body>
      <Modal.Footer className="justify-content-between">
        <small id="approval-desktop-status" className="text-body-secondary" role="status">
          {desktop.status === 'on' && '桌面通知已开启，平台页面打开时可接收。'}
          {desktop.status === 'off' && '开启后，切到其他应用也可收到提醒。'}
          {desktop.status === 'denied' && '通知权限已拒绝，可在浏览器的站点设置中调整。'}
          {desktop.status === 'unsupported' && '当前页面无法使用桌面通知，可在 HTTPS 或本机地址下使用受支持的浏览器。'}
        </small>
        {(desktop.status === 'on' || desktop.status === 'off') && (
          <Button variant={desktop.status === 'on' ? 'outline-secondary' : 'outline-primary'} size="sm"
            disabled={permissionPending} aria-describedby="approval-desktop-status"
            onClick={desktop.status === 'on' ? desktop.disable : () => void enableDesktop()}>
            {desktop.status === 'on' ? '关闭桌面通知' : permissionPending ? '等待浏览器授权…' : '开启桌面通知'}
          </Button>
        )}
      </Modal.Footer>
    </Modal>}

    {selected && <AgentConflictModal key={selected.approval.id} approval={selected.approval} show
      contextLabel={`${selected.projectName} · 生成任务`}
      onHide={closeApproval} onComplete={submit} submitError={submitError} />}
  </>;
}
