import { expect, test } from '@playwright/test';
import type { Config } from '../src/types';

test('Atlas imports only on demand, displays loss and loads measured RTT into the lab', async ({ page, request }) => {
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  const base = await (await request.get('http://127.0.0.1:8000/api/default')).json() as Config;
  const config: Config = { ...base, data_source: 'measured', position_basis: 'geoip_reference',
    vps: base.vps.slice(0, 3).map((v, i) => ({ ...v, id: `atlas_${i+1}`, probe_type: 'atlas_probe', base_rtt_ms: null, measured_samples_ms: [35+i*10, 37+i*10] })) };
  const result = await (await request.post('http://127.0.0.1:8000/api/simulate', { data: config })).json();
  let imports = 0;
  const plan = { echo_requests: 63, estimated_credits: 126, probes: [{id: 1, country_code:'SG'}] };
  await page.route('**/api/atlas/**', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: {status:'not_imported',plan,analysis:null,session:null} });
    expect(route.request().postDataJSON()).toEqual({measurement_ids:[123]}); imports++;
    return route.fulfill({json:{status:'ready',plan,analysis:{runs:[{comparison_policy:'original',measurement_id:123,config,result,target_geoip:{city:'Fixture Atlas'},excluded:[]}],errors:[],note:'Fixture measured input; simulated delay'},session:{observations:[{observer_name:'Atlas fixture',target_ip:'8.8.8.8',received:2,requested_count:3,loss_fraction:1/3}]}}});
  });
  await page.goto('/#vpn');
  await expect(page.getByRole('heading',{name:'RIPE Atlas / 多地点实测'})).toBeVisible();
  expect(imports).toBe(0);
  await page.getByLabel('Atlas 测量 ID').fill('123');
  await page.getByRole('button',{name:'读取 Atlas 测量',exact:true}).click();
  await expect(page.getByRole('cell').filter({hasText:'Fixture Atlas'})).toBeVisible();
  expect(imports).toBe(1);
  await page.getByText('原始测量接收率与丢包',{exact:true}).click();
  await expect(page.getByText('2 / 3',{exact:true})).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(395);
  await page.getByRole('button',{name:'载入 RTT 实验室',exact:true}).click();
  await expect(page.getByRole('heading',{name:'RTT 采样模拟'})).toBeVisible();
  await page.locator('.sampling-advanced > summary').click();
  await page.locator('.vp-card > summary').click();
  await expect(page.getByLabel('atlas_1 原始 RTT')).toBeDisabled();
  expect(errors).toEqual([]);
});
