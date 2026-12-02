import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import type { Config, Group, Location } from './types';
import land from './data/land.geojson?raw';

type Props = { config: Config; before?: Group; after?: Group; running: boolean;
  targetOnly?: boolean;
  onLocation: (kind: string, location: { lat: number; lon: number }) => void };

const originalRegionColor = '#18665c';
const obfuscatedRegionColor = '#65467e';

function icon(kind: string, label: string) {
  const node = document.createElement('span'); node.className = `map-node ${kind}`;
  const dot = document.createElement('i'); const text = document.createElement('b');
  text.textContent = label; node.append(dot, text);
  return L.divIcon({ className: 'node-wrapper', html: node, iconSize: [12, 12], iconAnchor: [6, 6] });
}

function circleSegments(lat: number, lon: number, radius: number) {
  const p = lat * Math.PI / 180, l = lon * Math.PI / 180, angle = radius / 6371.0088;
  const segments: L.LatLngTuple[][] = [[]];
  for (let i = 0; i <= 120; i++) {
    const bearing = i * 2 * Math.PI / 120;
    const y = Math.asin(Math.sin(p) * Math.cos(angle) + Math.cos(p) * Math.sin(angle) * Math.cos(bearing));
    const x = l + Math.atan2(Math.sin(bearing) * Math.sin(angle) * Math.cos(p), Math.cos(angle) - Math.sin(p) * Math.sin(y));
    const point: L.LatLngTuple = [y * 180 / Math.PI, ((x * 180 / Math.PI + 540) % 360) - 180];
    const current = segments[segments.length - 1];
    if (current.length && Math.abs(current[current.length - 1][1] - point[1]) > 180) segments.push([]);
    segments[segments.length - 1].push(point);
  }
  return segments;
}

export default function MapPanel({ config, before, after, running, onLocation, targetOnly = false }: Props) {
  const container = useRef<HTMLDivElement>(null), map = useRef<L.Map | null>(null), overlays = useRef<L.LayerGroup | null>(null);
  const callbacks = useRef({ onLocation, tool: 'client', canEdit: false });
  const [tool, setTool] = useState(targetOnly ? 'vpn' : 'client'), [caps, setCaps] = useState(false);
  const [editing, setEditing] = useState(false);
  const canEdit = targetOnly || editing;
  callbacks.current = { onLocation, tool, canEdit };
  useEffect(() => {
    const m = L.map(container.current!, { minZoom: 1, maxZoom: 12, zoomControl: false,
      attributionControl: true, worldCopyJump: false, maxBounds: [[-85, -210], [85, 210]] });
    m.setView([20, 113], 3); map.current = m;
    L.control.zoom({ position: 'bottomright' }).addTo(m);
    m.attributionControl.addAttribution('Natural Earth · public domain · offline map');
    L.geoJSON(JSON.parse(land), { interactive: false,
      style: { color: '#b6a894', weight: 1, fillColor: '#eae1ce', fillOpacity: 1 } }).addTo(m);
    for (let lat = -60; lat <= 60; lat += 30) L.polyline([[lat, -180], [lat, 180]], { color: '#d4dfd5', weight: 1, interactive: false }).addTo(m);
    for (let lon = -180; lon <= 180; lon += 30) L.polyline([[-85, lon], [85, lon]], { color: '#d4dfd5', weight: 1, interactive: false }).addTo(m);
    overlays.current = L.layerGroup().addTo(m);
    m.on('click', e => {
      if (!callbacks.current.canEdit) return;
      const lat = Math.max(-90, Math.min(90, e.latlng.lat));
      const lon = ((e.latlng.lng + 540) % 360) - 180;
      callbacks.current.onLocation(callbacks.current.tool, { lat, lon });
    });
    const observer = new ResizeObserver(() => m.invalidateSize()); observer.observe(container.current!);
    return () => { observer.disconnect(); m.remove(); map.current = null; overlays.current = null; };
  }, []);
  useEffect(() => {
    const group = overlays.current; if (!group) return; group.clearLayers();
    const draw = (result: Group | undefined, color: string) => {
      if (!result) return;
      for (const cell of result.cbg.cells) {
        const [a, b, c, d] = cell.bounds;
        L.rectangle([[Math.max(-85, a), b], [Math.min(85, c), d]], {
          color, weight: 0, fillColor: color, fillOpacity: cell.kind === 'inside' ? .24 : .08, interactive: false,
        }).addTo(group);
      }
      if (caps) for (const cap of result.constraints) {
        if (cap.radius_km >= Math.PI * 6371.0088) continue;
        circleSegments(cap.lat, cap.lon, cap.radius_km).forEach(points => {
          if (points.length > 1) L.polyline(points, { color, weight: 1, opacity: .35, dashArray: '5 7', interactive: false }).addTo(group);
        });
      }
      if (result.wls.estimate) {
        const { lat, lon } = result.wls.estimate;
        L.circleMarker([lat, lon], { radius: 7, color, weight: 2, fillOpacity: 0 }).bindTooltip(`WLS ${lat.toFixed(2)}, ${lon.toFixed(2)} · heuristic`).addTo(group);
      }
    };
    draw(after, obfuscatedRegionColor); draw(before, originalRegionColor);
    const marker = (location: Location, kind: string, label: string, key: string) => {
      const node = L.marker([location.lat, location.lon], { draggable: targetOnly ? key === 'vpn' : canEdit, icon: icon(kind, label) }).addTo(group);
      const tooltip = document.createElement('span'); tooltip.textContent = `${location.name} · ${location.lat.toFixed(3)}, ${location.lon.toFixed(3)}`;
      node.bindTooltip(tooltip); node.on('dragend', () => {
        const { lat, lng } = node.getLatLng(); onLocation(key, { lat, lon: ((lng + 540) % 360) - 180 });
      });
    };
    marker(config.client, 'client', config.client.name, 'client');
    marker(config.vpn, 'vpn', config.vpn.name, 'vpn');
    if (config.relay) marker(config.relay, 'relay', config.relay.name, 'relay');
    for (const vp of config.vps) {
      const target = vp.route === 'direct' ? config.client : vp.route === 'vpn' ? config.vpn : config.relay!;
      const points: L.LatLngTuple[] = [[vp.lat, vp.lon], [target.lat, target.lon]];
      // Keep paths crossing the date line from drawing through the whole map.
      if (Math.abs(vp.lon - target.lon) < 180) L.polyline(points, {
        color: vp.route === 'direct' ? originalRegionColor : obfuscatedRegionColor, weight: 1, opacity: .35,
        dashArray: '3 9', className: running ? 'ping-path' : '', interactive: false,
      }).addTo(group);
      marker(vp, 'vp', vp.name, vp.id);
    }
  }, [config, before, after, running, caps, onLocation, targetOnly, canEdit]);
  return <section className="map-card">
    <div className="map-toolbar"><span>候选范围</span>
      {!targetOnly && <button type="button" aria-pressed={editing} onClick={() => setEditing(value => !value)}>{editing ? "结束编辑" : "编辑地图"}</button>}
      {canEdit && <select aria-label="地图点击操作" value={tool} onChange={e => setTool(e.target.value)}>
        {!targetOnly && <option value="client">点击设置{config.data_source === 'measured' ? '参考' : '真实'}位置</option>}<option value="vpn">{targetOnly ? '点击设置期望位置' : '点击设置 VPN 出口'}</option>
        {!targetOnly && <><option value="add_vp" disabled={config.data_source === 'measured'}>点击添加 VP</option><option value="relay">点击设置中继</option></>}
      </select>}<label className="check"><input type="checkbox" checked={caps} onChange={e => setCaps(e.target.checked)} />距离约束</label>
      <button onClick={() => map.current?.fitBounds(L.latLngBounds(config.vps.map(v => [v.lat, v.lon] as L.LatLngTuple)).extend([config.client.lat, config.client.lon]).extend([config.vpn.lat, config.vpn.lon]), { padding: [55, 55], maxZoom: 5 })}>全景</button>
    </div>
    <div ref={container} className="map" aria-label="可交互地理实验地图" />
    <div className="map-legend"><span><i className="teal" />原始范围</span><span><i className="violet" />加时延后</span><span>○ WLS 估计</span>{canEdit && <span>拖动标记可调整位置</span>}</div>
  </section>;
}
