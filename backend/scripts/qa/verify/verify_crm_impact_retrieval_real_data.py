"""用 CRM 已归档的工具回执及真实项目文档验证业务依赖检索，只读数据库。"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sqlalchemy import select, text

from core.db.database import SessionLocal
from core.db.model_defs import AgentNodeRun, AgentRun, AgentRunEvent, KnowledgeDocument
from modules.agent_platform.action_log import _recorded_object
from modules.agent_platform.checkpoint_storage import compact_checkpoint, receipt_records, store_for_node, unpack_record
from modules.knowledge_base_components.context.context_provider import build_context_provider
from modules.knowledge_base_components.ports.context_memory_port import ContextBudget, ContextQuery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True, help="保存有原始混合检索的运行主键")
    parser.add_argument("--event-sequence", type=int, required=True, help="对应检索完成事件的序号")
    args = parser.parse_args()
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        run = db.get(AgentRun, args.run_id)
        event = db.execute(select(AgentRunEvent).where(
            AgentRunEvent.run_id == args.run_id, AgentRunEvent.sequence == args.event_sequence,
            AgentRunEvent.event_type == "agent_action_completed",
        )).scalar_one()
        if event.payload.get("tool_key") != "retrieve_context":
            raise ValueError("指定事件不是已完成的上下文检索")
        node = db.get(AgentNodeRun, event.node_run_id)
        call = event.payload["tool_call_id"]
        record = receipt_records(db, node, compact_checkpoint(node), tool_call_id=call)[call]
        saved = unpack_record(store_for_node(db, node), record, ("arguments", "result"))
        original = _recorded_object(saved["arguments"]["arguments_json"])
        history = _recorded_object(saved["result"]["output"])["manifest"]["selected"]
        print("归档检索", [item["evidence"]["filename"] for item in history])

        docs = db.execute(select(KnowledgeDocument.id, KnowledgeDocument.filename,
                                 KnowledgeDocument.content_hash, KnowledgeDocument.parsed_at)
                          .where(KnowledgeDocument.project_id == run.project_id)).all()
        versions = {doc.id: doc.content_hash for doc in docs}
        changed = [doc.filename for doc in docs if doc.parsed_at and doc.parsed_at > run.started_at]
        print("当前项目文档数", len(docs), "运行开始后解析的文档", changed)
        for hit in history:
            source = hit["source"]
            if versions.get(hit["evidence"]["document_id"]) != source["revision"]:
                raise ValueError(f"归档命中文档的当前版本发生变化：{hit['evidence']['filename']}")
        sales = "销售季度补提成.md"
        ticket = "转盘抽奖"
        queries = [
            ("归档普通查询", "", original["query"], {}, "混合"),
            ("字段同步的下游", "修改分销机构的渠道和类型", "哪些下游业务会使用销售签约和绩效数据？",
             {sales: ("渠道销售额", "提成业绩"), "4.3 绩效.pdf": ("机构首签渠道提成业绩",)}, "销售"),
            ("月度结算", "销售渠道变更", "本月结单提交前个人的总业绩、销售提成如何核算，已提交后原月度数据是否保留？",
             {sales: ("渠道调整后的提成业绩", "原月份已核算数据保留")}, "销售"),
            ("季度核算", "季度核算月渠道变更", "未提交的销售季度提成采用哪个渠道比例，之前已结算的来源月原始绩效是否变动？",
             {sales: ("渠道调整后的提成业绩", "补发作为季度末独立明细记录")}, "销售"),
            ("票务邀请", "购票活动邀请新机构", "如何计算抽奖奖励次数？", {ticket: ("奖励次数", "抽奖次数")}, "票务"),
            ("门店低消", "门店半年最低消费未达标", "如何计算扣减差额并预警？",
             {"门店自动扣减最低消费": ("扣减", "差额", "预警")}, "低消"),
        ]
        provider = build_context_provider(db)
        budget = ContextBudget(max_candidates=original["max_candidates"], max_chars=original["max_chars"])
        failures = []
        for label, upstream, downstream, expected, domain in queries:
            question = f"{upstream} {downstream}" if upstream else downstream
            bundle = provider.retrieve(
                query=ContextQuery(question, user_id=run.user_id, project_id=run.project_id,
                                   source_kinds=tuple(original["source_kinds"]), max_candidates=budget.max_candidates,
                                   upstream_change=upstream, downstream_question=downstream if upstream else ""),
                budget=budget,
            )
            hits = bundle.manifest.selected
            evidence_ranks = [rank for rank, hit in enumerate(hits, 1) if any(
                name in hit.evidence["filename"] and any(term in hit.text for term in phrases)
                for name, phrases in expected.items()
            )]
            ticket_ranks = [rank for rank, hit in enumerate(hits, 1) if ticket in hit.evidence["filename"]]
            sales_ranks = [rank for rank, hit in enumerate(hits, 1) if sales == hit.evidence["filename"]]
            positive_control = domain in {"票务", "低消"}
            rank_limit = 2 if positive_control else budget.max_candidates
            if not hits or (expected and not any(rank <= rank_limit for rank in evidence_ranks)) or (domain != "票务" and ticket_ranks):
                failures.append(label)
            print(json.dumps({"场景": label, "检索词": question, "对应业务证据名次": evidence_ranks,
                              "证据名次上限": rank_limit if expected else None,
                              "非销售场景中的补提成噪声名次": sales_ranks if positive_control else [],
                              "补提成文档名次": sales_ranks, "抽奖文档名次": ticket_ranks, "返回": [
                                  {"文档": hit.evidence["filename"],
                                   "锚点": {k: v for k, v in hit.evidence["anchor"].items()
                                          if k in {"page_number", "line_from", "line_to"}},
                                   "得分": round(hit.score, 4)} for hit in hits
                              ]}, ensure_ascii=False))
        print("未通过的场景", failures)
        return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
