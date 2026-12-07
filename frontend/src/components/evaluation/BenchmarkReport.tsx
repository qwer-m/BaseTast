import { label, percentage, score, type Benchmark } from './state/benchmark';
import type { EvaluationRound } from './state/types';

const diagnosticLabels: Record<string, string> = {
  judged_validity_rate: '已判定有效率', invalid_rate: '无效率', undetermined_rate: '无法判定率',
  unique_validity_rate: '非冗余有效率', human_adoption_rate: '人工采纳率', atomic_redundancy_rate: '原子目标冗余率',
  p0_precision: 'P0 精确率', p0_recall: 'P0 召回率', severe_priority_underestimation_rate: '严重优先级降级率',
  priority_undetermined_rate: '优先级无法判定率', priority_missing_rate: '优先级缺失率',
  expression_completion_rate: '表达评测完成率', priority_completion_rate: '优先级评测完成率',
  priority_accuracy: '优先级匹配率',
};
const deliveryMetrics = [
  ['expression_quality_score', '表达质量', '全部已评表达的有效用例'],
  ['priority_quality_score', '优先级合理性', '保留的有效用例，按独立风险判断计分'],
] as const;
function fraction(n: number, d: number) { return n + ' / ' + d; }

function goldCoverageStatus(gold: Benchmark['gold']) {
  if (gold.status === 'unavailable') return '未绑定独立人工基准';
  if (gold.status === 'incomplete') return '基准覆盖评测未完成';
  return gold.scenarios.some(scene => scene.applicable) ? '基准覆盖评测完成' : '无适用基准场景';
}

function goldCoverageScope(gold: Benchmark['gold']) {
  const read = gold.scenarios.length;
  const applicable = gold.scenarios.filter(scene => scene.applicable).length;
  const version = gold.version ? '基准版本 ' + gold.version + ' · ' : '';
  return version + '已读取 ' + read + ' 个场景 · 适用 ' + applicable + ' 个';
}

function DiagnosticCounts({ values }: { values?: Record<string, unknown> }) {
  if (!values) return null;
  const groups = [
    ['priority_distribution', '有效用例的生成优先级'], ['priority_status_counts', '有效用例的风险判定'],
    ['revision_types', '人工修订类型'], ['expression_score_distribution', '表达分数分布'],
    ['expression_defects', '表达缺陷标签'],
  ];
  return <dl className="benchmark-diagnostic-values">{groups.map(([key,title]) => {
    const value = values[key];
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const entries = Object.entries(value).filter(([,n]) => typeof n === 'number');
    return <div key={key}><dt>{title}</dt><dd className="small">{entries.length ? entries.map(([code,n]) =>
      (key === 'expression_score_distribution' ? code + ' 分' : describe(label(code))) + ' × ' + n).join('，') : '0 项'}</dd></div>;
  })}</dl>;
}

export function BenchmarkOverview({ data, rounds }: { data: Benchmark; rounds: EvaluationRound[] }) {
  const gold = data.gold;
  const g = gold.metrics.scenario_coverage;
  const v = data.metrics.validity_rate;
  const r = data.metrics.case_redundancy_rate;
  const cards = [
    { key: 'validity', name: '有效率', value: v?.value, n: v?.numerator, d: v?.denominator,
      unit: '条原始用例' },
    { key: 'coverage', name: '基准场景覆盖率', value: g?.rate, n: g?.numerator, d: g?.denominator,
      unit: '个适用场景', status: goldCoverageStatus(gold) },
    { key: 'redundancy', name: '整条用例冗余率', value: r?.value, n: r?.numerator, d: r?.denominator,
      unit: '条有效用例' },
  ];
  const groups = data.requirement_groups;
  const finished = rounds.filter(row => row.status === 'success' || row.status === 'failed');
  const failures = finished.filter(row => row.status === 'failed').length;
  return <section className="benchmark-overview-v2" aria-label="基准评测指标">
    <div className="benchmark-metrics">
      <dl className="benchmark-core-metrics" aria-label="质量比率">
        {cards.map(card => <div className="benchmark-metric-card" key={card.key}>
          <dt>{card.name}</dt>
          <dd><strong>{percentage(card.value)}</strong>
            <small>{card.status && card.value == null ? card.status :
              card.n !== undefined && card.d !== undefined ? fraction(card.n, card.d) + ' ' + card.unit : '暂无评测结果'}</small>
          </dd>
        </div>)}
      </dl>
      <dl className="benchmark-delivery" aria-label="交付质量">
        {deliveryMetrics.map(([key, title, basis]) => (
          <div className="benchmark-metric-card" key={key}>
            <dt>{title}</dt>
            <dd><strong>{score(data.metrics[key]?.value)}</strong><small>{basis}</small></dd>
          </div>
        ))}
      </dl>
    </div>
    <details className="benchmark-diagnostics"><summary>辅助诊断与计数</summary>
      <dl className="benchmark-diagnostic-values">
        {Object.entries(diagnosticLabels).map(([key,title]) => {
          const metric = data.metrics[key];
          return metric && <div key={key}><dt>{title}</dt><dd>{percentage(metric.value)} <small>{fraction(metric.numerator, metric.denominator)}</small></dd></div>;
        })}
        {[['point_hit','基准测试点命中率'],['full_point_coverage','完整测试点覆盖率'],['partial_scenario_coverage','部分基准场景覆盖率']].map(([key,title]) => {
          const metric = gold.metrics[key];
          return metric && <div key={key}><dt>{title}</dt><dd>{percentage(metric.rate)} <small>{metric.denominator
            ? fraction(metric.numerator,metric.denominator) : goldCoverageStatus(gold)}</small></dd></div>;
        })}
        {([['完整需求组覆盖率', groups.full], ['部分需求组覆盖率', groups.partial]] as const).map(([title,n]) =>
          <div key={title}><dt>{title}</dt><dd>{percentage(groups.total ? n / groups.total : null)} <small>{fraction(n,groups.total)}</small></dd></div>)}
        <div><dt>本稿技术评测失败率</dt><dd>{percentage(finished.length ? failures / finished.length : null)} <small>{fraction(failures,finished.length)}</small></dd>
          <small>已载入的成功及失败轮次</small></div>
      </dl>
      <DiagnosticCounts values={data.diagnostics} />
    </details>
  </section>;
}

export function GoldEvidence({ data }: { data: Benchmark }) {
  const { gold } = data;
  return <section aria-label="独立基准场景覆盖" className="benchmark-gold-evidence">
    <h4>独立基准场景</h4>
    <p>{goldCoverageStatus(gold)} · {goldCoverageScope(gold)}</p>
    {gold.scenarios.map(s => <details key={s.id}><summary>{s.point_id} · {s.title}　{s.applicable ? label(s.status) : '范围外'}</summary>
        <p>{s.context}</p><p>必要验证项　{s.objectives.join('、')}</p>
        {s.applicable ? <><p>{s.reason}</p>{s.gaps.length > 0 && <p>缺口　{s.gaps.join('、')}</p>}
          <ul>{s.evidence.map((e,i) => <li key={i}>{e.case_id} · 步骤 {e.step} · {s.objectives[e.objective - 1]}<br/>{e.source_excerpt}</li>)}</ul></> : <p>{s.exclusion_reason}</p>}
      </details>)}
  </section>;
}

const descriptions: Record<string,string> = {
  VERBOSE_EXPRESSION: '表达冗长', EMPTY_MODIFIER: '空泛修饰', TEMPLATE_LANGUAGE: '机械模板表达',
  REPETITIVE_DESCRIPTION: '内部重复表述', ABSTRACT_EXPRESSION: '缺少具体业务对象', EXPLANATORY_NOISE: '解释性赘述',
  TERMINOLOGY_INCONSISTENCY: '术语不一致', TITLE_OVERPACKAGING: '标题修饰过多', STEP_OVER_FRAGMENTATION: '步骤过细',
  UNNECESSARY_STEP: '多余操作', VAGUE_EXPECTATION: '预期模糊', UNNATURAL_PROFESSIONAL_LANGUAGE: '表达不符合测试习惯',
  MISSING: '缺失', MERGED: '合并', CONTENT_MODIFIED: '用例内容修改', PRIORITY_CHANGED: '优先级修正', ABSENT_FROM_REVISION: '修订稿未匹配',
  SPLIT_OR_MULTIPLE_ROWS: '拆分或对应多行', UNCHANGED: '内容一致', ADDED: '人工新增', UNLINKED: '待匹配',
};
const describe = (code: string) => descriptions[code] ?? code;
