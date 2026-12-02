import { useCallback, useEffect, useRef, useState } from 'react';
import { Activity, ArrowDownToLine, ArrowRight, BookOpen, Check, ChevronRight, Compass, FlaskConical, Layers3, MapPin, Plus, Radar, RotateCcw, Shield, SlidersHorizontal, Trash2, Waypoints } from 'lucide-react';
import { api, download } from './api';
import MapPanel from './MapPanel';
import VPNLab from './VPNLab';
import { RoutingPanel, LeakagePanel, CatalogPanel, ExperimentsPanel } from './Phase2Panels';
import type { Comparison, Config, Location, Simulation, Strategy, StrategyName, VP } from './types';

const strategies: [StrategyName, string][] = [
  ['original', '原始 RTT'], ['fixed', '固定延迟'], ['randomized', '随机延迟'],
  ['target_profile', '目标 RTT'], ['adaptive', '自适应延迟'],
  ['composite', '组合策略'], ['full_override', '覆写 RTT'],
];
const pages = [
  { id: 'playground', name: 'RTT 实验室', title: 'RTT 采样模拟', icon: Radar },
  { id: 'vpn', name: '实测 RTT', title: '实测 RTT', icon: Activity },
  { id: 'performance', name: '策略对比', title: '策略对比', icon: FlaskConical },
  { id: 'intro', name: '研究背景', title: '研究背景', icon: BookOpen },
  { id: 'leakage', name: '路由与协议', title: '路由与协议', icon: Waypoints },
  { id: 'catalog', name: 'VP 数据库', title: 'VP 数据库', icon: Compass },
  { id: 'experiments', name: '批量实验', title: '批量实验', icon: FlaskConical },
  { id: 'roadmap', name: '研究路线', title: '研究路线', icon: Waypoints },
];
function pageFromHash() {
  return pages.find(item => item.id === window.location.hash.slice(1))?.id ?? 'playground';
}
const regionLabels: Record<string, string> = {
  candidate_region: '已生成候选范围', resolution_limited: '精度有限',
  inconsistent: '无交集', unconstrained: '范围不限',
};

const fmt = (value: number | null | undefined, digits = 1) => value == null ? '—' : value.toLocaleString('en-US', { maximumFractionDigits: digits });
const covered = (value: boolean | null | undefined) => value == null ? '未提供真值' : value ? '是' : '否';
const area = (value: number | undefined) => value == null ? '—' : value >= 1e6 ? `${fmt(value / 1e6, 2)}M` : `${fmt(value / 1000, 1)}k`;
const fingerprint = (value: unknown): string => JSON.stringify(value, (_key, item) =>
  item && typeof item === 'object' && !Array.isArray(item)
    ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item);

function NumberField({ label, value, onChange, min, max, step = .1, nullable = false }: {
  label: string; value: number | null; onChange: (v: number | null) => void; min?: number; max?: number; step?: number | 'any'; nullable?: boolean;
}) {
  return <label className="field"><span>{label}</span><input aria-label={label} type="number" value={value ?? ''} min={min} max={max} step={step}
    placeholder={nullable ? '自动生成' : ''} onChange={e => {
      if (nullable && e.target.value === '') onChange(null);
      else if (e.target.value !== '' && Number.isFinite(Number(e.target.value))) onChange(Number(e.target.value));
    }} /></label>;
}

function LocationEditor({ label, location, onChange }: { label: string; location: Location; onChange: (v: Location) => void }) {
  return <div className="location-editor"><h4><MapPin size={14} />{label}</h4>
    <label className="field"><span>名称</span><input aria-label={`${label}名称`} value={location.name} onChange={e => onChange({ ...location, name: e.target.value })} /></label>
    <div className="two-col"><NumberField label={`${label}纬度`} value={location.lat} min={-90} max={90} onChange={v => onChange({ ...location, lat: v!, source: 'manual', verified: false, verification_note: null })} />
      <NumberField label={`${label}经度`} value={location.lon} min={-180} max={180} onChange={v => onChange({ ...location, lon: v!, source: 'manual', verified: false, verification_note: null })} /></div>
    <label className="field"><span>位置来源</span><select aria-label={`${label}位置来源`} value={location.source ?? 'manual'} onChange={e => onChange({ ...location, source: e.target.value as Location['source'], verified: e.target.value === 'verified', verification_note: e.target.value === 'verified' ? location.verification_note : null })}><option value="synthetic">合成场景位置</option><option value="estimated">GeoIP 估计</option><option value="manual">手工声明 · 未核实</option><option value="verified">已核实 · 需证据</option></select></label>
    {location.source === 'verified' && <label className="field"><span>核实证据（不可留空）</span><input aria-label={`${label}核实证据`} value={location.verification_note ?? ''} onChange={e => onChange({ ...location, verification_note: e.target.value })} /></label>}
  </div>;
}

function PerformanceChart({ comparison, metric }: { comparison: Comparison; metric: 'area_km2' | 'wls_error_km' }) {
  const rows = comparison.rows.filter(r => r[metric].mean !== null);
  if (!rows.length) return <p className="empty">当前没有可报告的真值误差；请检查独立 VP 数量与位置核实状态。</p>;
  const colors = ['var(--teal)', 'var(--violet)', 'var(--amber)', '#a03d65', '#3e6490', '#63655d'];
  const width = 820, height = 330, left = 85, right = 30, top = 30, bottom = 65;
  const maxX = Math.max(1, ...rows.map(r => r.added_latency_ms.high ?? r.added_latency_ms.mean ?? 0)) * 1.15;
  const maxY = Math.max(1, ...rows.map(r => r[metric].high ?? r[metric].mean ?? 0)) * 1.15;
  const x = (v: number) => left + Math.max(0, v) / maxX * (width - left - right);
  const y = (v: number) => height - bottom - Math.max(0, v) / maxY * (height - top - bottom);
  return <svg className="performance-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="隐私与性能对比图">
    {Array.from({ length: 5 }, (_, i) => <g key={i}>
      <line x1={left} x2={width - right} y1={y(maxY * i / 4)} y2={y(maxY * i / 4)} stroke="var(--line)" />
      <text x={left - 12} y={y(maxY * i / 4) + 4} textAnchor="end">{fmt(maxY * i / 4, 0)}</text>
      <text x={x(maxX * i / 4)} y={height - bottom + 24} textAnchor="middle">{fmt(maxX * i / 4)}</text>
    </g>)}
    <text x={width / 2} y={height - 15} textAnchor="middle">平均正附加 RTT / ms</text>
    <text transform={`translate(17 ${height / 2}) rotate(-90)`} textAnchor="middle">{metric === 'area_km2' ? '候选区域面积 / km²' : 'WLS 端点误差 / km'}</text>
    {rows.map((r, i) => <g key={`${r.strategy}-${r.group}`} stroke={colors[i % colors.length]}>
      {r[metric].low !== null && <line x1={x(r.added_latency_ms.mean!)} x2={x(r.added_latency_ms.mean!)} y1={y(r[metric].low!)} y2={y(r[metric].high!)} strokeWidth="2" />}
      {r.added_latency_ms.low !== null && <line y1={y(r[metric].mean!)} y2={y(r[metric].mean!)} x1={x(r.added_latency_ms.low!)} x2={x(r.added_latency_ms.high!)} strokeWidth="2" />}
      {r.mode === 'simulation_only' ? <rect x={x(r.added_latency_ms.mean!) - 5} y={y(r[metric].mean!) - 5} width="10" height="10" fill={colors[i % colors.length]} /> :
        <circle cx={x(r.added_latency_ms.mean!)} cy={y(r[metric].mean!)} r="5" fill={colors[i % colors.length]} />}
      <title>{r.strategy} · {r.group} · {r.mode}: {fmt(r[metric].mean)}</title>
    </g>)}
  </svg>;
}

export default function App() {
  const [page, setPage] = useState(pageFromHash), [config, setConfig] = useState<Config | null>(null);
  const [result, setResult] = useState<Simulation | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [auto, setAuto] = useState(false), [groupId, setGroupId] = useState(''), [comparison, setComparison] = useState<Comparison | null>(null);
  const [repetitions, setRepetitions] = useState(10), [metric, setMetric] = useState<'area_km2' | 'wls_error_km'>('area_km2');
  const [expandedVP, setExpandedVP] = useState(''), [comparisonBusy, setComparisonBusy] = useState(false), [exportBusy, setExportBusy] = useState(false);
  const configFile = useRef<HTMLInputElement>(null), profileFile = useRef<HTMLInputElement>(null);
  const runVersion = useRef(0), runController = useRef<AbortController | null>(null);
  const currentConfigKey = useRef(''); currentConfigKey.current = fingerprint(config);
  const advanced = useRef<HTMLDetailsElement>(null);
  const autoTimer = useRef<number | undefined>(undefined);
  const runningKey = useRef('');
  const configKey = fingerprint(config), resultKey = fingerprint(result?.config ?? null);

  const navigate = (id: string) => {
    setPage(id);
    if (window.location.hash !== '#' + id) window.location.hash = id;
  };
  useEffect(() => {
    const syncPage = () => setPage(pageFromHash());
    window.addEventListener('hashchange', syncPage);
    return () => window.removeEventListener('hashchange', syncPage);
  }, []);

  const run = useCallback(async (c: Config) => {
    window.clearTimeout(autoTimer.current);
    runningKey.current = fingerprint(c);
    runController.current?.abort(); const controller = new AbortController(); runController.current = controller;
    const version = ++runVersion.current; setBusy(true); setError('');
    try { const value = await api<Simulation>('simulate', c, controller.signal); if (version === runVersion.current) { setResult(value); setConfig(current => current && fingerprint(current) === fingerprint(c) && fingerprint(current) !== fingerprint(value.config) ? value.config : current); } }
    catch (e) { if (version === runVersion.current && (e as Error).name !== 'AbortError') setError((e as Error).message); }
    finally { if (version === runVersion.current) { runningKey.current = ''; setBusy(false); } }
  }, []);
  const loadScenario = useCallback((scenario: Config) => {
    setConfig(scenario);
    setResult(null);
    setGroupId('');
    void run(scenario);
  }, [run]);
  useEffect(() => {
    const controller = new AbortController();
    api<Config>('default', undefined, controller.signal).then(loadScenario).catch(e => {
      if (e.name !== 'AbortError') setError(e.message);
    });
    return () => controller.abort();
  }, [loadScenario]);
  useEffect(() => {
    if (!auto || !config || configKey === resultKey || runningKey.current === configKey) return;
    const timer = window.setTimeout(() => void run(config), 400);
    autoTimer.current = timer;
    return () => window.clearTimeout(timer);
  }, [config, configKey, resultKey, auto, run]);
  useEffect(() => { setComparison(null); }, [config]);

  const update = (patch: Partial<Config>) => setConfig(c => c ? { ...c, ...patch } : c);
  const updateStrategy = (patch: Partial<Strategy>) => setConfig(c => c ? { ...c, strategy: { ...c.strategy, ...patch } } : c);
  const updateVP = (id: string, patch: Partial<VP>) => setConfig(c => c ? { ...c, vps: c.vps.map(v => v.id === id ? { ...v, ...patch, ...(('lat' in patch || 'lon' in patch) ? { source: 'manual' as const, verified: false, verification_note: null } : {}) } : v) } : c);
  const onLocation = useCallback((kind: string, location: { lat: number; lon: number }) => setConfig(c => {
    if (!c) return c;
    const point = { lat: +location.lat.toFixed(5), lon: +location.lon.toFixed(5) };
    if (kind === 'client' || kind === 'vpn') return { ...c, [kind]: { ...c[kind], ...point, source: 'manual', verified: false, verification_note: null } };
    if (kind === 'relay') return { ...c, relay: { name: '中继', ...c.relay, ...point, source: 'manual', verified: false, verification_note: null } };
    if (kind === 'add_vp') {
      if (c.data_source === 'measured') return c;
      let n = c.vps.length + 1; while (c.vps.some(v => v.id === `vp${n}`)) n++;
      return { ...c, vps: [...c.vps, { id: `vp${n}`, name: `VP ${n}`, ...point, base_rtt_ms: null,
        reference_rtt_ms: null, route: 'direct', family: 'ipv4', path_stretch: 1.2, asymmetry_ms: 0,
        processing_ms: 2, jitter_ms: 0, noise_ms: 0 }] };
    }
    return { ...c, vps: c.vps.map(v => v.id === kind ? { ...v, ...point, source: 'manual' as const, verified: false, verification_note: null } : v) };
  }), []);
  const chooseStrategy = (name: StrategyName) => {
    if (!config) return;
    const steps = name === 'composite' ? ['target_profile', 'fixed', 'randomized'].map(s => ({ ...config.strategy, name: s as StrategyName, steps: [], simulation_only: false, profile_override: false })) : [];
    update({ physical_mode: name !== 'full_override', strategy: { ...config.strategy, name, steps, profile_override: false, simulation_only: name === 'full_override' } });
    if (name !== 'original' && name !== 'fixed' && advanced.current) advanced.current.open = true;
  };
  const reset = async () => { try { loadScenario(await api<Config>('default')); } catch (e) { setError((e as Error).message); } };
  const importFile = async (file: File | undefined, profile: boolean) => {
    if (!file) return;
    const ext = file.name.split('.').pop()?.toLowerCase(); const format = ext === 'yml' ? 'yaml' : ext;
    if (!['json', 'yaml', 'csv'].includes(format ?? '')) { setError('支持 JSON、YAML、CSV 文件。'); return; }
    try {
      const request = { format, content: await file.text() };
      if (profile) {
        const strategy = await api<Strategy>('profile/import', { ...request, default_rtt_ms: config?.strategy.default_rtt_ms ?? 100 });
        update({ strategy, physical_mode: strategy.name !== 'full_override' });
      } else loadScenario(await api<Config>('config/import', request));
      setError('');
    } catch (e) { setError((e as Error).message); }
  };
  const exportConfig = async (format: string) => {
    try {
      const response = await fetch(`/api/config/export?format=${format}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(config) });
      if (!response.ok) throw new Error(await response.text()); download(`mirage-config.${format}`, await response.blob());
    } catch (e) { setError((e as Error).message); }
  };
  const exportAll = async () => {
    setExportBusy(true);
    try {
      const response = await fetch('/api/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ config, include_comparison: true, repetitions }) });
      if (!response.ok) throw new Error(await response.text()); download('mirage-experiment.zip', await response.blob());
    } catch (e) { setError((e as Error).message); } finally { setExportBusy(false); }
  };
  const runComparison = async () => {
    if (!config) return; setComparisonBusy(true); setError('');
    const list: Strategy[] = strategies.filter(([s]) => s !== 'composite').map(([name]) => ({ ...config.strategy, name, steps: [], simulation_only: name === 'full_override' }));
    const configKey = fingerprint(config);
    try {
      const value = await api<Comparison>('compare', { config, strategies: list, repetitions });
      if (currentConfigKey.current === configKey) setComparison(value);
    }
    catch (e) { setError((e as Error).message); } finally { setComparisonBusy(false); }
  };
  const stale = !!config && !!result && configKey !== resultKey;
  const displayedResult = stale ? null : result;
  const groups = displayedResult?.obfuscated ?? [];
  const group = groups.find(g => g.id === groupId) ?? groups[0];
  const before = displayedResult?.baseline.find(g => g.id === group?.id);
  const measured = config?.data_source === 'measured';
  const sampleCount = config ? measured
    ? config.vps.reduce((sum, vp) => sum + (vp.measured_samples_ms?.length ?? 0), 0)
    : config.samples * config.vps.length
    : 0;
  const navButton = (item: typeof pages[number]) => (
    <button key={item.id} className={page === item.id ? 'active' : ''} aria-current={page === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}>
      <item.icon size={18} /><span>{item.name}</span>
    </button>
  );
  const morePages = pages.slice(3);

  return <div className="app-shell">
    <aside className="sidebar">
      <a className="brand" href="#playground"><div className="brand-symbol"><Layers3 size={24} /></div><span>mirage</span></a>
      <nav aria-label="实验室导航">
        {pages.slice(0, 3).map(navButton)}
        <details className="nav-more" open={morePages.some(item => item.id === page) || undefined}>
          <summary>更多工具</summary>
          {morePages.map(navButton)}
        </details>
      </nav>
    </aside>
    <main>
      <div className="content"><div className="page-heading">
        <h1>{pages.find(item => item.id === page)?.title}</h1>
        {config && page === 'playground' && <div className="heading-actions">
          <button disabled={busy} onClick={() => void reset()}><RotateCcw size={15} />恢复默认</button>
          <button disabled={exportBusy || busy || stale || !result} onClick={() => void exportAll()}><ArrowDownToLine size={16} />{exportBusy ? '正在打包…' : '导出实验'}</button>
        </div>}
      </div>
      {error && <div className="error" role="alert">{error}</div>}
      {!config && <p className="loading">正在连接本地实验 API…</p>}
      {page === 'vpn' && config && <VPNLab defaultConfig={config} onLoad={c => { loadScenario(c); navigate('playground'); }} />}
      {page === 'leakage' && config && <LeakagePanel config={config} onChange={setConfig} />}
      {page === 'catalog' && config && <CatalogPanel config={config} onChange={setConfig} />}
      {page === 'experiments' && <ExperimentsPanel />}
      {page === 'playground' && config && <>
        <section className="card sampling-panel">
          <form className="sampling-form" onSubmit={event => { event.preventDefault(); if (!busy) void run(config); }}>
            <label className="field"><span>延迟策略</span><select aria-label="延迟策略" value={config.strategy.name} onChange={e => chooseStrategy(e.target.value as StrategyName)}>
              {strategies.map(([id, title]) => <option key={id} value={id}>{title}</option>)}
            </select></label>
            {!measured && <NumberField label="每节点采样次数" value={config.samples} min={1} max={100} step={1} onChange={samples => update({ samples: samples! })} />}
            {(config.strategy.name === 'fixed' || config.strategy.name === 'composite') && <NumberField
              label="附加延迟 / ms" value={config.strategy.delay_ms} min={0} step="any"
              onChange={value => updateStrategy({ delay_ms: value!, steps: config.strategy.steps.map(s => s.name === 'fixed' ? { ...s, delay_ms: value! } : s) })}
            />}
            <button className="primary sampling-run" type="submit" disabled={busy}>
              <FlaskConical size={17} />{busy ? '计算中…' : measured ? '重放样本' : '运行模拟'}
            </button>
          </form>
          <div className="sampling-meta">
            <span>{measured ? 'ICMP 实测' : '合成数据'} · {config.vps.length} 个节点 · {sampleCount} 个样本</span>
            {stale && !busy && <span role="status">参数已更新，运行后查看结果</span>}
          </div>
        </section>

        <section className="card sample-results" aria-label="定位结果">
          <div className="metrics-strip sample-metrics">
            <div><span>候选面积</span><strong>{area(before?.cbg.area_estimate_km2)} <ArrowRight size={17} /> <em>{area(group?.cbg.area_estimate_km2)}</em><small>km²</small></strong></div>
            <div><span>平均附加时延</span><strong>{fmt(displayedResult?.metrics.mean_added_latency_ms)}<small>ms</small></strong></div>
          </div>
          <MapPanel config={{ ...config, vps: displayedResult?.effective_vps ?? config.vps }} before={before} after={group} running={busy} onLocation={onLocation} />
          <div className="result-bar">
            <div role="status">{busy ? '正在计算…' : group ? regionLabels[group.cbg.status] ?? group.cbg.status : '等待模拟'}</div>
            {groups.length > 1 && <label className="result-group"><span>端点</span><select aria-label="端点分组" value={group?.id ?? ''} onChange={e => setGroupId(e.target.value)}>{groups.map(g => <option key={g.id} value={g.id}>{g.id} · {g.vp_ids.length} 个节点</option>)}</select></label>}
          </div>
          {group && <details className="result-more">
            <summary>定位详情</summary>
            <div className="result-details">
              <div><span>原始面积区间 / km²</span><b>{fmt(before?.cbg.area_lower_km2, 0)} – {fmt(before?.cbg.area_upper_km2, 0)}</b></div>
              <div><span>加时延后面积区间 / km²</span><b>{fmt(group.cbg.area_lower_km2, 0)} – {fmt(group.cbg.area_upper_km2, 0)}</b></div>
              <div><span>区域包含真值端点 / 用户</span><b>{covered(group.cbg.contains_endpoint)} / {covered(group.cbg.contains_client)}</b></div>
              <div><span>WLS 真值误差 / 参考距离 · km</span><b>{fmt(group.wls.endpoint_error_km)} / {fmt(group.wls.reference_distance_km)}</b></div>
              <div><span>RTT 质心误差 / km</span><b>{fmt(group.statistical?.endpoint_error_km)}</b></div>
              <div><span>P95 附加时延 / ms</span><b>{fmt(displayedResult?.metrics.p95_added_latency_ms)}</b></div>
              <div><span>未达到目标的节点</span><b>{displayedResult?.metrics.infeasible_vps ?? 0}</b></div>
            </div>
          </details>}
        </section>

        <details className="card advanced sampling-advanced" ref={advanced}>
          <summary>高级设置 <SlidersHorizontal size={16} /></summary>
          <div className="advanced-body">
            <section className="strategy-panel card"><div className="card-heading"><h3>策略参数</h3></div>
              <div className="segmented"><button className={config.physical_mode ? 'selected' : ''} onClick={() => {
                if (config.strategy.name === 'full_override') update({ physical_mode: true, strategy: { ...config.strategy, name: 'target_profile', profile_override: true, steps: [], simulation_only: false } });
                else update({ physical_mode: true });
              }}>物理约束</button><button className={!config.physical_mode ? 'selected' : ''} onClick={() => update({ physical_mode: false })}>自由仿真</button></div>
              {config.strategy.name === 'adaptive' && <><NumberField label="最大附加延迟 / ms" value={config.strategy.delay_budget_ms ?? 50} min={0} onChange={v => updateStrategy({ delay_budget_ms: v! })} /><NumberField label="平均附加延迟预算 / ms" value={config.strategy.average_budget_ms ?? 25} min={0} onChange={v => updateStrategy({ average_budget_ms: v! })} /><NumberField label="时延代价权重 λ" value={config.strategy.latency_weight ?? .2} min={0} max={100} onChange={v => updateStrategy({ latency_weight: v! })} /><NumberField label="未知 VP 保守延迟 / ms" value={config.strategy.unknown_delay_ms ?? 0} min={0} onChange={v => updateStrategy({ unknown_delay_ms: v! })} /><label className="field"><span>优化目标</span><select aria-label="优化目标" value={config.strategy.objective ?? 'region_surrogate'} onChange={e => updateStrategy({ objective: e.target.value as Strategy['objective'] })}><option value="region_surrogate">放宽候选区域（平滑代理目标）</option><option value="target_profile">减少参考 RTT 残差</option></select></label><label className="check"><input type="checkbox" checked={config.strategy.limit_to_reference ?? false} onChange={e => updateStrategy({ limit_to_reference: e.target.checked })} />附加延迟不超过可行参考 RTT 差值</label></>}
              {(config.strategy.name === 'randomized' || config.strategy.name === 'composite') && <div className="random-fields">
                <label className="field"><span>随机分布</span><select aria-label="随机分布" value={config.strategy.distribution} onChange={e => {
                  const distribution = e.target.value as Strategy['distribution']; updateStrategy({ distribution, steps: config.strategy.steps.map(s => s.name === 'randomized' ? { ...s, distribution } : s) });
                }}><option value="uniform">Uniform</option><option value="normal">Truncated normal</option><option value="lognormal">Log-normal</option></select></label>
                <div className="two-col">{(config.strategy.distribution === 'uniform' ? ['low_ms', 'high_ms'] : config.strategy.distribution === 'normal' ? ['mean_ms', 'std_ms'] : ['log_mu', 'log_sigma']).map(key => <NumberField key={key} label={key} value={config.strategy[key as keyof Strategy] as number} min={key === 'log_mu' ? -10 : 0} onChange={v => updateStrategy({ [key]: v, steps: config.strategy.steps.map(s => s.name === 'randomized' ? { ...s, [key]: v } : s) })} />)}</div>
              </div>}
              {config.strategy.name === 'full_override' && <><NumberField label="未指定节点默认 RTT / ms" value={config.strategy.default_rtt_ms} min={0} onChange={v => updateStrategy({ default_rtt_ms: v! })} />
                <div className="button-row"><button onClick={() => profileFile.current?.click()}>导入 RTT</button><button onClick={() => download('mirage-strategy.json', JSON.stringify(config.strategy, null, 2))}>保存策略</button></div></>}
              {(config.strategy.name === 'target_profile' || config.strategy.name === 'composite') && <><label className="field"><span>目标来源</span><select aria-label="参考位置" value={config.strategy.profile_override ? 'profile' : config.strategy.target ? 'custom' : config.strategy.use_vpn_reference ? 'reference' : 'vpn'} onChange={e => {
                const target = e.target.value === 'custom' ? { ...config.vpn } : null, use_vpn_reference = e.target.value === 'reference', profile_override = e.target.value === 'profile';
                updateStrategy({ target, use_vpn_reference, profile_override, steps: config.strategy.steps.map(s => s.name === 'target_profile' ? { ...s, target, use_vpn_reference, profile_override } : s) });
              }}><option value="reference">VPN 参考 RTT（可编辑）</option><option value="vpn">按 VPN 坐标合成</option><option value="custom">自定义参考位置</option><option value="profile">逐点 RTT 目标配置</option></select></label>
                {config.strategy.profile_override && <NumberField label="未指定节点默认目标 RTT / ms" value={config.strategy.default_rtt_ms} min={0} onChange={v => updateStrategy({ default_rtt_ms: v!, steps: config.strategy.steps.map(s => s.name === 'target_profile' ? { ...s, default_rtt_ms: v! } : s) })} />}
                {config.strategy.target && !config.strategy.profile_override && <LocationEditor label="目标" location={config.strategy.target} onChange={target => updateStrategy({ target, steps: config.strategy.steps.map(s => s.name === 'target_profile' ? { ...s, target } : s) })} />}
                </>}
              <NumberField label="随机种子" value={config.seed} min={0} max={4294967295} step={1} onChange={v => update({ seed: v! })} />
              <label className="check auto"><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />参数变化后自动计算</label>
            </section>
            <RoutingPanel config={config} onChange={setConfig} collapsed />
            <details className="card advanced vp-card"><summary>探测节点 <span>{config.vps.length} 个</span></summary><div className="card-heading"><div className="spacer" /><button disabled={config.data_source === 'measured'} onClick={() => onLocation('add_vp', { lat: config.client.lat + 1, lon: config.client.lon + 1 })}><Plus size={15} />添加节点</button></div>
              <div className="table-scroll"><table><thead><tr><th>节点 / 路径</th><th>纬度</th><th>经度</th><th>原始 RTT</th><th>VPN 参考 RTT</th><th>{config.strategy.name === 'full_override' ? '覆盖 RTT' : config.strategy.profile_override ? '目标 / 达到 RTT' : '观测 RTT'}</th><th>残差 / ms</th><th>可行性</th><th /></tr></thead><tbody>{config.vps.map(vp => {
                const m = displayedResult?.measurements.find(m => m.id === vp.id);
                return <tr key={vp.id}><td><input className="vp-name" aria-label={`${vp.id} 名称`} value={vp.name} onChange={e => updateVP(vp.id, { name: e.target.value })} /><button className="path-link" onClick={() => setExpandedVP(expandedVP === vp.id ? '' : vp.id)}>{vp.route} · {vp.family} <ChevronRight size={12} /></button></td>
                  <td><input type="number" aria-label={`${vp.id} 纬度`} value={vp.lat} step=".1" onChange={e => updateVP(vp.id, { lat: +e.target.value })} /></td><td><input type="number" aria-label={`${vp.id} 经度`} value={vp.lon} step=".1" onChange={e => updateVP(vp.id, { lon: +e.target.value })} /></td>
                  <td><input type="number" aria-label={`${vp.id} 原始 RTT`} min="0" disabled={config.data_source === 'measured'} value={vp.base_rtt_ms ?? ''} placeholder={config.data_source === 'measured' ? `${vp.measured_samples_ms?.length} 个实测样本` : '自动'} onChange={e => updateVP(vp.id, { base_rtt_ms: e.target.value === '' ? null : +e.target.value })} /><small>{fmt(m?.original_rtt_ms)} ms</small></td>
                  <td><input type="number" aria-label={`${vp.id} 参考 RTT`} min="0" value={vp.reference_rtt_ms ?? ''} placeholder="自动" onChange={e => updateVP(vp.id, { reference_rtt_ms: e.target.value === '' ? null : +e.target.value })} /><small>{m?.reference_source ?? '—'}</small></td>
                  <td>{config.strategy.name === 'full_override' || config.strategy.profile_override ? <><input type="number" aria-label={`${vp.id} ${config.strategy.name === 'full_override' ? '覆盖' : '目标'} RTT`} min="0" value={config.strategy.overrides[vp.id] ?? ''} placeholder={String(config.strategy.default_rtt_ms)} onChange={e => {
                    const overrides = { ...config.strategy.overrides }; if (e.target.value === '') delete overrides[vp.id]; else overrides[vp.id] = +e.target.value; updateStrategy({ overrides, steps: config.strategy.steps.map(s => s.name === 'target_profile' ? { ...s, overrides } : s) });
                  }} />{config.strategy.profile_override && <small>达到 {fmt(m?.observed_rtt_ms)} ms</small>}</> : <b className="violet-text">{fmt(m?.observed_rtt_ms)} <small>ms</small></b>}</td>
                  <td>{fmt(m?.residual_ms)}<small>附加 +{fmt(m?.added_latency_ms)} ms</small><small>理论 {fmt(m?.theoretical_rtt_ms)} ms</small></td><td><span title={m?.reason ?? ''} className={`status-pill ${m?.physically_infeasible ? 'warning' : ''}`}>{m ? m.physically_infeasible ? '不可行' : '可行' : '—'}</span></td><td><button className="icon-button" aria-label={`删除 ${vp.id}`} disabled={config.vps.length <= 1} onClick={() => {
                    const overrides = { ...config.strategy.overrides }; delete overrides[vp.id]; update({ vps: config.vps.filter(v => v.id !== vp.id), strategy: { ...config.strategy, overrides } });
                  }}><Trash2 size={14} /></button></td></tr>;
              })}</tbody></table></div>
              {expandedVP && config.vps.find(v => v.id === expandedVP) && <div className="vp-advanced">{(() => {
                const vp = config.vps.find(v => v.id === expandedVP)!;
                return <><label className="field"><span>{vp.name} · 路径</span><select aria-label="节点路径" disabled={config.data_source === 'measured'} value={vp.route} onChange={e => {
                  const route = e.target.value as VP['route']; if (route === 'relay' && !config.relay) update({ relay: { ...config.vpn, name: '中继' }, vps: config.vps.map(v => v.id === vp.id ? { ...v, route } : v) }); else updateVP(vp.id, { route });
                }}><option value="direct">DIRECT</option><option value="vpn">VPN endpoint</option><option value="relay">Relay endpoint</option></select></label>
                  <label className="field"><span>地址族</span><select aria-label="节点地址族" disabled={config.data_source === 'measured'} value={vp.family} onChange={e => updateVP(vp.id, { family: e.target.value as VP['family'] })}><option value="ipv4">IPv4</option><option value="ipv6">IPv6</option></select></label>
                  <label className="field"><span>国家代码 · 用于分流</span><input aria-label="节点国家代码" value={vp.country ?? ''} onChange={e => updateVP(vp.id, { country: e.target.value || null })} /></label><NumberField label="节点 ASN" value={vp.asn ?? null} min={0} nullable onChange={v => updateVP(vp.id, { asn: v })} /><label className="check"><input type="checkbox" checked={vp.policy_known ?? true} onChange={e => updateVP(vp.id, { policy_known: e.target.checked })} />策略设计阶段可见此 VP</label><label className="field"><span>测量协议</span><select aria-label="节点测量协议" disabled={config.data_source === 'measured'} value={vp.measurement_protocol ?? 'icmp'} onChange={e => updateVP(vp.id, { measurement_protocol: e.target.value as VP['measurement_protocol'] })}><option value="icmp">ICMP</option><option value="tcp">TCP handshake（模拟）</option><option value="udp">UDP application（模拟）</option></select></label>
                  {(['path_stretch', 'asymmetry_ms', 'processing_ms', 'jitter_ms', 'noise_ms'] as const).map(key => <NumberField key={key} label={key} value={vp[key]} min={key === 'path_stretch' ? 1 : 0} onChange={v => updateVP(vp.id, { [key]: v! })} />)}</>;
              })()}</div>}
              <div className="table-footnote">基础 RTT 留空时按坐标合成。手填 RTT 不随坐标自动变化；低于传播下界的输入会报告为不一致。点击路径可编辑噪声与分流。</div>
            </details>
            <details className="card advanced"><summary>实验配置与模型参数 <SlidersHorizontal size={16} /></summary><div className="advanced-body"><div className="three-col"><LocationEditor label="用户" location={config.client} onChange={client => update({ client })} /><LocationEditor label="VPN" location={config.vpn} onChange={vpn => update({ vpn })} />{config.relay && <LocationEditor label="中继" location={config.relay} onChange={relay => update({ relay })} />}</div>
              <div className="four-col"><NumberField label="定位假设速度 / km/ms" value={config.propagation_km_per_ms} min={1} max={299.792458} onChange={v => update({ propagation_km_per_ms: v! })} /><NumberField label="网络合成速度 / km/ms" value={config.network_km_per_ms} min={1} max={299.792458} onChange={v => update({ network_km_per_ms: v! })} /><NumberField label="候选区细化层数" value={config.region_depth} min={1} max={7} step={1} onChange={v => update({ region_depth: v! })} />
                <label className="field"><span>测量统计量</span><select aria-label="测量统计量" value={config.measurement_statistic} onChange={e => update({ measurement_statistic: e.target.value as Config['measurement_statistic'] })}><option value="min">Minimum</option><option value="median">Median</option><option value="mean">Mean</option></select></label></div>
              <div className="button-row"><button onClick={() => configFile.current?.click()}>加载配置</button>{['json', 'yaml', 'csv'].map(format => <button key={format} onClick={() => void exportConfig(format)}>保存 {format.toUpperCase()}</button>)}<button onClick={() => profileFile.current?.click()}>加载策略</button><button onClick={() => download('mirage-strategy.json', JSON.stringify(config.strategy, null, 2))}>保存策略</button></div></div></details>
          </div>
        </details>
        {displayedResult?.optimization && <details className="card advanced">
          <summary>Adaptive 优化报告</summary>
          <div className="advanced-body">
            <p>{displayedResult.optimization.converged ? '已收敛' : '使用可行解'} · {displayedResult.optimization.iterations} 次迭代 · 平均附加 {fmt(displayedResult.optimization.mean_added_ms)} ms</p>
            <p className="muted">{displayedResult.optimization.algorithm_version} · {displayedResult.optimization.trained_ids.length} 个训练节点 · {displayedResult.optimization.unknown_ids.length} 个留出节点</p>
            <p className="muted">优化目标 {fmt(displayedResult.optimization.surrogate_before, 3)} → {fmt(displayedResult.optimization.surrogate_after, 3)} · 使用真值坐标 {displayedResult.optimization.truth_used_by_optimizer ? "是" : "否"}</p>
            <p className="muted">{displayedResult.optimization.message}</p>
          </div>
        </details>}
        {displayedResult?.warnings.filter(w => w.includes('manual base')).map(w => <p className="notice amber" key={w}>{w}</p>)}
      </>}
      {page === 'intro' && <div className="intro-page"><div className="intro-hero"><span className="badge">RESEARCH FOUNDATION</span><h2>网络身份可以更换。<br /><em>可观测信息仍需管理。</em></h2><p>VPN 和加密隧道保护一部分通信路径。端点暴露、路由差异与往返时延，仍可能提供位置线索。</p><div className="network-flow"><div><MapPin /><b>用户</b><small>真实位置</small></div><span className="flow-line" /><div><Shield /><b>VPN 出口</b><small>预期网络身份</small></div><span className="flow-line" /><div><Waypoints /><b>互联网</b><small>多点观测</small></div></div><button className="primary" onClick={() => navigate('playground')}>进入实验室 <ArrowRight size={16} /></button></div>
        <div className="intro-grid">{[['01', 'IPv4 / IPv6', '双栈分流不一致可能让一部分流量暴露不同的公网端点。'], ['02', 'DNS / WebRTC', '非预期解析路径与 ICE 候选地址可能暴露额外网络信息。'], ['03', 'Reachable endpoints', '可以直接到达的公网端点，可能被分布式探测节点测量。'], ['04', 'Timing side channels', '加密不消除往返时延。路径绕行、拥塞与处理时延同时影响定位。']].map(([n, title, text]) => <article className="card" key={n}><span>{n}</span><h3>{title}</h3><p>{text}</p></article>)}</div>
        <div className="card research-questions"><h3>四个研究问题</h3>{['现代网络中的多点 RTT 能揭示多少地理信息？', '可配置的时延混淆能在何种条件下降低定位准确率？', '只增加延迟的策略有哪些物理与统计边界？', '自适应策略能否在改善位置隐私的同时保留应用性能？'].map((q, i) => <p key={q}><b>RQ{i + 1}</b>{q}</p>)}</div>
      </div>}
      {page === 'performance' && config && <><section className="card comparison-controls"><div><p>用当前节点和采样参数比较各策略。</p></div><NumberField label="重复次数" value={repetitions} min={1} max={30} step={1} onChange={v => setRepetitions(v!)} /><button className="primary" disabled={comparisonBusy} onClick={() => void runComparison()}><FlaskConical size={16} />{comparisonBusy ? '实验运行中…' : '运行对比'}</button></section>
        {comparison ? <section className="card chart-card"><div className="card-heading"><Activity size={17} /><h3>候选面积与附加时延</h3><div className="spacer" /><select aria-label="对比纵轴" value={metric} onChange={e => setMetric(e.target.value as typeof metric)}><option value="area_km2">候选区域面积</option><option value="wls_error_km">WLS 定位误差</option></select></div><PerformanceChart comparison={comparison} metric={metric} /><div className="table-scroll"><table><thead><tr><th>策略 / 分组</th><th>模式</th><th>附加 RTT / ms</th><th>面积 / km²</th><th>WLS 误差 / km</th><th>端点包含率</th></tr></thead><tbody>{comparison.rows.map(r => <tr key={`${r.strategy}-${r.group}`}><td>{r.strategy}<small>{r.group}</small></td><td><span className={`status-pill ${r.mode === 'simulation_only' ? 'warning' : ''}`}>{r.mode === 'simulation_only' ? '■ 仅仿真' : '● delay-only'}</span></td><td>{fmt(r.added_latency_ms.mean)}</td><td>{fmt(r.area_km2.mean, 0)}<small>95% CI {fmt(r.area_km2.low, 0)} – {fmt(r.area_km2.high, 0)}</small></td><td>{fmt(r.wls_error_km.mean)}</td><td>{fmt(r.endpoint_containment_rate == null ? null : r.endpoint_containment_rate * 100)}%</td></tr>)}</tbody></table></div><p className="table-footnote">{comparison.ci_method} 数值面积误差需另外查看各策略的面积上下界。固定合成数据下置信区间可以为零。</p><button onClick={() => download('mirage-comparison.json', JSON.stringify(comparison, null, 2))}><ArrowDownToLine size={15} />保存对比 JSON</button></section> : <div className="card empty"><Activity size={38} /><p>运行对比后查看各策略的平均值与 95% 置信区间。</p></div>}
      </>}
      {page === 'roadmap' && <section className="roadmap">{[['01', 'Simulation & Evaluation', '已实现', '球面定位约束、七种策略模式、交互地图、配置与实验导出、配对重复实验。'], ['02', 'GeoIP & Live ICMP', '已实现', 'DB-IP City Lite IPv4/IPv6、本机和 SSH 真实 ping、原始失败记录与实测样本的策略预览。数据库标签不视为真实位置。'], ['03', 'Rule Engine & Proxy Integration', '仿真已实现', '五种路由模式与双栈/协议规则已实现；Mihomo / sing-box 配置解析尚待接入。'], ['04', 'VPN Tunnel & Network Enforcement', '未实现', 'VPN 隧道、入站 ICMP 捕获和真正的延迟队列。先在隔离 Linux 实验网络校验并支持可靠回滚。'], ['05', 'Adaptive Privacy Evaluation', '合成验证完成', '最大/平均预算优化、228 次配对实验与跨协议情景评估已实现；实测校准、多地点泛化和应用性能仍需验证。']].map(([n, title, state, text]) => <article className="card" key={n}><span className="roadmap-number">{n}</span><div><span className={`status-pill ${state === '已实现' ? '' : 'neutral'}`}>{state === '已实现' && <Check size={12} />}{state}</span><h3>{title}</h3><p>{text}</p></div></article>)}</section>}
      </div>
    </main>
    <input ref={configFile} className="hidden" type="file" accept=".json,.yaml,.yml,.csv" onChange={e => { void importFile(e.target.files?.[0], false); e.target.value = ''; }} />
    <input ref={profileFile} className="hidden" type="file" accept=".json,.yaml,.yml,.csv" onChange={e => { void importFile(e.target.files?.[0], true); e.target.value = ''; }} />
  </div>;
}
