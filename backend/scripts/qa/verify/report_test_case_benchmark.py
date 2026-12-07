"""从已归档的真实评测报告重建 Benchmark 对比，输出包含原始引文的中文 Markdown。"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys

from sqlalchemy import select, text

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "backend"))

from core.db.database import SessionLocal
from core.db.model_defs import AgentEvaluationRound, AgentGenerationNumber, AgentNodeRun, AgentRun, AgentRunEvent
from modules.agent_platform.test_case_evaluation_feedback import evaluation_source_inputs


METRICS = {
    "validity_rate": ("有效率", "人工跳过的原始用例参与独立判定"),
    "judged_validity_rate": ("已判定有效率", "分母为有效与无效数之和"),
    "undetermined_rate": ("无法判定率", "需求证据存在真实歧义时单列"),
    "benchmark_scenario_coverage_rate": ("基准场景覆盖率", "分母来自带版本的独立人工基准"),
    "requirement_group_full_coverage_rate": ("完整需求组覆盖率", "分母采用冻结需求组，逐组核对有效用例的触发、操作与断言"),
    "case_redundancy_rate": ("整条用例冗余率", "分母含所有确认有效的原始用例，按留存集合核对每个可删除目标"),
    "atomic_redundancy_rate": ("原子目标冗余率", "重复目标实例数除以有效用例的目标实例数"),
    "unique_validity_rate": ("非冗余有效率", "保留的有效用例数除以原始生成用例数"),
    "expression_quality_score": ("表达质量", "五维离散等级加权，对全部有效用例取平均"),
    "priority_quality_score": ("优先级合理性", "按保留且可定性的有效用例及风险惩罚计算百分制评分"),
}
VALIDITY = {"VALID": "有效", "INVALID": "无效", "UNDETERMINED": "无法判定"}
REDUNDANCY = {"REDUNDANT": "整条冗余", "PARTIALLY_REDUNDANT": "部分冗余", "UNIQUE": "独立",
              "UNDETERMINED": "无法判定", "NOT_APPLICABLE": "不适用"}


def _cell(value):
    return str(value).replace("|", "&#124;").replace("\r", "").replace("\n", " ")


def _table(out, columns, rows):
    out += ["", "| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    out += ["| " + " | ".join(_cell(item) for item in row) + " |" for row in rows]
    out.append("")


def _format_metric(n, d, *, score=False, value=None):
    if not d:
        return f"N/A（{n} / {d}）"
    value = n / d if value is None else value
    number = f"{value:.1f} 分" if score else f"{100 * value:.1f}%"
    return f"{number}（{n:g} / {d:g}）"


def _metrics(report):
    baseline = report["requirement_baseline"]
    count, total = baseline["generated_coverage_count"], len(baseline["requirement_points"])
    result = {"requirement_group_full_coverage_rate": _format_metric(count, total)}
    if "benchmark" not in report:
        q = report["quality"]
        result["validity_rate"] = _format_metric(q["generated"]["valid"], q["generated"]["total"])
        if q.get("comparison"):
            result["case_redundancy_rate"] = _format_metric(len(q["comparison"]["redundant"]), q["generated"]["valid"])
        return result
    benchmark = report["benchmark"]
    for key, metric in benchmark["metrics"].items():
        if key in METRICS:
            result[key] = _format_metric(metric["numerator"], metric["denominator"], score=key.endswith("_score"),
                                         value=metric["value"])
    gold = benchmark["gold"]["metrics"]["scenario_coverage"]
    result["benchmark_scenario_coverage_rate"] = _format_metric(gold["numerator"], gold["denominator"]) if gold["rate"] is not None else "N/A（未取得完整独立基准覆盖证据）"
    return result


def _evaluation(db, source_id, number):
    run_id = db.scalars(select(AgentEvaluationRound.run_id).where(
        AgentEvaluationRound.source_run_id == source_id, AgentEvaluationRound.round == number,
    )).one()
    run = db.get(AgentRun, run_id)
    if run.status != "success":
        raise ValueError(f"第 {number} 轮为 {run.status}，尚无完整评测")
    artifact = run.run_context["artifacts"]["test_evaluation"]
    if artifact["source_run_id"] != source_id or artifact["evaluation_run_id"] != run.id:
        raise ValueError(f"第 {number} 轮报告身份不一致")
    return run, artifact["evaluation"]


def _costs(db, run):
    nodes = db.scalars(select(AgentNodeRun).where(AgentNodeRun.run_id == run.id)).all()
    models = sorted({n.sdk_state["model"]["name"] for n in nodes if (n.sdk_state or {}).get("model")})
    events = Counter(db.scalars(select(AgentRunEvent.event_type).where(AgentRunEvent.run_id == run.id)))
    usage = run.run_context.get("usage", {})
    return [run.evaluation_round, "、".join(models) or "未记录", usage.get("attempted_requests", "未记录"),
            usage.get("requests", "未记录"), usage.get("input_tokens", "未记录"), usage.get("output_tokens", "未记录"),
            usage.get("total_tokens", "未记录"), round((run.finished_at - run.started_at).total_seconds(), 1),
            events["node_cache_hit"], events["map_item_retry_scheduled"] + events["node_retry_scheduled"],
            events["map_item_failed"] + events["node_failed"]]


def _stability(out, first, second):
    if second is None:
        out.append("新版只取得一份完整记录。逐条一致性和指标波动尚未测量。")
        return
    if (first["inputs"]["hashes"] != second["inputs"]["hashes"] or first["config"] != second["config"]
            or first["version"] != second["version"]):
        out.append("两次的冻结输入或评分配置不同，无法作为同一条件下的稳定性复测。")
        return
    rows = {row["case_id"]: row for row in second["cases"]}
    selectors = {
        "有效性结论": lambda r: r["validity_status"], "原因分类": lambda r: r["reason_code"],
        "整条冗余结论": lambda r: r["redundancy_status"], "保留见证": lambda r: sorted(r["retained_by"]),
        "表达分数": lambda r: r["expression"]["score"],
        "风险基准集合": lambda r: sorted(r["priority"]["acceptable"]),
        "分级高低估分类": lambda r: r["priority"]["status"],
        "等价目标涉及的其他用例": lambda r: sorted({other for t in r["targets"] for other in t["related_case_ids"]}),
        "原子目标数": lambda r: len(r["targets"]), "原子目标逐字及步骤一致": lambda r: [(t["step"], t["goal"]) for t in r["targets"]],
    }
    if set(rows) != {row["case_id"] for row in first["cases"]}:
        raise ValueError("复测用例编号不一致")
    comparisons = []
    for label, project in selectors.items():
        different = [row["case_id"] for row in first["cases"] if project(row) != project(rows[row["case_id"]])]
        valid = [r["case_id"] for r in first["cases"] if r["validity_status"] == rows[r["case_id"]]["validity_status"] == "VALID"]
        comparisons.append([label, _format_metric(len(rows) - len(different), len(rows)),
                            _format_metric(len(set(valid) - set(different)), len(valid)), "、".join(different) or "无"])
    _table(out, ["逐条判定项", "全部原稿一致", "两轮均有效的原稿一致", "差异用例"], comparisons)
    out.append("原子目标逐字比较采用目标文本和步骤序号。措辞变化也会产生差异，此项应结合数量和业务判据复核。")
    delta = []
    for key, (name, _) in METRICS.items():
        if key in first["metrics"]:
            a, b = first["metrics"][key]["value"], second["metrics"][key]["value"]
        elif key == "benchmark_scenario_coverage_rate":
            a, b = (r["gold"]["metrics"]["scenario_coverage"]["rate"] for r in (first, second))
        else:
            a, b = (r["requirement_groups"]["full"] / r["requirement_groups"]["total"]
                    if r["requirement_groups"]["total"] else None for r in (first, second))
        if a is None or b is None:
            delta.append([name, "N/A", "N/A", "N/A"])
        else:
            absolute = [f"{v:.2f} 分" if key.endswith("_score") else f"{100*v:.2f}%" for v in (a, b)]
            delta.append([name, *absolute, f"{b - a:+.2f} 分" if key.endswith("_score") else f"{100*(b-a):+.2f} 个百分点"])
    _table(out, ["指标", "新版首次", "新版复测", "复测减去首次的差值"], delta)


def write_report(db, generation, old_round, new_round, repeat_round, test_results, extra_files, limitations):
    source = db.get(AgentGenerationNumber, generation)
    if source is None:
        raise ValueError("生成编号不存在")
    old, previous = _evaluation(db, source.run_id, old_round)
    new, current = _evaluation(db, source.run_id, new_round)
    repeat, repeated = _evaluation(db, source.run_id, repeat_round) if repeat_round else (None, None)
    for key in ("generated_cases", "requirement", "baseline_groups", "reference_content"):
        if old.input_payload[key] != new.input_payload[key]:
            raise ValueError(f"旧轮次与新轮次的 {key} 不同，不能作为同一冻结来源进行对照")
    requirement, original_cases, snapshot = evaluation_source_inputs(db.get(AgentRun, source.run_id))
    if requirement != new.input_payload["requirement"] or original_cases != new.input_payload["generated_cases"]:
        raise ValueError("本轮输入与已交付生成稿不同")
    old_metrics, new_metrics = _metrics(previous), _metrics(current)
    b = current["benchmark"]
    old_skip = set(previous["requirement_baseline"]["invalid_cases"]["generated_case_ids"])
    original = {case["case_id"]: case for case in new.input_payload["generated_cases"]}
    reviewed = {row["case_id"]: row for row in b["cases"]}
    if not old_skip <= reviewed.keys():
        raise ValueError("原 SKIP 用例缺少新判定")
    out = [f"# 生成 Run #{generation} 的 Benchmark 重评报告", "",
           f"原口径采用第 {old_round} 轮，新口径采用第 {new_round} 轮。原稿共 {len(original)} 条。"
           f"评测指标版本为 `{b['version']}`，交付质量计分版本为 `{b['config']['version']}`。", "",
           f"已逐字段核对两轮需求、原稿、人工稿和冻结需求组，以及原始交付的需求与用例。需求来源为文档 #{snapshot.document_id}。"
           f"旧版人工修订稿有效数为 {previous['quality']['manual']['valid']} / {previous['quality']['manual']['total']}。", "",
           "## 原有评测及失真来源", "",
           f"旧工作流先解析人工修订表的执行状态，再从评审输入中去掉 SKIP 人工行，以及核心业务字段相同的生成行。"
           f"本样本有 {len(old_skip)} 条原始生成用例在此步被排除。旧有效率将这些条目计作无效，旧冗余率仅对剩余有效生成用例与有效人工行的匹配求可删减数量。"
           "修订稿来自原稿，保留的相同行可直接匹配。这两项规则共同改变了被评审的候选集。旧数据只记录跳过状态，无法据此恢复逐条人工跳过的业务意图。",
           "", "## 判定与数据变更", "",
           "评测冻结需求、原稿、人工修订稿、独立基准和需求组。逐条评审接收完整原稿，隐藏人工状态与原分级；风险分级由 Judge 独立推导。"
           "跨用例归并评审所有有效原子目标。代码按语义等价簇逐条试删，每个目标保留至少一个见证。"
           "表达分使用五项离散等级。优先级使用带权惩罚矩阵，人工未确认的风险等级标明 Judge 代理基准。"
           "人工行留有编号、内容或标题的映射方法，SKIP 单独记录，已执行行作为采用证据。",
           "", "评测继续使用既有 AgentRun、节点回执和报告 JSON。新版结果写入新增评测轮次，旧报告保留原始输入、公式和结果。"
           "评测接口接收独立基准并返回版本化明细，界面可按结论、人工处理状态、表达及分级问题筛选。",
           "", "### 本次涉及的评测文件", ""]
    files = ["backend/modules/agent_platform/test_case_evaluation_workflow.py", "backend/modules/agent_platform/evaluation_quality.py",
             "backend/modules/agent_platform/evaluation_quality_revisions.py", "backend/modules/agent_platform/evaluation_gold.py",
             "backend/tests/agent_platform/test_evaluation_quality.py", "backend/tests/agent_platform/fixtures/run9_round8_quality_inputs_real.json.gz",
             "backend/scripts/qa/verify/report_test_case_benchmark.py", *extra_files]
    out.extend(f"- `{file}`" for file in dict.fromkeys(files) if (ROOT / file).is_file())
    out += ["", "## 指标与分母", "", "新旧口径的差异用于核对评分器。各轮使用同一份生成稿，分数变化不能作为生成质量提升幅度。"]
    _table(out, ["指标", f"第 {old_round} 轮", f"第 {new_round} 轮", "计分依据"], [
        [name, old_metrics.get(key, "未评测"), new_metrics.get(key, "未评测"), note] for key, (name, note) in METRICS.items()
    ])
    if not b["gold"]["version"]:
        out.append("本轮未收到独立人工基准。需求组覆盖率可单独计算，人工修订稿不能补作基准场景。")
    out += ["", "### 辅助诊断", ""]
    labels = {"invalid_rate": "已确认无效率", "human_adoption_rate": "人工采纳率（有处理证据的生成用例）",
              "p0_precision": "P0 精确率", "p0_recall": "P0 召回率", "severe_priority_underestimation_rate": "严重风险低估率",
              "priority_undetermined_rate": "优先级无法判定率", "priority_missing_rate": "缺失优先级比例"}
    _table(out, ["指标", "结果及计数"], [
        [label, _format_metric(m["numerator"], m["denominator"])]
        for key, label in labels.items() for m in [b["metrics"][key]]
    ])
    out.append(f"需求组完整覆盖 {b['requirement_groups']['full']} 组、部分覆盖 {b['requirement_groups']['partial']} 组、"
               f"缺少覆盖 {b['requirement_groups']['missing']} 组。"
               f"尚有 {b['diagnostics']['unresolved_target_count']} 个原子目标的等价关系待判。")
    shared = {}
    for row in b["cases"]:
        for target in row["targets"]:
            if target["related_case_ids"]:
                shared.setdefault(target["cluster"], []).append((target["id"], target["goal"], target["reason"]))
    if shared:
        out += ["", "### 已确认的原子目标重叠", ""]
        _table(out, ["等价目标", "原始用例中的验证目标", "归并理由"], [
            ["、".join(item[0] for item in matches), " / ".join(item[1] for item in matches), matches[0][2]]
            for matches in shared.values()
        ])
    valid_rows = [r for r in b["cases"] if r["validity_status"] == "VALID"]
    perfect = sum(r["expression"]["score"] == 100 for r in valid_rows)
    out.append(f"表达评分中 {perfect} / {len(valid_rows)} 条有效用例取得满分。满分集中的分布可能压缩同一版本内的差异，"
               "需要在带人工表达偏好标注的盲评样本上核对扣分锚点和量表区分度。")
    out += ["", "## 原人工 SKIP 的重新判定", ""]
    categories = Counter((reviewed[ref]["validity_status"], reviewed[ref]["redundancy_status"]) for ref in old_skip)
    categories_text = [(VALIDITY[v] if v != "VALID" else f"有效且{REDUNDANCY[r]}", n)
                       for (v, r), n in sorted(categories.items())]
    out.append("、".join(f"{label} {n} 条" for label, n in categories_text) + "。")
    details = []
    for ref in sorted(old_skip):
        r = reviewed[ref]
        atoms = [item for item in r["targets"] if item["related_case_ids"]]
        overlaps = "；".join(f"{a['goal']}（与{'、'.join(a['related_case_ids'])}对齐）" for a in atoms)
        independent = "；".join(a["goal"] for a in r["targets"] if not a["related_case_ids"] and not a["unresolved"])
        evidence = "；".join(f"{item['source_id']}「{item['source_excerpt']}」" for item in r["evidence"])
        details.append([ref + " / " + "、".join(r["manual_refs"]), original[ref]["title"],
                        VALIDITY[r["validity_status"]] + " / " + REDUNDANCY[r["redundancy_status"]],
                        r["reason"], evidence, overlaps or "无已确认重叠目标", independent or "无已确认独立目标",
                        "、".join(r["retained_by"]) or "—"])
    _table(out, ["生成 / 人工行", "原始标题", "新版判定", "有效性理由", "真实引文", "重叠目标", "独立目标", "替代用例"], details)
    out += ["## 成本与稳定性", ""]
    _table(out, ["轮次", "评测模型", "请求尝试", "有回执请求", "输入 token", "输出 token", "总 token", "耗时（秒）",
                 "节点缓存命中事件", "重试调度事件", "节点或子项失败事件"],
           [_costs(db, run) for run in (old, new, repeat) if run is not None])
    out.append("请求尝试、回执和 token 引自运行预算账本。缓存与重试列来自工作流事件；模型供应商侧缓存、费用和推理内部重试未测量。")
    attempts = db.execute(select(AgentEvaluationRound.round, AgentRun.status).join(
        AgentRun, AgentRun.id == AgentEvaluationRound.run_id).where(AgentEvaluationRound.source_run_id == source.run_id,
        AgentEvaluationRound.round > old_round, AgentEvaluationRound.round <= (repeat_round or new_round))
        .order_by(AgentEvaluationRound.round)).all()
    out.append("新评测期间的运行状态为" + "、".join(f"第 {num} 轮 {status}" for num, status in attempts) + "。")
    out.append(f"本区间技术失败轮次占比为 {_format_metric(sum(status == 'failed' for _, status in attempts), len(attempts))}。"
               "业务无法判定用例另计入无法判定率。")
    if repeat:
        contracts = [r.run_context["execution_contract"] for r in (new, repeat)]
        same_judges = contracts[0]["agents"] == contracts[1]["agents"]
        same_execution = contracts[0]["hash"] == contracts[1]["hash"]
        out.append(f"两次新版评测的 Judge 配置快照{'一致' if same_judges else '存在差异'}，"
                   f"整体运行契约散列{'一致' if same_execution else '存在差异'}。"
                   f"两次运行禁用结果缓存的配置分别为 {new.input_payload.get('disable_result_cache', False)}"
                   f"、{repeat.input_payload.get('disable_result_cache', False)}。")
        if same_judges:
            _stability(out, b, repeated["benchmark"])
        else:
            out.append("Judge 配置发生变化，逐条差异不能解释为同一评分器的波动。")
    else:
        _stability(out, b, None)
    out += ["", "## 测试与验收", ""]
    out += [f"- {item}" for item in test_results] or ["未附测试执行记录。"]
    out += ["", "## 限制及后续校准", "",
            "人工修订稿延续原稿的取样和表达倾向。没有稳定来源 ID 的合并、拆分或大幅改写需要人工核对。"
            "独立人工场景的测量范围由上传版本决定。评测结果反映 Judge 对文本的判断，实际产品故障检出能力仍需执行真实业务流程验证。",
            "", "原子目标的粒度和语义等价仍受模型影响。表达权重、风险分级和缺失优先级的惩罚已保存为版本化配置，"
            "目前尚无独立人工校准样本支持自动发布门禁。"]
    out += ["", *limitations] if limitations else []
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument("--old-round", type=int, required=True)
    parser.add_argument("--new-round", type=int, required=True)
    parser.add_argument("--repeat-round", type=int)
    parser.add_argument("--test-result", action="append", default=[])
    parser.add_argument("--changed-file", action="append", default=[])
    parser.add_argument("--limitation", action="append", default=[])
    parser.add_argument("--output", type=Path, default=ROOT / "output/qa/测试用例Benchmark重评报告.md")
    args = parser.parse_args()
    with SessionLocal(autoflush=False) as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        report = write_report(session, args.generation, args.old_round, args.new_round, args.repeat_round,
                              args.test_result, args.changed_file, args.limitation)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    print(args.output)
