"""
查询改写模块（RAG 第二阶段检索治理）。

设计目标：
1. 保留原始问题作为兜底查询，避免改写失真导致漏召回。
2. 在低成本规则下补充 0~1 条改写查询，提升召回覆盖率。
3. 收紧泛化改写触发条件，降低小语料场景噪音。
"""

from __future__ import annotations

import re
import unicodedata

# 常见停用词：用于降低无信息量词语对改写结果的干扰。
STOP_WORDS = {
    "怎么",
    "如何",
    "请问",
    "是否",
    "这个",
    "那个",
    "以及",
    "或者",
    "我们",
    "你们",
    "他们",
    "问题",
    "一个",
    "相关",
    "进行",
    "关于",
    "the",
    "and",
    "with",
    "for",
    "from",
    "that",
    "this",
}

# 仅当问题具备“规则/条件”意图时，才生成泛化改写，避免小语料噪音。
GENERALIZE_INTENT_WORDS = {"规则", "条件", "异常", "流程", "字段"}


def _normalize_text(text: str) -> str:
    """统一空白字符，减少同义 query 的文本差异。"""
    return re.sub(r"\s+", " ", (text or "").strip())


_CJK_RANGE = r"\u3400-\u9fff"
_WORD = re.compile(fr"([{_CJK_RANGE}]+)|([^\W{_CJK_RANGE}]+)")


def lexical_terms(text: str) -> list[str]:
    """连续汉字按相邻双字匹配，其他文字保留整词，统一处理查询和原文。"""
    terms = {}
    for chinese, word in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        if chinese:
            for start in range(max(1, len(chinese) - 1)):
                terms[chinese[start:start + 2]] = None
        else:
            terms[word] = None
    return list(terms)


def matched_phrases(question: str, passage: str, hits: set[str]) -> list[str]:
    """把重叠双字拼成查询和胜出原文中都连续出现的短语，展示时保留实际词序。"""
    body = unicodedata.normalize("NFKC", passage).casefold()
    phrases = {}
    for chinese, word in _WORD.findall(unicodedata.normalize("NFKC", question).casefold()):
        if not chinese:
            if word in hits:
                phrases[word] = None
            continue
        start = 0
        while start < len(chinese):
            end = min(start + 2, len(chinese))
            if chinese[start:end] not in hits:
                start += 1
                continue
            while end < len(chinese) and chinese[start:end + 1] in body:
                end += 1
            phrases[chinese[start:end]] = None
            start = max(start + 1, end - 1)
    return list(phrases)


def _extract_keywords(text: str) -> list[str]:
    return list(dict.fromkeys(match[0] for match in _WORD.finditer(text)
                              if match[0].casefold() not in STOP_WORDS))


def _should_generate_generalized_rewrite(question: str) -> bool:
    """仅在问题包含规则类意图词时开启泛化改写。"""
    text = question or ""
    return any(word in text for word in GENERALIZE_INTENT_WORDS)


def rewrite_query(question: str, max_queries: int = 2) -> list[str]:
    """
    生成用于扩展召回范围的查询列表。

    返回约定：
    1. 第一项始终是原始 query（兜底）。
    2. 默认最多返回 2 条（原始 + 1 条改写），减少小语料噪音。

    当前检索策略始终保留原始 query，并按 max_queries 截断改写候选。
    """
    normalized = _normalize_text(question)
    if not normalized:
        return []

    keywords = _extract_keywords(normalized)
    candidates: list[str] = [normalized]

    # 改写1：关键词短语，适合提升实体召回。
    if keywords:
        candidates.append(_normalize_text(" ".join(keywords)))

    # 改写2（收紧触发）：仅规则类问题才补充泛化尾巴。
    if len(keywords) >= 2 and _should_generate_generalized_rewrite(normalized):
        candidates.append(
            _normalize_text(f"{keywords[0]} {keywords[1]} 业务规则 字段约束 边界条件 异常处理")
        )

    deduped: list[str] = []
    seen_norm: set[str] = set()
    for q in candidates:
        nq = _normalize_text(q)
        if not nq or nq in seen_norm:
            continue
        seen_norm.add(nq)
        deduped.append(nq)

    limit = max(1, int(max_queries or 1))
    return deduped[:limit]
