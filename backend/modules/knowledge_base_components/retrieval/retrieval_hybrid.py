from __future__ import annotations

import hashlib
import re
from typing import Any

from core.db.model_defs import KnowledgeDocument
from modules.knowledge_base_components.query.query_rewriter import lexical_terms


def _clamp01(value: float) -> float:
    """把分数限制在 [0,1] 区间。"""
    return max(0.0, min(1.0, float(value)))


def find_hit_terms(text: str, terms: list[str]) -> list[str]:
    present = set(lexical_terms(text))
    return [term for term in terms if term in present]


def _split_passages(text: str, max_chars: int = 500) -> list[str]:
    """
    将文档文本拆成可读片段，用于关键词召回候选。

    这里不引入新依赖，用简单规则分段：
    - 按换行和中文句号等标点切分；
    - 超长片段再按固定长度二次切分。
    """
    source = str(text or "").strip()
    if not source:
        return []

    # 空行及知识库页标记是段界。保留段内原始换行，片段才能反查真实页码或行号。
    paragraphs = re.split(r"(?:\r?\n){2,}|【第\s*\d+\s*页】", source)
    chunks: list[str] = []
    limit = max(120, int(max_chars))
    for paragraph in paragraphs:
        start = 0
        while start < len(paragraph):
            end = min(start + limit, len(paragraph))
            if end < len(paragraph):
                breaks = list(re.finditer(r"[。！？；;.!?\n]", paragraph[start:end]))
                if breaks:
                    end = start + breaks[-1].end()
            if part := paragraph[start:end].strip():
                chunks.append(part)
            start = end
    return chunks


def build_keyword_candidates(
    *,
    query: str,
    documents: list[KnowledgeDocument],
    query_source: str,
    top_docs: int = 8,
    per_doc_chunks: int = 2,
) -> list[dict[str, Any]]:
    """
    从项目文档中构造关键词候选（补足纯向量召回盲区）。

    设计目的：
    - 当 query 包含“销售/考勤/打卡”等业务词时，文件名命中可直接拉起候选；
    - 避免向量空间里“泛化文档”长期霸榜。
    """
    terms = lexical_terms(query)
    if not terms:
        return []

    scored_docs: list[tuple[float, KnowledgeDocument, list[str], list[str]]] = []
    for doc in documents:
        title = str(doc.filename or "")
        body_text = str(doc.content or doc.summary or "")
        if not body_text:
            continue

        title_hits = find_hit_terms(title, terms)
        # 中文注释：正文仅截取前 4 万字符用于匹配，兼顾性能与召回。
        content_hits = find_hit_terms(body_text[:40000], terms)

        if not title_hits and not content_hits:
            continue

        title_score = len(title_hits) / max(1, len(terms))
        keyword_score = len(content_hits) / max(1, len(terms))
        # 标题命中更稀疏、更可靠，给稍高权重。
        doc_score = (0.65 * title_score) + (0.35 * keyword_score)
        scored_docs.append((doc_score, doc, title_hits, content_hits))

    scored_docs.sort(key=lambda x: x[0], reverse=True)
    selected_docs = scored_docs[: max(1, int(top_docs))]

    candidates: list[dict[str, Any]] = []
    per_doc = max(1, int(per_doc_chunks))

    for doc_score, doc, title_hits, content_hits in selected_docs:
        text = str(doc.content or doc.summary or "")
        passages = _split_passages(text, max_chars=500)
        if not passages:
            continue

        passage_scored: list[tuple[float, str, list[str]]] = []
        for passage in passages:
            p_hits = find_hit_terms(passage, terms)
            if not p_hits:
                continue
            p_score = len(p_hits) / max(1, len(terms))
            passage_scored.append((p_score, passage, p_hits))

        # 中文注释：若正文没有命中片段，仍保留文档首段作为弱候选。
        if not passage_scored:
            lead = passages[0]
            passage_scored = [(0.05, lead, [])]

        passage_scored.sort(key=lambda x: x[0], reverse=True)
        for p_score, passage, p_hits in passage_scored[:per_doc]:
            candidates.append(
                {
                    "chunk_text": passage,
                    "chunk_id": f"kw:{doc.id}:{hashlib.sha256(passage.encode()).hexdigest()}",
                    "chunk_source": "raw",
                    "query_source": query_source,
                    "query": query,
                    # 关键词候选没有向量距离，先给中性分，后续融合打分会覆盖。
                    "score": 0.35,
                    "distance": None,
                    "filename": doc.filename,
                    "doc_type": doc.doc_type,
                    "doc_id": doc.id,
                    "metadata": {
                        "doc_id": doc.id,
                        "filename": doc.filename,
                        "doc_type": doc.doc_type,
                        "keyword_candidate": True,
                    },
                    "recall_routes": [f"{query_source}_keyword"],
                    "query_terms": terms,
                    "title_hit_terms": title_hits,
                    "content_hit_terms": p_hits,
                    "title_score": _clamp01(len(title_hits) / max(1, len(terms))),
                    "keyword_score": _clamp01(p_score),
                    "doc_keyword_score": _clamp01(doc_score),
                }
            )

    return candidates


def apply_hybrid_scores(
    *,
    chunks: list[dict[str, Any]],
    query: str,
    retrieval_mode: str,
    vector_weight: float,
    keyword_weight: float,
    title_weight: float,
) -> None:
    """
    在候选 chunk 上计算可解释融合分。原地更新字段：
    - vector_score / keyword_score / title_score
    - fusion_score
    - title_hit_terms / content_hit_terms
    """
    mode = str(retrieval_mode or "hybrid").lower()
    terms = lexical_terms(query)

    raw_weights = {
        "vector": max(0.0, float(vector_weight)),
        "keyword": max(0.0, float(keyword_weight)),
        "title": max(0.0, float(title_weight)),
    }
    weight_sum = sum(raw_weights.values())
    if weight_sum <= 1e-9:
        normalized = {"vector": 0.6, "keyword": 0.25, "title": 0.15}
    else:
        normalized = {k: v / weight_sum for k, v in raw_weights.items()}

    for chunk in chunks:
        text = str(chunk.get("chunk_text") or "")
        title = str(chunk.get("filename") or "")

        title_hits = list(chunk.get("title_hit_terms") or find_hit_terms(title, terms))
        content_hits = list(chunk.get("content_hit_terms") or find_hit_terms(text, terms))

        title_score = _clamp01(float(chunk.get("title_score") or (len(title_hits) / max(1, len(terms)))))
        keyword_score = _clamp01(float(chunk.get("keyword_score") or (len(content_hits) / max(1, len(terms)))))
        vector_score = _clamp01(float(chunk.get("score") or 0.0))

        if mode == "vector":
            fusion = vector_score
        elif mode in {"keyword", "bm25"}:
            # 中文注释：当前先用轻量词匹配模拟 BM25 风格排序，避免引入新依赖。
            fusion = (0.8 * keyword_score) + (0.2 * title_score)
        else:
            fusion = (
                normalized["vector"] * vector_score
                + normalized["keyword"] * keyword_score
                + normalized["title"] * title_score
            )

        chunk["query_terms"] = terms
        chunk["title_hit_terms"] = title_hits
        chunk["content_hit_terms"] = content_hits
        chunk["title_score"] = title_score
        chunk["keyword_score"] = keyword_score
        chunk["vector_score"] = vector_score
        chunk["fusion_score"] = _clamp01(fusion)
        chunk["score"] = chunk["fusion_score"]
        chunk["retrieval_mode"] = mode
