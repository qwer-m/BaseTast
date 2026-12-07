import { useEffect, useRef, useState } from 'react';
import { getErrorText } from '../../../utils/api';
import { evaluateTestCasesRequest, waitForEvaluation } from './evaluationService';
import type { EvaluationSource } from './types';

type Draft = { text: string; file: File | null; baseline: string };

// 按项目、文档、生成运行和报告版本隔离草稿，切回同一份材料时可以继续编辑。
async function draftStore(key: string, value?: Draft | null): Promise<Draft | null> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const open = indexedDB.open('ai-test-platform-evaluation-drafts', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('compare-files');
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
  try {
    return await new Promise<Draft | null>((resolve, reject) => {
      const tx = db.transaction('compare-files', value === undefined ? 'readonly' : 'readwrite');
      const store = tx.objectStore('compare-files');
      const request = value === undefined ? store.get(key) : value === null ? store.delete(key) : store.put(value, key);
      tx.oncomplete = () => resolve(value === undefined ? request.result ?? null : null);
      tx.onabort = tx.onerror = () => reject(tx.error);
    });
  } finally { db.close(); }
}

export function useEvaluationActions(source: EvaluationSource | null, onLog: (message: string) => void, refreshSource: () => void) {
  const initial = source?.evaluation;
  const [artifact, setArtifact] = useState(initial);
  const [draft, setDraft] = useState<Draft>({
    text: initial?.reference_content ?? '', file: null,
    baseline: initial?.evaluation.requirement_baseline.groups.map(group => group.point).join('\n') ?? '',
  });
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [evaluationRound, setEvaluationRound] = useState<number | null>(null);
  const live = useRef(true);
  const edited = useRef(false);
  const submitting = useRef(false);
  const draftKey = source && [source.project_id, source.document_id, source.run_id, artifact?.evaluation_run_id ?? 0].join('/');
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  useEffect(() => {
    if (!draftKey) return;
    let active = true;
    draftStore(draftKey).then(stored => {
      if (active && stored && !edited.current) {
        const { text, file, baseline } = stored;
        setDraft({ text, file, baseline });
        setDirty(file != null || text !== (initial?.reference_content ?? '')
          || baseline !== (initial?.evaluation.requirement_baseline.groups.map(group => group.point).join('\n') ?? ''));
      }
    }).catch(() => {});
    return () => { active = false; };
  }, [draftKey, initial]);

  function edit(update: Partial<Draft>) {
    edited.current = true;
    const next = { ...draft, ...update };
    setDraft(next);
    setDirty(true);
    setError('');
    if (draftKey) void draftStore(draftKey, next).catch(() => {});
  }
  async function evaluate() {
    if (!source || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError('');
    setEvaluationRound(null);
    let started = false;
    try {
      const form = new FormData();
      form.append('project_id', String(source.project_id));
      form.append('requirement_doc_id', String(source.document_id));
      form.append('run_id', String(source.run_id));
      form.append('baseline_groups', JSON.stringify(draft.baseline.split(/\r?\n/).map(line => line.trim()).filter(Boolean)));
      if (draft.file) form.append('file', draft.file);
      else form.append('reference_content', draft.text.trim());
      const { run } = await evaluateTestCasesRequest(form);
      started = true;
      onLog(`生成 Run #${source.generation_number} 已启动第 ${run.evaluation_round} 轮评测`);
      if (!live.current) return;
      setEvaluationRound(run.evaluation_round);
      const result = await waitForEvaluation(source.project_id, source.run_id, run.id, () => live.current);
      if (!live.current || !result) return;
      if (draftKey) void draftStore(draftKey, null).catch(() => {});
      loadArtifact(result);
      onLog(`生成 Run #${source.generation_number} 第 ${result.evaluation_round} 轮评测已完成`);
    } catch (reason) {
      if (live.current) setError(getErrorText(reason));
    } finally {
      submitting.current = false;
      if (live.current) setBusy(false);
      if (live.current && started) refreshSource();
    }
  }
  function loadArtifact(result: NonNullable<EvaluationSource['evaluation']>) {
    setArtifact(result);
    setDirty(false);
    setDraft({ text: result.reference_content, file: null,
      baseline: result.evaluation.requirement_baseline.groups.map(group => group.point).join('\n') });
  }

  return { draft, edit, artifact: dirty ? null : artifact, busy, error, evaluationRound, evaluate };
}
