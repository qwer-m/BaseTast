import { useEffect, useRef, useState } from 'react';
import { listRequirementDocuments } from '../../agent-platform/agentApi';
import { currentRequirement, rememberRequirement } from '../../agent-platform/requirementSelection';
import type { RequirementDocumentOption } from '../../agent-platform/types';
import { getErrorText } from '../../../utils/api';
import { fetchEvaluationSource } from './evaluationService';
import type { EvaluationSource } from './types';

export function useEvaluationResources(projectId: number, visible: boolean) {
  const [documents, setDocuments] = useState<RequirementDocumentOption[]>([]);
  const [selection, select] = useState<{ documentId: number; generationNumber?: number } | null>(null);
  const [source, setSource] = useState<EvaluationSource | null>(null);
  const [draftId, setDraftId] = useState<string | null>(null);
  const [runError, setRunError] = useState('');
  const [documentError, setDocumentError] = useState('');
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const document = documents.find(row => row.id === selection?.documentId);

  const selectedId = useRef<number | null>(null);
  useEffect(() => {
    if (!visible) return;
    let active = true;
    setDocumentError('');
    listRequirementDocuments(projectId, true).then(rows => {
      if (!active) return;
      setDocuments(rows);
      const previous = currentRequirement(projectId);
      const chosen = rows.find(row => row.id === previous) ?? rows.reduce<RequirementDocumentOption | undefined>((latest, row) => !latest || row.id > latest.id ? row : latest, undefined);
      if (chosen && chosen.id !== selectedId.current) {
        selectedId.current = chosen.id;
        setSource(null);
        setDraftId(null);
        setRunError('');
        select({ documentId: chosen.id });
      }
    }).catch(error => { if (active) setDocumentError(getErrorText(error)); });
    return () => { active = false; };
  }, [projectId, reload, visible]);

  useEffect(() => {
    if (!selection || document?.parse_status !== 'success') return;
    let active = true;
    setLoading(true);
    fetchEvaluationSource(projectId, selection.documentId, selection.generationNumber).then(result => {
      if (active) setSource(result);
    }).catch(error => { if (active) setRunError(getErrorText(error)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [projectId, selection, document?.parse_status]);

  function bind(documentId: number, generationNumber?: number) {
    setSource(null);
    setDraftId(generationNumber === undefined ? null : String(generationNumber));
    setRunError('');
    setDocumentError('');
    setLoading(false);
    selectedId.current = documentId;
    select({ documentId, generationNumber });
    rememberRequirement(projectId, documentId);
  }
  const runText = draftId ?? String(source?.generation_number ?? '');
  const bound = Boolean(source && source.document_id === document?.id && document.parse_status === 'success'
    && runText === String(source.generation_number));
  function applyRun() {
    if (!document) return;
    const id = Number(runText);
    if (!/^[1-9]\d*$/.test(runText) || !Number.isSafeInteger(id)) {
      setRunError('无效生成编号，请输入正整数');
      return;
    }
    bind(document.id, id);
  }
  return { documents, document, source, bound, loading, documentError, runError, runText,
    changeRunText: (value: string) => { setDraftId(value); setRunError(''); },
    bind, applyRun, refreshSource: () => select(current => current && { ...current }),
    retryDocuments: () => setReload(n => n + 1) };
}
