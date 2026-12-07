"""用同段共现的查询词和已有召回分对候选原文重排。"""

from __future__ import annotations

from collections import Counter, defaultdict
from math import fsum, log1p, sqrt
from typing import Callable

from modules.knowledge_base_components.query.query_rewriter import lexical_terms, matched_phrases


_WINDOW_CHARS = 160


def _window_support(chunks, windows, question):
    """一篇文档只计一次词频，以加权覆盖度衡量每个局部原文窗口。"""
    terms = set(lexical_terms(question))
    document_terms = defaultdict(set)
    matches = []
    for chunk, chunk_windows in zip(chunks, windows):
        hits = [terms.intersection(tokens) for _, _, tokens in chunk_windows]
        matches.append(hits)
        document_id = str(chunk.get("doc_id") or chunk.get("filename") or chunk.get("chunk_id"))
        document_terms[document_id].update(*hits)

    frequency = Counter(term for present in document_terms.values() for term in present)
    size = len(document_terms)
    idf = {term: log1p((size - count + 0.5) / (count + 0.5)) for term, count in frequency.items()}
    weights = [[fsum(idf[term] for term in hit) for hit in row] for row in matches]
    norm = sqrt(max(max(row) for row in weights) * fsum(idf.values()))
    return [[(weight / norm if norm else 0.0, hit) for weight, hit in zip(weight_row, hit_row)]
            for weight_row, hit_row in zip(weights, matches)]


def rerank_chunks(
    chunks: list[dict],
    question: str,
    top_k: int,
    external_reranker: Callable[[list[dict], str, int], list[dict]] | None = None,
    *,
    upstream_change: str = "",
    downstream_question: str = "",
) -> list[dict]:
    """
    对召回结果进行重排。

    参数：
    - chunks: 候选 chunk 列表
    - question: 原始问题
    - top_k: 输出数量上限
    - external_reranker: 预留给阶段三接入外部重排器
    """
    if not chunks:
        return []

    if external_reranker:
        try:
            result = external_reranker(chunks, question, top_k)
            if isinstance(result, list):
                return result[: max(1, int(top_k))]
        except Exception:
            # 外部重排失败时回退到内置规则，确保主链路可用。
            pass

    stride = _WINDOW_CHARS // 2
    windows = []
    for chunk in chunks:
        body = str(chunk.get("chunk_text") or "")
        row = []
        for start in range(0, max(1, len(body) - stride), stride):
            passage = body[start:start + _WINDOW_CHARS]
            row.append((start, passage, lexical_terms(passage)))
        windows.append(row)

    subject = upstream_change or question
    upstream = _window_support(chunks, windows, subject)
    downstream = _window_support(chunks, windows, downstream_question) if downstream_question else None
    has_lexical_evidence = any(score for row in upstream for score, _ in row) or (
        downstream is not None and any(score for row in downstream for score, _ in row)
    )
    scored = []
    for i, chunk in enumerate(chunks):
        scores = [score for score, _ in upstream[i]]
        if downstream is not None:
            # 同一窗口同时谈及变更对象与下游规则时加权。只写下游规则的独立规范仍能凭自身证据入选。
            scores = [(focus + sqrt(source * focus)) / 2 for source, (focus, _) in zip(scores, downstream[i])]
        best = max(range(len(scores)), key=scores.__getitem__)
        start, passage, _ = windows[i][best]
        source, hits = upstream[i][best]
        item = dict(chunk)
        item["passage_span"] = (start, start + len(passage))
        item["passage_support"] = round(scores[best], 6)
        if downstream is not None:
            focus, focus_hits = downstream[i][best]
            item["upstream_support"] = round(source, 6)
            item["upstream_hit_terms"] = matched_phrases(subject, passage, hits)
            item["downstream_support"] = round(focus, 6)
            item["downstream_hit_terms"] = matched_phrases(downstream_question, passage, focus_hits)
            hits = hits | focus_hits
        item["passage_hit_terms"] = matched_phrases(question, passage, hits)
        base_score = float(chunk.get("score") or 0.0)
        final_score = (base_score + 4 * scores[best]) / 5 if has_lexical_evidence else base_score
        item["base_score"] = base_score
        item["bonus_score"] = final_score - base_score
        item["final_score"] = final_score
        scored.append(item)

    scored.sort(key=lambda x: float(x.get("final_score") or 0.0), reverse=True)
    return scored[: max(1, int(top_k))]
