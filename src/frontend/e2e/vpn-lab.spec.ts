import { expect, test } from '@playwright/test';
import type { Config } from '../src/types';

test('VPN demo explicitly probes, preserves measured samples, applies budget and separates GeoIP labels', async ({ page, request }) => {
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  const c = await (await request.get('http://127.0.0.1:8000/api/default')).json() as Config;
  const geo = { ip: '8.8.8.8', status: 'found', city: 'Fixture city', country: 'ZZ', lat: 22.5, lon: 114, ground_truth: false };
  const session = { collected_at: '2026-10-10T00:00:00Z', targets: [{ ip: '8.8.8.8', geoip: geo }], observations: [
    { observer_id: 'ssh:fixture', observer_name: 'fixture', target_ip: '8.8.8.8', received: 2, requested_count: 4, loss_fraction: .5, min_rtt_ms: 10.2 },
    { observer_id: 'local', observer_name: '本机', target_ip: '8.8.8.8', received: 0, requested_count: 4, loss_fraction: 1, min_rtt_ms: null, error: 'Fixture timeout' },
  ] };
  let probes = 0;
  // These are explicit browser fixtures. No SSH/ping or GeoIP download runs in this test.
  await page.route('**/api/lab/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/inventory')) return route.fulfill({ json: { nodes: [{ id: 'local', name: '本机', ip: null, kind: 'local', geoip: null }, { id: 'ssh:fixture', name: 'fixture', ip: '1.1.1.1', kind: 'ssh', geoip: geo }], geoip: { available: true, database: 'fixture.mmdb' } } });
    if (path.endsWith('/latest')) return route.fulfill({ json: session });
    if (path.endsWith('/resolve')) return route.fulfill({ json: { addresses: ['8.8.8.8'] } });
    if (path.endsWith('/probe')) { probes++; expect(route.request().postDataJSON().count).toBe(4); return route.fulfill({ json: session }); }
    if (path.endsWith('/analyze')) {
      const body = route.request().postDataJSON();
      const config: Config = { ...c, data_source: 'measured', position_basis: 'geoip_reference',
        client: { name: 'Fixture city · GeoIP参考', lat: geo.lat, lon: geo.lon }, vpn: body.target,
        vps: [{ ...c.vps[0], id: 'ssh_fixture', name: 'fixture', lat: geo.lat, lon: geo.lon, base_rtt_ms: null, measured_samples_ms: [10.21, 12.31] }],
        strategy: { ...c.strategy, name: body.strategy, target: body.target, use_vpn_reference: false, delay_ms: body.delay_ms, delay_budget_ms: body.budget_ms },
      };
      const result = await (await request.post('http://127.0.0.1:8000/api/simulate', { data: config })).json();
      return route.fulfill({ json: { config, result, target_geoip: geo, excluded: [{ observer: '本机', reason: 'no_successful_echo_reply' }], actual_delay_injected: false } });
    }
    if (path.endsWith('/source-plan')) return route.fulfill({ json: { source: geo, status: 'planned', baseline_rtt_ms: 50, target_rtt_ms: 30, added_delay_ms: 0, achieved_rtt_ms: 50, physically_infeasible: true, reason: 'target_below_original', label_changes_geoip: false, actual_delay_injected: false } });
    throw new Error(`Unexpected fixture path ${path}`);
  });
  await page.goto('/#vpn');
  await expect(page.getByRole('heading', { name: '实测 RTT' })).toBeVisible();
  await expect(page.locator('.lab-results')).toContainText('Fixture timeout');
  expect(probes).toBe(0);
  await page.getByLabel('被测端点', { exact: true }).fill('8.8.8.8');
  await page.getByRole('button', { name: '发送 ping · 每节点 4 次' }).click();
  await expect(page.getByRole('button', { name: '发送 ping · 每节点 4 次' })).toBeEnabled();
  expect(probes).toBe(1);
  await page.getByLabel('预览策略').selectOption('fixed');
  await page.getByLabel('预览固定延迟').fill('30');
  await page.getByLabel('延迟预算', { exact: true }).fill('2');
  await page.getByRole('button', { name: '预览加时延后的定位' }).click();
  await expect(page.locator('.lab-results')).toContainText('12.21');
  await expect(page.locator('.metrics-strip')).toContainText('Fixture city');
  await expect(page.locator('.vpn-lab')).toContainText('未纳入定位：本机');
  await page.getByLabel('来源 IP', { exact: true }).fill('2001:4860:4860::8888');
  await page.getByRole('button', { name: '查询并预览规则' }).click();
  await expect(page.locator('.source-preview')).toContainText('target_below_original');
  await expect(page.locator('.source-preview')).toContainText('原始 50 ms');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: '保存分析', exact: true }).click();
  expect((await download).suggestedFilename()).toBe('mirage-measured-analysis.json');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(395);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.screenshot({ path: 'test-results/vpn-demo.png', fullPage: true });
  await page.getByRole('button', { name: '加载到 RTT 实验室' }).click();
  await expect(page.getByRole('heading', { name: 'RTT 采样模拟' })).toBeVisible();
  await expect(page.locator('.sampling-meta')).toContainText('ICMP 实测 · 1 个节点 · 2 个样本');
  await expect(page.getByLabel('每节点采样次数')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '重放样本' })).toBeEnabled();
  await page.locator('.sampling-advanced > summary').click();
  await page.locator('.vp-card > summary').click();
  await expect(page.getByLabel('ssh_fixture 原始 RTT')).toBeDisabled();
  await expect(page.getByRole('button', { name: '添加节点', exact: true })).toBeDisabled();
  await expect(page.locator('.result-bar')).toContainText('已生成候选范围');
  expect(errors).toEqual([]);
});

test('production VPN page uses local GeoIP and sends no probes on load', async ({ page }) => {
  const mutations: string[] = [], external: string[] = [];
  page.on('request', r => { if (r.url().includes('/api/lab/') && r.method() === 'POST') mutations.push(r.url()); if (!r.url().startsWith('http://127.0.0.1:8000') && !r.url().startsWith('data:')) external.push(r.url()); });
  await page.goto('http://127.0.0.1:8000/#vpn');
  await expect(page.getByRole('heading', { name: '实测 RTT' })).toBeVisible();
  await expect(page.getByRole('button', { name: '发送 ping · 每节点 4 次' })).toBeVisible();
  expect(mutations).toEqual([]); expect(external).toEqual([]);
});
