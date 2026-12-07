"""把已验收的行动回执投影为用户可读的执行日志。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.db.model_defs import AgentNodeRun, AgentRunEvent
from .checkpoint_storage import call_records, compact_checkpoint, receipt_records, store_for_node, unpack_record
from .serialization import strict_json_loads


_CONTEXT_SOURCE_NAMES = {
    'project_knowledge': '项目知识库',
    'user_preference': '用户偏好',
    'long_term_memory': '长期记忆',
    'validated_feedback': '已确认反馈',
    'short_term_state': '本次运行状态',
}

_RETRIEVAL_REASONS = {
    'source_kind_not_requested': '本轮未请求此来源',
    'project_scope_mismatch': '候选超出当前项目范围',
    'user_scope_mismatch': '候选超出当前用户范围',
    'unavailable': '来源不可用',
    'revoked': '来源已撤销',
    'stale': '来源版本已过期',
    'candidate_budget_exceeded': '超出候选条数上限',
    'character_budget_exceeded': '超出上下文字数预算',
    'no_hit': '检索未返回匹配片段',
    'no_usable_chunks': '检索未返回可用片段',
    'retrieval_error': '检索执行出错',
    'failed_after_retry': '检索重试后仍失败',
    'invalid_retrieval_response': '检索结果格式无效',
    'document_revision_unavailable': '无法确认文档当前版本',
    'retrieval_chunk_anchor_unavailable': '无法定位片段在原文中的位置',
}


def _recorded_object(value: object) -> dict:
    if isinstance(value, str):
        try:
            value = strict_json_loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _identifiers(title: str, values: list[str]) -> str:
    listed = '、'.join(values[:12])
    suffix = f'等 {len(values)} 条' if len(values) > 12 else ''
    return f'{title} {listed}{suffix}'


def _argument_lines(tool: str, arguments: dict) -> list[str]:
    if tool == 'retrieve_context':
        query = arguments.get('query')
        if isinstance(query, dict):
            query = ' → '.join(str(query.get(key) or '') for key in ('upstream_change', 'downstream_question'))
        kinds = [_CONTEXT_SOURCE_NAMES.get(kind, kind) for kind in arguments.get('source_kinds', [])]
        return ([f'检索目标 · {query[:350]}'] if query else []) + ([f"检索范围 · {'、'.join(kinds)}"] if kinds else [])
    if tool == 'report_issue':
        return [f"上报依据 · {arguments['reason'][:400]}"] if arguments.get('reason') else []
    if tool in {'append_cases', 'patch_cases'}:
        items = arguments.get('cases', []) if tool == 'append_cases' else arguments.get('patches', [])
        lines = [f'本次提交 {len(items)} 条用例']
        for item in items:
            case = item.get('content', item)
            references = '、'.join(case.get('source_refs') or [])
            lines.append(f"{item.get('case_id', '')} {case.get('title', '')} · {references}".strip()[:450])
        return lines
    for key, label in (('evidence_ids', '请求的需求证据'), ('page_numbers', '请求的页面'), ('case_ids', '请求的用例')):
        if values := arguments.get(key):
            return [_identifiers(label, [str(value) for value in values])]
    return []


def _review_lines(db, node, checkpoint, store, call_id):
    records = call_records(db, node, checkpoint, parent_tool_call_id=call_id)
    lines = []
    witnesses = 0
    for record in records.values():
        output = unpack_record(store, record, ('output',))['output']
        witnesses += len(output.get('witness_checks') or [])
        for item in output.get('source_checks') or []:
            for branch in item.get('branches') or []:
                if branch.get('disposition') == 'gap':
                    lines.append(f"覆盖缺口 · {item['evidence_id']} · {branch['rule'][:500]}")
        for item in output.get('business_questions') or []:
            lines.append(f"业务待确认 · {item['reason'][:500]}")
        for item in output.get('issue_resolutions') or []:
            outcome = {'resolved': '已解决', 'open': '仍待处理', 'needs_human': '待人工确认'}.get(item['resolution'], item['resolution'])
            lines.append(f"{outcome} · {item['issue_id']} · {item['reason'][:500]}")
        for item in output.get('case_checks') or []:
            verdict = '适用性通过' if item['valid'] else '适用性待修订'
            lines.append(f"{item['case_id']} · {verdict} · {item['scope_reason'][:500]}")
    if witnesses:
        lines.insert(0, f'步骤核对 · {witnesses} 条验证记录')
    return lines


def _retrieval_log(result: dict, arguments: dict) -> dict:
    lines = _argument_lines('retrieve_context', arguments)
    manifest = result.get('manifest')
    if not isinstance(manifest, dict):
        return {'lines': [*lines, '本轮未保存检索候选清单。'], 'hits': []}
    selected = manifest.get('selected') or []
    requested_knowledge = 'project_knowledge' in arguments.get('source_kinds', [])
    refs = result.get('source_refs', [None] * len(selected))
    knowledge = [(ref, item) for ref, item in zip(refs, selected, strict=True)
                 if item.get('source', {}).get('source_kind') == 'project_knowledge']
    query = result.get('query_ref')
    heading = f'检索 {query}' if query else '本轮检索'
    summary = f'选入 {len(selected)} 条上下文'
    if requested_knowledge:
        documents = {item.get('evidence', {}).get('document_id') for _, item in knowledge}
        documents.discard(None)
        if knowledge and len(knowledge) == len(selected):
            summary = f'选入项目知识库中 {len(documents)} 份文档的 {len(knowledge)} 条片段'
        else:
            summary += f'，项目知识库命中 {len(documents)} 份文档、{len(knowledge)} 条片段'
    lines.append(f'{heading} · {summary}。')
    hits = []
    for ref, item in knowledge:
        evidence = item.get('evidence') or {}
        filename = evidence.get('filename') or f"文档 #{evidence.get('document_id', '未知')}"
        anchor = evidence.get('anchor') or {}
        location = None
        if anchor.get('page_number'):
            location = f"第 {anchor['page_number']} 页"
        elif anchor.get('line_from'):
            location = f"第 {anchor['line_from']}–{anchor.get('line_to', anchor['line_from'])} 行"
        match_fields = (('upstream_hit_terms', '上游'), ('downstream_hit_terms', '下游'))
        if not any(key in evidence for key, _ in match_fields):
            match_fields = (('passage_hit_terms', '片段'),)
        hits.append({
            'ref': ref, 'filename': filename, 'location': location, 'score': item.get('score'),
            'routes': evidence.get('retrieval_routes') or [],
            'matches': [
                {'label': label, 'terms': evidence[key] or []}
                for key, label in match_fields
                if key in evidence
            ],
        })
    for item in manifest.get('rejected') or []:
        if item.get('source', {}).get('source_kind') != 'project_knowledge':
            continue
        evidence = item.get('evidence') or {}
        reason = item.get('reason')
        if reason in {'project_scope_mismatch', 'user_scope_mismatch'}:
            lines.append(f"候选未采用 · {_RETRIEVAL_REASONS[reason]}")
            continue
        subject = evidence.get('filename')
        if not subject and evidence.get('document_id') is not None:
            subject = f"文档 #{evidence['document_id']}"
        reason = evidence.get('retrieval_status') or reason
        reason = _RETRIEVAL_REASONS.get(reason, reason or '未记录原因')
        lines.append(' · '.join(part for part in ('未采用', subject, reason) if part))
    return {'lines': lines, 'hits': hits}


def _result_lines(tool: str, result: dict) -> list[str]:
    if tool == 'record_business_impact':
        report = result.get('business_impact') or {}
        labels = {'explicit': '原文明示', 'supported': '知识库有依据', 'unconfirmed': '待核验'}
        lines = [f"项目知识库检索 · {len(report.get('knowledge_queries') or [])} 次"]
        queries = {item['query_ref']: item['dependency'] for item in report.get('knowledge_queries') or []
                   if 'query_ref' in item}
        for area in report.get('areas') or []:
            lines.extend([
                f"{labels[area['status']]} · {area['area']} · {area['change']}",
                f"判断依据 · {area['basis']}",
                _identifiers('需求证据', area['requirement_refs']),
            ])
            for ref in area.get('query_refs', []):
                dependency = queries[ref]
                lines.append(f"定向检索 {ref} · {dependency['upstream_change']} → {dependency['downstream_question']}")
            for evidence in area['knowledge_evidence']:
                filename = evidence.get('filename') or evidence['source_id']
                anchor = evidence.get('anchor') or {}
                if page := anchor.get('page_number'):
                    filename += f' · 第 {page} 页'
                elif row := anchor.get('line_from'):
                    filename += f" · 第 {row}–{anchor.get('line_to', row)} 行"
                role = {'historical_test_case': '历史测试用例（回归线索）', 'project_document': '项目文档'}.get(evidence.get('source_role'))
                lines.append(' · '.join(part for part in ('知识库依据', evidence.get('source_ref'), role, filename) if part))
        return lines
    if tool == 'request_review':
        verdict = {'approved': '通过', 'needs_human': '待人工确认', 'changes_requested': '需要修订'}.get(
            result.get('verdict'), '已完成',
        )
        cases = result.get('checked_case_ids') or []
        lines = [f'评审{verdict} · 核查 {len(cases)} 条用例 · 待处理 {len(result.get("open_issue_ids") or [])} 项']
        if cases:
            lines.append(_identifiers('核查用例', cases))
        if issues := result.get('open_issue_ids'):
            lines.append(_identifiers('待处理问题', issues))
        return lines
    if tool == 'finish_generation' and result.get('completed') is True:
        return ['已通过用例数量、覆盖目标、未决问题及当前版本独立评审校验']
    for key, label in (('created_case_ids', '新增用例'), ('changed_case_ids', '修订用例'),
                       ('requested_issue_ids', '待确认问题'), ('changed_coverage_ids', '更新覆盖目标')):
        if result.get(key):
            return [_identifiers(label, result[key])]
    if tool == 'read_source' and result.get('evidence_id'):
        return [f"读取需求证据 {result['evidence_id']}"]
    return []


def read_action_log(db: Session, *, run_id: int, sequence: int) -> dict:
    event = db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == run_id, AgentRunEvent.sequence == sequence))
    if event is None or event.event_type not in {'agent_action_completed', 'agent_action_failed'}:
        return {'lines': []}
    call_id = (event.payload or {}).get('tool_call_id')
    node = db.get(AgentNodeRun, event.node_run_id) if event.node_run_id else None
    if not call_id or node is None or node.run_id != run_id:
        return {'lines': []}
    checkpoint = compact_checkpoint(node)
    if checkpoint is None:
        return {'lines': []}
    receipt = receipt_records(db, node, checkpoint, tool_call_id=call_id).get(call_id)
    if not receipt:
        return {'lines': []}
    store = store_for_node(db, node)
    if receipt.get('status') == 'failed':
        if error_type := receipt.get('error_type'):
            return {'lines': [f'失败类型 {error_type}']}
        return {'lines': []}
    tool = receipt['tool_key']
    saved = unpack_record(store, receipt, ('arguments', 'result'))
    result = _recorded_object((saved.get('result') or {}).get('output'))
    arguments = _recorded_object((saved.get('arguments') or {}).get('arguments_json'))
    if tool == 'retrieve_context':
        return _retrieval_log(result, arguments)
    lines = _result_lines(tool, result) + _argument_lines(tool, arguments)
    if tool == 'request_review':
        lines.extend(_review_lines(db, node, checkpoint, store, call_id))
    return {'lines': lines}
