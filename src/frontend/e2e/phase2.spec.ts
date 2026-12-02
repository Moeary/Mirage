import { expect, test } from '@playwright/test';

test('adaptive optimizer, split tunnel, IPv6 leakage and unknown VP controls use real local APIs', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto('/');
  await expect(page.locator('.result-bar')).toContainText('已生成候选范围');
  await page.getByLabel('延迟策略').selectOption('adaptive');
  await page.getByLabel('参数变化后自动计算').check();
  await page.getByLabel('最大附加延迟 / ms', { exact: true }).fill('20');
  await page.getByLabel('平均附加延迟预算 / ms').fill('10');
  await expect(page.getByText('Adaptive 优化报告', { exact: true })).toBeVisible();
  const optimized = page.waitForResponse(r => r.url().endsWith('/api/simulate') && r.request().postDataJSON()?.strategy?.average_budget_ms === 7 && r.status() === 200);
  await page.getByLabel('平均附加延迟预算 / ms').fill('7');
  const result = await (await optimized).json();
  expect(result.metrics.mean_added_latency_ms).toBeLessThanOrEqual(7.000001);
  expect(result.optimization.truth_used_by_optimizer).toBe(false);
  await page.locator('.routing-panel > summary').click();
  await page.getByLabel('VPN 网络模式').selectOption('split_tunnel');
  await expect(page.getByLabel('端点分组')).toContainText('direct:ipv4:icmp');
  await expect(page.getByLabel('端点分组')).toContainText('vpn:ipv4:icmp');
  await page.getByRole('button', { name: '生成交替双栈 VP 标签' }).click();
  await page.getByLabel('VPN 网络模式').selectOption('ipv6_leakage');
  await expect(page.getByLabel('端点分组')).toContainText('direct:ipv6:icmp');
  await expect(page.getByLabel('端点分组')).toContainText('vpn:ipv4:icmp');
  await page.locator('.nav-more > summary').click();
  await page.getByRole('button', { name: '路由与协议', exact: true }).click();
  await page.getByRole('button', { name: '对比协议' }).click();
  await expect(page.locator('.phase2-page')).toContainText('TCP');
  await expect(page.locator('.phase2-page')).toContainText('synthetic / evaluated');
  await page.getByLabel('VPN 网络模式').selectOption('custom');
  await page.getByLabel('自定义路由规则').fill('[{"name":"TCP direct","protocol":"tcp","action":"direct"}]');
  await page.getByRole('button', { name: '应用路由规则', exact: true }).click();
  await page.getByRole('button', { name: '对比协议' }).click();
  await expect(page.locator('.phase2-page tbody tr').filter({ hasText: 'TCP' })).toContainText('direct:');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(395);
  expect(errors).toEqual([]);
});

test('catalog import/query UI and experiment dashboard do not initiate probes', async ({ page }) => {
  const record = { id: 'fixture_cidr', name: 'Manual fixture', cidr: '2001:db8::/32', lat: 1, lon: 103, country: 'SG', city: 'Singapore', asn: 64512, source: 'manual', verified: false, verification_note: null, data_version: 'fixture-v1', probe_type: 'simulation' };
  let imported = false;
  await page.route('**/api/phase2/catalog**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/import')) { expect(route.request().postDataJSON().format).toBe('json'); imported = true; return route.fulfill({ json: { version: 'fixture-v1', records: [record] } }); }
    if (url.pathname.endsWith('/lookup')) return route.fulfill({ json: { records: [{ ...record, status: 'found', provider: 'custom CIDR catalog' }] } });
    return route.fulfill({ json: { version: 'fixture-v1', records: imported ? [record] : [] } });
  });
  const probes: string[] = []; page.on('request', r => { if (r.url().endsWith('/api/lab/probe')) probes.push(r.url()); });
  await page.goto('/');
  await page.locator('.nav-more > summary').click();
  await page.getByRole('button', { name: /VP 数据库/ }).click();
  await page.locator('input[type=file]').first().setInputFiles({ name: 'vp.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({ version: 'fixture-v1', records: [record] })) });
  await expect(page.locator('.phase2-page')).toContainText('Manual fixture');
  await page.getByLabel('CIDR IP 查询').fill('2001:db8::5');
  await page.getByRole('button', { name: '查询 GeoIP', exact: true }).click();
  await expect(page.locator('.json-preview')).toContainText('custom CIDR catalog');
  await page.getByRole('button', { name: '加入合成场景', exact: true }).click();
  await page.getByRole('button', { name: /RTT 实验室/ }).click();
  await expect(page.locator('.vp-card tbody tr')).toHaveCount(8);
  await page.getByRole('button', { name: '运行模拟' }).click();
  await expect(page.locator('.result-bar')).toContainText('已生成候选范围');
  await page.locator('.nav-more > summary').click();
  await page.getByRole('button', { name: /批量实验/ }).click();
  await expect(page.getByRole('heading', { name: '批量实验' })).toBeVisible();
  await expect(page.getByRole('button', { name: '运行多 Seed 实验', exact: true })).toBeEnabled();
  expect(probes).toEqual([]);
});
