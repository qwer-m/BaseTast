import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { basename } from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';

// 使用已授权账号和真实已交付运行，可分别回归历史报告与新版报告。
const require = createRequire(import.meta.url);
const params = process.env;
const enabled = Boolean(params.BENCHMARK_JWT && params.BENCHMARK_PROJECT && params.BENCHMARK_DOCUMENT && params.BENCHMARK_GENERATION);

async function checkManualRows(panel, verdict, ai, manual) {
  assert.ok(verdict.receipt_id);
  assert.deepEqual(verdict.rows.map(row => row.manual_id),manual.map(point => point.id));
  const table = panel.getByRole('table',{name:'逐条人工测试点核对结果'});
  await table.waitFor();
  assert.equal(await table.getByRole('row').count(),manual.length + 1);
  const references = new Set();
  for (const [index,row] of verdict.rows.entries()) {
    const point = manual[index];
    const header = table.getByRole('rowheader').nth(index);
    assert.ok((await header.innerText()).includes(point.title));
    assert.ok(row.assertions.length > 0);
    for (const item of row.assertions) {
      assert.ok([point.title,point.detail || ''].some(text => text.includes(item.manual_excerpt)) && item.manual_excerpt);
      if (item.outcome === 'covered') assert.ok(item.ai_evidence.length);
      for (const evidence of item.ai_evidence) {
        const source = ai.find(p => p.id === evidence.ai_id);
        assert.ok(source && evidence.excerpt && [source.title,source.detail || ''].some(text => text.includes(evidence.excerpt)));
        references.add(evidence.ai_id);
      }
    }
  }
  assert.deepEqual(verdict.unreferenced_ai_ids,ai.filter(point => !references.has(point.id)).map(point => point.id));
}

test('真实评测页面的指标展示和测试点核对', { skip: !enabled }, async () => {
  const { chromium } = require('playwright');
  const browser = await chromium.launch({ headless: true, executablePath: params.BENCHMARK_CHROME || undefined });
  try {
    const ctx = await browser.newContext();
    const query = new URLSearchParams({
      project_id: params.BENCHMARK_PROJECT, requirement_doc_id: params.BENCHMARK_DOCUMENT,
      generation_number: params.BENCHMARK_GENERATION, requirement_source_kind: 'generation_document',
    });
    const response = await ctx.request.get((params.BENCHMARK_API || 'http://127.0.0.1:8000') + '/api/evaluation/source?' + query, {
      headers: { Authorization: 'Bearer ' + params.BENCHMARK_JWT },
    });
    assert.equal(response.status(),200);
    const { source } = await response.json();
    const report = source.evaluation;
    assert.ok(report?.evaluation_round, '需要已完成的真实报告');
    await ctx.addInitScript(({ token,project }) => {
      localStorage.setItem('token',token);
      localStorage.setItem('currentProjectId',project);
      localStorage.setItem('currentActiveTab','eval-testcase');
    }, { token: params.BENCHMARK_JWT, project: params.BENCHMARK_PROJECT });
    const page = await ctx.newPage();
    const errors = [];
    const starts = [];
    page.on('pageerror',e => errors.push(e.message));
    page.on('request',req => { if (req.method() === 'POST' && req.url().endsWith('/evaluate-test-cases')) starts.push(req.url()); });
    await page.goto(params.BENCHMARK_WEB || 'http://127.0.0.1:5173/');
    const main = page.getByRole('main',{ name:'测试用例质量评估' });
    await main.getByLabel('生成需求').selectOption(params.BENCHMARK_DOCUMENT);
    await main.getByLabel('生成 Run 编号').fill(params.BENCHMARK_GENERATION);
    await main.getByRole('button',{name:'载入 Run', exact:true}).click();
    await main.getByText('生成 Run #' + source.generation_number + ' · 第 ' + report.evaluation_round + ' 轮评测',{exact:true}).waitFor();
    const reportTabs = main.getByRole('tablist', { name: '评测结果视图' });
    assert.deepEqual(await reportTabs.getByRole('tab').allTextContents(), ['评测总览', '测试点校对']);
    assert.equal(await main.getByLabel('上传需求文档', { exact: true }).count(), 0);
    await main.getByLabel('上传人工修改稿（选填）').waitFor();

    const bm = report.evaluation.benchmark;
    if (bm) {
      const overview = main.getByRole('region', { name: '基准评测指标' });
      await overview.waitFor();
      assert.deepEqual(await overview.locator('.benchmark-metric-card dt').allTextContents(),
        ['有效率', '基准场景覆盖率', '整条用例冗余率', '表达质量', '优先级合理性']);
      assert.equal(await overview.getByRole('tab').count(), 0);
      assert.equal(await overview.getByRole('heading', { name: '核心质量', exact: true }).count(), 0);
      assert.equal(await overview.getByText(/用例评测完成度|判定举例|已确认有效的生成用例 ÷ 全部原始生成用例/).count(), 0);
      if (bm.gold.status === 'unavailable') {
        const coverage = overview.locator('.benchmark-metric-card')
          .filter({ hasText: '基准场景覆盖率' });
        const text = await coverage.innerText();
        assert.match(text, /N\/A/);
        assert.match(text, /未绑定独立人工基准/);
        assert.doesNotMatch(text, /0\s*\/\s*0/);
      }
      const expression = bm.metrics.expression_quality_score;
      if (expression?.denominator) {
        const recomputed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
          .format(expression.numerator / expression.denominator);
        await overview.locator('.benchmark-delivery').getByText(recomputed + ' 分', { exact: true }).first().waitFor();
      }
      await overview.getByText('辅助诊断与计数', { exact: true }).click();
      await overview.getByText('完整需求组覆盖率', { exact: true }).waitFor();
    } else {
      await main.getByText('历史评测口径 · 按本轮归档的定义展示').waitFor();
      await main.getByRole('tab',{name:'冗余率',exact:true}).click();
      await main.getByRole('tabpanel',{name:'冗余率',exact:true}).waitFor();
    }
    assert.equal(await main.getByLabel('独立人工基准（选填，JSON）').count(),0);
    await main.getByRole('tab',{name:'测试点校对',exact:true}).click();
    const modes = main.getByRole('tablist', { name: '测试点校对方式' });
    const requirementTab = modes.getByRole('tab', { name: '显示需求覆盖' });
    const businessTab = modes.getByRole('tab', { name: '业务完整闭环' });
    assert.equal(await requirementTab.getAttribute('aria-selected'), 'true');
    await requirementTab.focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await businessTab.getAttribute('aria-selected'), 'true');
    const businessPanel = main.getByRole('tabpanel', { name: '业务完整闭环' });
    await businessPanel.getByRole('heading', { name: 'AI 测试点' }).waitFor();
    await requirementTab.click();
    const panel = main.getByRole('tabpanel', { name: '显示需求覆盖' }).getByRole('region',{name:'需求测试点核对'});
    await panel.getByRole('heading',{name:'AI 测试点',exact:true}).waitFor();
    await panel.getByRole('heading',{name:'人工测试点',exact:true}).waitFor();
    const compare = panel.getByRole('button',{name:'开始核对',exact:true});
    assert.equal(await compare.isDisabled(),true);
    const aiList = panel.getByRole('list',{name:'AI 测试点清单'});
    await panel.getByText('本次尚未生成测试点。',{exact:true}).waitFor();
    assert.equal(await aiList.count(),0);
    if (params.BENCHMARK_TEST_POINT_FILE) {
      const imported = page.waitForResponse(r => r.url().endsWith('/evaluation/test-points/import') && r.request().method() === 'POST');
      await panel.getByLabel('导入人工测试点').setInputFiles(params.BENCHMARK_TEST_POINT_FILE);
      const importResponse = await imported;
      assert.equal(importResponse.status(),200,await importResponse.text());
      const { points: manual } = await importResponse.json();
      const manualList = panel.getByRole('list',{name:'人工测试点清单'});
      await manualList.waitFor();
      assert.equal(await manualList.getByRole('listitem').count(),manual.length);
      const fileStatus = panel.getByRole('status').filter({hasText:basename(params.BENCHMARK_TEST_POINT_FILE)});
      await fileStatus.filter({hasText:'已导入 ' + manual.length + ' 个测试点'}).waitFor();
      await panel.getByRole('button',{name:'重新选择文件',exact:true}).waitFor();
      if (params.BENCHMARK_MANUAL_POINT_COUNT) assert.equal(manual.length,Number(params.BENCHMARK_MANUAL_POINT_COUNT));
      await businessTab.click();
      assert.equal(await businessPanel.getByRole('list', { name: '人工测试点清单' }).count(), 0);
      await requirementTab.click();
      assert.equal(await manualList.getByRole('listitem').count(), manual.length);

      assert.equal(await compare.isDisabled(),true);
      if (params.BENCHMARK_RUN_POINT_MODELS === '1') {
        const generated = page.waitForResponse(r => r.url().endsWith('/evaluation/test-points/generate')
          && r.request().method() === 'POST', {timeout:330000});
        await panel.getByRole('button',{name:'生成测试点',exact:true}).click();
        const generateResponse = await generated;
        assert.equal(generateResponse.status(),200,await generateResponse.text());
        const { points: ai, mode } = await generateResponse.json();
        assert.equal(mode, 'requirement_coverage');
        assert.ok(ai.length > 0);
        await aiList.waitFor();
        const items = aiList.getByRole('listitem');
        assert.equal(await items.count(),ai.length);
        for (const [index, point] of ai.entries()) {
          assert.ok(point.title.trim() && point.requirement_excerpt.trim());
          assert.equal((point.detail || '').trim(),'');
          const visible = await items.nth(index).innerText();
          assert.ok(visible.includes(point.title),'列表应直接显示完整的测试点正文');
        }
        if (params.BENCHMARK_SHOW_POINT_TEXT === '1') {
          console.info('本次需求提取的业务测试点', ai.map(point => point.id + ' ' + point.title).join('\n'));
        }
        const compared = page.waitForResponse(r => r.url().endsWith('/evaluation/test-points/compare')
          && r.request().method() === 'POST', {timeout:330000});
        await compare.click();
        const compareResponse = await compared;
        const submitted = compareResponse.request().postDataJSON();
        assert.deepEqual(submitted.ai_points,ai);
        assert.deepEqual(submitted.manual_points,manual);
        assert.equal(submitted.mode, 'requirement_coverage');
        assert.equal(compareResponse.status(),200,await compareResponse.text());
        const verdict = await compareResponse.json();
        await checkManualRows(panel, verdict, ai, manual);
        console.info('AI 测试点',ai.length,'逐条核对人工点',manual.length,'回执',verdict.receipt_id);
      }
    }
    if (params.BENCHMARK_POINT_RECEIPT_ID) {
      const id = params.BENCHMARK_POINT_RECEIPT_ID;
      await panel.getByText('按编号回查',{exact:true}).click();
      await panel.getByLabel('回执编号',{exact:true}).fill(id);
      const retrieved = page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/receipts/' + id));
      await panel.getByRole('button',{name:'查看回执',exact:true}).click();
      const saved = await retrieved;
      assert.equal(saved.status(),200,await saved.text());
      const receipt = await saved.json();
      assert.equal(receipt.receipt_id,id);
      await checkManualRows(panel, receipt, receipt.ai_points, receipt.manual_points);
      const downloading = page.waitForEvent('download');
      await panel.getByRole('button',{name:'下载原始回执',exact:true}).click();
      const file = await downloading;
      assert.deepEqual(JSON.parse(await readFile(await file.path(),'utf8')),receipt);
      console.info('成功回查',receipt.ai_points.length,'个 AI 点及',receipt.rows.length,'个人工点');
    }
    assert.deepEqual(starts,[]);
    assert.deepEqual(errors,[]);
    console.info('生成编号',source.generation_number,'评测轮次',report.evaluation_round,'口径',bm?.version || '历史');
  } finally { await browser.close(); }
});
