import { useEffect, useState } from 'react';
import { Activity, ArrowDownToLine, ArrowRight, Globe2, Radar, Shield } from 'lucide-react';
import { api, download } from './api';
import MapPanel from './MapPanel';
import AtlasPanel from './AtlasPanel';
import type { Config, Location, Simulation } from './types';

type Geo = { ip: string; status: string; city: string | null; country: string | null; lat: number | null; lon: number | null };
type Node = { id: string; name: string; ip: string | null; kind: string; geoip: Geo | null };
type Observation = { observer_id: string; observer_name: string; target_ip: string; received: number; requested_count: number; loss_fraction: number; min_rtt_ms: number | null; error?: string; local_route?: { interface_alias?: string } };
type Session = { collected_at?: string; observations: Observation[]; targets: { ip: string; geoip: Geo }[] };
type Analysis = { config: Config; result: Simulation; target_geoip: Geo; target_regions?: { before_contains_target: boolean; after_contains_target: boolean }[]; excluded: { observer: string; reason: string }[] };
type Plan = { source: Geo; status: string; baseline_rtt_ms: number; target_rtt_ms?: number; added_delay_ms?: number; achieved_rtt_ms?: number; physically_infeasible?: boolean; reason?: string };
const cities: Location[] = [
  { name: '新加坡', lat: 1.3521, lon: 103.8198 }, { name: '东京', lat: 35.6762, lon: 139.6503 },
  { name: '香港', lat: 22.3193, lon: 114.1694 }, { name: '洛杉矶', lat: 34.0522, lon: -118.2437 },
  { name: '伦敦', lat: 51.5074, lon: -.1278 },
];
const fmt = (v: number | null | undefined, digits = 1) => v == null ? '—' : v.toLocaleString('en-US', { maximumFractionDigits: digits });
const cityLabel = (geo?: Geo | null) => geo?.city ? `${geo.city} · ${geo.country ?? ''}` : geo?.status ?? '位置未知';

export default function VPNLab({ defaultConfig, onLoad }: { defaultConfig: Config; onLoad: (c: Config) => void }) {
  const [nodes, setNodes] = useState<Node[]>([]), [selected, setSelected] = useState<string[]>(['local']);
  const [available, setAvailable] = useState(false), [database, setDatabase] = useState('');
  const [session, setSession] = useState<Session>({ observations: [], targets: [] });
  const [host, setHost] = useState(''), [targetIP, setTargetIP] = useState('');
  const [target, setTarget] = useState<Location>(cities[0]), [strategy, setStrategy] = useState('target_profile');
  const [budget, setBudget] = useState(200), [delay, setDelay] = useState(30);
  const [averageBudget, setAverageBudget] = useState(25), [referenceIP, setReferenceIP] = useState('');
  const [localEnabled, setLocalEnabled] = useState(false), [local, setLocal] = useState<Location>({ name: '本机 · 手工参考', lat: 39.9042, lon: 116.4074 });
  const [observerLocations, setObserverLocations] = useState<Record<string, Location>>({});
  const [analysis, setAnalysis] = useState<Analysis | null>(null), [plan, setPlan] = useState<Plan | null>(null);
  const [sourceIP, setSourceIP] = useState(''), [baseline, setBaseline] = useState(50);
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [revision, setRevision] = useState(0), [computedRevision, setComputedRevision] = useState(-1);
  const dirty = revision !== computedRevision;
  const changed = () => { setRevision(v => v + 1); setPlan(null); };
  useEffect(() => {
    let active = true;
    Promise.all([api<{ nodes: Node[]; geoip: { available: boolean; database?: string } }>('lab/inventory'), api<Session>('lab/latest')])
      .then(([inventory, latest]) => {
        if (!active) return;
        setNodes(inventory.nodes); setAvailable(inventory.geoip.available); setDatabase(inventory.geoip.database ?? ''); setSession(latest);
        const preferred = latest.targets[0]?.ip ?? inventory.nodes.find(n => n.ip)?.ip ?? '';
        setHost(preferred); setTargetIP(preferred);
      }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);
  const action = async (label: string, task: () => Promise<void>) => {
    setBusy(label); setError(''); try { await task(); } catch (e) { setError((e as Error).message); } finally { setBusy(''); }
  };
  const collect = () => action('probe', async () => {
    const resolved = await api<{ addresses: string[] }>('lab/resolve', { host });
    if (!resolved.addresses.length) throw new Error('没有可用的公网 IP。');
    const ip = resolved.addresses.includes(targetIP) ? targetIP : resolved.addresses[0];
    const value = await api<Session>('lab/probe', { observers: selected, targets: [ip], count: 4, timeout_ms: 1500 });
    setSession(value); setTargetIP(ip); setAnalysis(null); changed();
  });
  const analyze = () => action('analyze', async () => {
    const value = await api<Analysis>('lab/analyze', { target_ip: targetIP, target, strategy, delay_ms: delay, budget_ms: budget, average_budget_ms: averageBudget, local_location: localEnabled ? local : null, observer_locations: observerLocations });
    setAnalysis(value); setComputedRevision(revision);
  });
  const mapConfig: Config = analysis?.config ?? { ...defaultConfig, client: defaultConfig.client, vpn: target, vps: [], relay: null };
  const rows = session.observations.filter(r => r.target_ip === targetIP);
  const n = analysis?.result.metrics;
  const before = analysis?.result.baseline[0], after = analysis?.result.obfuscated[0];
  return <div className="vpn-lab">
    {!available && <div className="notice amber">GeoIP 数据库未安装。运行 <code>pixi run geoip-download</code> 后刷新；真实采集仍可用，位置分析需要数据库。</div>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="lab-grid"><section className="card lab-controls"><div className="card-heading"><Radar size={18} /><h3>采集 RTT</h3></div>
      <label className="field"><span>被测端点 · 公网 IP / 域名</span><input aria-label="被测端点" value={host} onChange={e => setHost(e.target.value)} placeholder="公网 IP 或域名" /></label>
      {nodes.some(n => n.ip) && <div className="button-row">{nodes.filter(n => n.ip).map(n => <button key={n.id} disabled={!!busy} onClick={() => { setHost(n.ip!); setTargetIP(n.ip!); setAnalysis(null); changed(); }}>{n.name}</button>)}</div>}
      <p className="muted">选择探测节点</p>
      <div className="node-choices">{nodes.map(node => <label className="check" key={node.id}><input type="checkbox" checked={selected.includes(node.id)} disabled={!!busy} onChange={e => setSelected(s => e.target.checked ? [...s, node.id] : s.filter(id => id !== node.id))} /><span><b>{node.name}</b><small>{node.ip ?? '实际出口受路由 / TUN / NAT 影响'} · {cityLabel(node.geoip)}</small></span></label>)}</div>
      <button className="primary run-button" disabled={!!busy || !host || !selected.length} onClick={() => void collect()}><Activity size={16} />{busy === 'probe' ? '正在采集真实 RTT…' : '发送 ping · 每节点 4 次'}</button>
      <label className="check"><input type="checkbox" checked={localEnabled} disabled={!!busy} onChange={e => { setLocalEnabled(e.target.checked); changed(); }} />提供本机的参考坐标，纳入定位</label>
      {localEnabled && <><div className="two-col"><label className="field"><span>本机参考纬度</span><input aria-label="本机参考纬度" type="number" min={-90} max={90} value={local.lat} onChange={e => { setLocal({ ...local, lat: +e.target.value }); changed(); }} /></label><label className="field"><span>本机参考经度</span><input aria-label="本机参考经度" type="number" min={-180} max={180} value={local.lon} onChange={e => { setLocal({ ...local, lon: +e.target.value }); changed(); }} /></label></div><p className="notice amber">初始坐标仅为北京示例，请按实际观测出口核实并修改。TUN 可能让 ping 在远端代理应答。</p></>}
      {nodes.some(n => n.kind === 'ssh') && <details className="observer-coordinates"><summary>校正 SSH 节点的参考位置</summary><p className="panel-footnote">默认用 GeoIP。若知道实际机房坐标，可手工覆盖；这不会修改数据库标签。</p>{nodes.filter(n => n.kind === 'ssh').map(node => <div key={node.id}>
        <label className="check"><input type="checkbox" disabled={!!busy} checked={!!observerLocations[node.id]} onChange={e => { const value = { ...observerLocations }; if (e.target.checked) value[node.id] = { name: `${node.name} · 手工参考`, lat: node.geoip?.lat ?? 0, lon: node.geoip?.lon ?? 0 }; else delete value[node.id]; setObserverLocations(value); changed(); }} />{node.name} · 使用手工机房坐标</label>
        {observerLocations[node.id] && <div className="two-col">{(['lat', 'lon'] as const).map(key => <label className="field" key={key}><span>{node.name} {key === 'lat' ? '纬度' : '经度'}</span><input type="number" disabled={!!busy} aria-label={`${node.name} 参考 ${key}`} min={key === 'lat' ? -90 : -180} max={key === 'lat' ? 90 : 180} value={observerLocations[node.id][key]} onChange={e => { setObserverLocations({ ...observerLocations, [node.id]: { ...observerLocations[node.id], [key]: +e.target.value } }); changed(); }} /></label>)}</div>}
      </div>)}</details>}
    </section>
    <section className="card lab-controls"><div className="card-heading"><Globe2 size={18} /><h3>用实测样本模拟延迟</h3></div>
      <label className="field"><span>期望位置标签</span><select aria-label="期望位置标签" value={cities.find(c => c.name === target.name)?.name ?? 'custom'} disabled={!!busy} onChange={e => { const city = cities.find(c => c.name === e.target.value); if (city) setTarget(city); changed(); }}><option value="custom">自定义地图位置</option>{cities.map(c => <option key={c.name}>{c.name}</option>)}</select></label>
      <div className="two-col"><label className="field"><span>期望纬度</span><input aria-label="期望纬度" disabled={!!busy} type="number" min={-90} max={90} value={target.lat} onChange={e => { setTarget({ ...target, name: '自定义位置', lat: +e.target.value }); changed(); }} /></label><label className="field"><span>期望经度</span><input aria-label="期望经度" disabled={!!busy} type="number" min={-180} max={180} value={target.lon} onChange={e => { setTarget({ ...target, name: '自定义位置', lon: +e.target.value }); changed(); }} /></label></div>
      <label className="field"><span>预览策略</span><select aria-label="预览策略" value={strategy} disabled={!!busy} onChange={e => { setStrategy(e.target.value); changed(); }}><option value="target_profile">按探测来源匹配期望 RTT</option><option value="fixed">统一固定延迟</option><option value="adaptive">Adaptive 候选区域优化</option></select></label>
      {strategy === 'adaptive' && <label className="field"><span>平均附加 RTT 预算 / ms</span><input aria-label="实测平均预算" type="number" min={0} value={averageBudget} disabled={!!busy} onChange={e => { setAverageBudget(+e.target.value); changed(); }} /></label>}
      <label className="field"><span>每个包的附加 RTT 预算 / ms</span><input aria-label="延迟预算" type="number" min={0} max={1000} disabled={!!busy} value={budget} onChange={e => { setBudget(+e.target.value); changed(); }} /></label>
      {strategy === 'fixed' && <label className="field"><span>固定附加 RTT / ms</span><input aria-label="预览固定延迟" type="number" min={0} value={delay} disabled={!!busy} onChange={e => { setDelay(+e.target.value); changed(); }} /></label>}
      {session.targets.length > 0 && <label className="field"><span>分析已采集端点</span><select aria-label="分析端点" value={targetIP} disabled={!!busy} onChange={e => { setTargetIP(e.target.value); setAnalysis(null); changed(); }}>{session.targets.map(t => <option value={t.ip} key={t.ip}>{t.ip}</option>)}</select></label>}
      <button className="primary run-button" disabled={!!busy || !available || !rows.length} onClick={() => void analyze()}><Shield size={16} />{busy === 'analyze' ? '计算中…' : '预览加时延后的定位'}</button>
      {session.targets.length > 1 && <details className="observer-coordinates"><summary>从已有配对测量生成参考 Profile</summary><label className="field"><span>同一 VP 测量的受控参考端点</span><select aria-label="配对参考端点" value={referenceIP} onChange={e => setReferenceIP(e.target.value)}><option value="">请选择</option>{session.targets.filter(t => t.ip !== targetIP).map(t => <option key={t.ip} value={t.ip}>{t.ip}</option>)}</select></label><p className="panel-footnote">参考端点位置使用上方手工期望标签，请核实其机房。这里不假定端点真的在所选城市，也不把反向测量当成同方向。</p><button disabled={!!busy || !referenceIP} onClick={() => void action('pair', async () => { const value = await api<{config:Config}>('lab/paired-reference', { real_ip:targetIP,reference_ip:referenceIP,target,local_location:localEnabled ? local : null,observer_locations:observerLocations }); onLoad(value.config); })}>生成配对 Profile 并载入实验室</button></details>}
    </section></div>
    <section className="card lab-results"><div className="card-heading"><Activity size={18} /><h3>测量记录</h3><div className="spacer" /><span className="muted">{session.collected_at ? new Date(session.collected_at).toLocaleString() : '尚未采集'}</span><button disabled={!session.observations.length} onClick={() => download('mirage-measured-icmp.json', JSON.stringify(session, null, 2))}><ArrowDownToLine size={15} />原始记录</button></div>
      <div className="table-scroll"><table><thead><tr><th>来源 → 端点</th><th>接收 / 请求</th><th>丢包</th><th>实测最小 RTT</th><th>计时上界 RTT</th><th>加时延后</th><th>目标 / 残差</th><th>状态</th></tr></thead><tbody>{rows.map(row => {
        const m = analysis?.result.measurements.find(m => m.id === row.observer_id.replace(/[^a-zA-Z0-9_-]/g, '_'));
        return <tr key={row.observer_id}><td>{row.observer_name}<small>{row.target_ip}</small></td><td>{row.received} / {row.requested_count}</td><td>{fmt(row.loss_fraction * 100)}%</td><td>{fmt(row.min_rtt_ms, 2)} ms</td><td>{fmt(m?.original_rtt_ms, 2)}</td><td>{fmt(m?.observed_rtt_ms, 2)} ms</td><td>{fmt(m?.target_rtt_ms)} / {fmt(m?.residual_ms)}</td><td><span className={`status-pill ${row.error || m?.physically_infeasible ? 'warning' : ''}`}>{row.error ? '采集失败' : !row.received ? '未应答' : !m ? '仅实测记录' : m.physically_infeasible ? '目标不可行' : '策略可行'}</span>{row.error && <small title={row.error}>{row.error}</small>}</td></tr>;
      })}</tbody></table></div>{!rows.length && <p className="empty">选择探测来源与端点，采集一组真实样本。</p>}
    </section>
    {analysis && <><div className="metrics-strip"><div><span>数据库标签 · 原始参考</span><strong>{cityLabel(analysis.target_geoip)}</strong><p>GeoIP 近似位置</p></div><div><span>平均附加 RTT / P95</span><strong>{fmt(n?.mean_added_latency_ms)} / {fmt(n?.p95_added_latency_ms)}<small>ms</small></strong><p>{dirty ? '参数已改变，请重新预览' : '从真实样本进行仿真'}</p></div><div><span>候选面积 · 原始 → 策略</span><strong>{fmt((before?.cbg.area_estimate_km2 ?? 0) / 1e6, 2)} <ArrowRight size={16} />{fmt((after?.cbg.area_estimate_km2 ?? 0) / 1e6, 2)}<small>M km²</small></strong><p>未校准球面上界模型</p></div><div><span>不可行来源</span><strong>{n?.infeasible_vps}<small>/ {analysis.config.vps.length} VP</small></strong><p>WLS：{after?.wls.status}</p></div></div>
      <MapPanel targetOnly config={{ ...mapConfig, vpn: target }} before={before} after={after} running={!!busy} onLocation={(kind, point) => { if (kind === 'vpn' && !busy) { setTarget({ name: '自定义地图位置', ...point }); changed(); } }} />
      {analysis.target_regions?.[0] && <p className="notice">期望位置在候选区域内：原始 {analysis.target_regions[0].before_contains_target ? '是' : '否'} → 加时延后 {analysis.target_regions[0].after_contains_target ? '是' : '否'}</p>}
      {analysis.excluded.length > 0 && <p className="notice amber">未纳入定位：{analysis.excluded.map(v => `${v.observer} (${v.reason})`).join('；')}</p>}
      {analysis.result.warnings.map(w => <p className="panel-footnote" key={w}>{w}</p>)}
      <div className="button-row"><button disabled={dirty || !!busy} onClick={() => onLoad(analysis.config)}>加载到 RTT 实验室 <ArrowRight size={15} /></button><button disabled={dirty} onClick={() => download('mirage-measured-analysis.json', JSON.stringify(analysis, null, 2))}><ArrowDownToLine size={15} />保存分析</button></div>
    </>}
    <section className="card lab-controls source-preview"><div className="card-heading"><Globe2 size={18} /><h3>单来源延迟估算</h3></div><p className="muted">输入来源 IP 和原始 RTT，估算该来源需要增加的延迟。</p>
      <div className="source-fields"><label className="field"><span>来源 IPv4 / IPv6</span><input aria-label="来源 IP" value={sourceIP} placeholder="公网 IP" onChange={e => { setSourceIP(e.target.value); setPlan(null); }} /></label><label className="field"><span>假定原始 RTT / ms</span><input aria-label="来源原始 RTT" type="number" min={0} value={baseline} onChange={e => { setBaseline(+e.target.value); setPlan(null); }} /></label><button className="primary" disabled={!!busy || !sourceIP || !available} onClick={() => void action('source', async () => setPlan(await api<Plan>('lab/source-plan', { source_ip: sourceIP, baseline_ms: baseline, target, budget_ms: budget })))}>查询并预览规则</button></div>
      {plan && <div className="notice"><b>{cityLabel(plan.source)}</b> → 期望标签 {target.name} · {plan.status === 'planned' ? `原始 ${fmt(plan.baseline_rtt_ms)} ms，目标 ${fmt(plan.target_rtt_ms)} ms，附加 ${fmt(plan.added_delay_ms)} ms，达到 ${fmt(plan.achieved_rtt_ms)} ms。${plan.physically_infeasible ? `目标不可行 (${plan.reason})` : '延迟预算内可匹配该模型的 RTT。'}` : '没有公开 GeoIP 坐标，无法制定地理策略。'}</div>}
    </section>
    <AtlasPanel onLoad={onLoad} />
    <p className="panel-footnote">{database || 'GeoIP database'} · <a href="https://db-ip.com" target="_blank" rel="noreferrer">IP Geolocation by DB-IP</a> · <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a></p>
  </div>;
}
