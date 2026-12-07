import { useEffect, useRef, useState } from 'react';

type DesktopStatus = 'unsupported' | 'denied' | 'off' | 'on';
type BrowserPermission = NotificationPermission | 'unsupported';

function browserPermission(): BrowserPermission {
  if (typeof window === 'undefined' || !window.isSecureContext || typeof window.Notification !== 'function') {
    return 'unsupported';
  }
  return window.Notification.permission;
}

function readStored(key: string): string | null {
  try { return window.localStorage.getItem(key); }
  catch { return null; }
}

function writeStored(key: string, value: string) {
  try { window.localStorage.setItem(key, value); }
  catch { /* 浏览器禁止本地存储时，仅保留本标签页内的状态。 */ }
}

function readSeen(key: string): number[] {
  try {
    const value: unknown = JSON.parse(readStored(key) ?? '[]');
    return Array.isArray(value) ? value.filter(Number.isSafeInteger) : [];
  } catch { return []; }
}

export function useApprovalDesktopNotifications({ userId, approvalIds, onOpen }: {
  userId: number;
  approvalIds: readonly number[] | null;
  onOpen: (approvalId: number) => void;
}) {
  const preferenceKey = `agent-approval-desktop:${userId}`;
  const seenKey = `${preferenceKey}:seen`;
  const [permission, setPermission] = useState(browserPermission);
  const [preference, setPreference] = useState(() => ({ key: preferenceKey, enabled: readStored(preferenceKey) === 'on' }));
  const selected = preference.key === preferenceKey && preference.enabled;
  const status: DesktopStatus = permission === 'unsupported' || permission === 'denied'
    ? permission : permission === 'granted' && selected ? 'on' : 'off';
  const seen = useRef(new Set<number>());
  const openNotices = useRef(new Map<number, Notification>());
  const openApproval = useRef(onOpen);
  useEffect(() => { openApproval.current = onOpen; }, [onOpen]);

  useEffect(() => {
    const updatePermission = () => setPermission(browserPermission());
    function updatePreference(event: StorageEvent) {
      if (event.key === preferenceKey || event.key === null) {
        setPreference({ key: preferenceKey, enabled: readStored(preferenceKey) === 'on' });
      }
    }
    setPreference({ key: preferenceKey, enabled: readStored(preferenceKey) === 'on' });
    updatePermission();
    window.addEventListener('focus', updatePermission);
    document.addEventListener('visibilitychange', updatePermission);
    window.addEventListener('storage', updatePreference);
    let active = true;
    let observedPermission: PermissionStatus | undefined;
    if (browserPermission() !== 'unsupported') {
      void navigator.permissions?.query({ name: 'notifications' }).then(value => {
        if (!active) return;
        observedPermission = value;
        value.addEventListener('change', updatePermission);
        updatePermission();
      }).catch(() => {});
    }
    return () => {
      active = false;
      window.removeEventListener('focus', updatePermission);
      document.removeEventListener('visibilitychange', updatePermission);
      window.removeEventListener('storage', updatePreference);
      observedPermission?.removeEventListener('change', updatePermission);
      seen.current.clear();
      for (const notice of openNotices.current.values()) notice.close();
      openNotices.current.clear();
    };
  }, [preferenceKey]);

  useEffect(() => {
    const pending = approvalIds && new Set(approvalIds);
    for (const [id, notice] of openNotices.current) {
      if (status !== 'on' || (pending && !pending.has(id))) {
        openNotices.current.delete(id);
        notice.close();
      }
    }
    if (status !== 'on' || !pending?.size) return;

    let active = true;
    const notifyPending = () => {
      if (!active || browserPermission() !== 'granted') return;
      const delivered = new Set([...readSeen(seenKey), ...seen.current]);
      const foreground = document.visibilityState === 'visible' && document.hasFocus();
      const previousCount = delivered.size;
      for (const id of pending) {
        if (delivered.has(id)) continue;
        // 前台由站内待办提醒，后台交给系统通知。两个入口按同一审批编号去重。
        if (!foreground) {
          let notice: Notification;
          try {
            notice = new window.Notification('有待确认的生成任务', {
              body: '点击返回平台查看问题并答复',
              tag: `agent-approval:${userId}:${id}`,
            });
          } catch { continue; }
          openNotices.current.set(id, notice);
          notice.onclose = () => { openNotices.current.delete(id); };
          notice.onclick = () => {
            notice.close();
            window.focus();
            openApproval.current(id);
          };
        }
        seen.current.add(id);
        delivered.add(id);
      }
      if (delivered.size !== previousCount) writeStored(seenKey, JSON.stringify([...delivered]));
    };
    // 同源标签页先取得同一把锁，再检查是否已提醒。
    if (navigator.locks) void navigator.locks.request(seenKey, notifyPending).catch(notifyPending);
    else notifyPending();
    return () => { active = false; };
  }, [approvalIds, seenKey, status, userId]);

  async function enable() {
    try {
      const current = browserPermission();
      const next = current === 'default' ? await window.Notification.requestPermission() : current;
      if (next === 'granted') {
        writeStored(preferenceKey, 'on');
        setPreference({ key: preferenceKey, enabled: true });
      }
      setPermission(next);
    } catch { setPermission(browserPermission()); }
  }

  function disable() {
    writeStored(preferenceKey, 'off');
    setPreference({ key: preferenceKey, enabled: false });
  }

  return { status, enable, disable };
}
