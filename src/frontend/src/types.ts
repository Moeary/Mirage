export type Location = { name: string; lat: number; lon: number; source?: 'synthetic' | 'estimated' | 'manual' | 'verified'; verified?: boolean; verification_note?: string | null };
export type VP = Location & {
  id: string; base_rtt_ms: number | null; reference_rtt_ms: number | null;
  route: 'direct' | 'vpn' | 'relay'; family: 'ipv4' | 'ipv6'; path_stretch: number;
  asymmetry_ms: number; processing_ms: number; jitter_ms: number; noise_ms: number;
  measured_samples_ms?: number[] | null; observer_ip?: string | null;
  country?: string | null; city?: string | null; asn?: number | null; data_version?: string | null;
  policy_known?: boolean; policy_location?: Location | null; measurement_protocol?: 'icmp' | 'tcp' | 'udp';
  probe_type?: 'simulation' | 'local_agent' | 'ssh_agent' | 'atlas_probe'; reference?: { source: string; rtt_ms: number; target: Location; timestamp?: string } | null;
  calibration?: { slope_ms_per_km: number; intercept_ms: number; samples: { distance_km: number; rtt_ms: number; data_source: 'synthetic' | 'measured'; ground_truth_verified: boolean; evidence: string }[]; algorithm_version: string; note: string } | null;
};
export type StrategyName = 'original' | 'fixed' | 'randomized' | 'full_override' | 'target_profile' | 'composite' | 'adaptive';
export type Strategy = {
  name: StrategyName; simulation_only: boolean; delay_ms: number;
  delay_budget_ms?: number | null;
  average_budget_ms?: number; latency_weight?: number; unknown_delay_ms?: number;
  objective?: 'region_surrogate' | 'target_profile'; max_iterations?: number;
  training_vp_ids?: string[] | null; limit_to_reference?: boolean;
  distribution: 'uniform' | 'normal' | 'lognormal'; low_ms: number; high_ms: number;
  mean_ms: number; std_ms: number; log_mu: number; log_sigma: number;
  default_rtt_ms: number; overrides: Record<string, number>;
  target: Location | null; use_vpn_reference: boolean; profile_override: boolean; steps: Strategy[];
};
export type Config = {
  schema_version: 1; title: string; data_source: 'synthetic' | 'measured'; seed: number;
  position_basis?: 'scenario_truth' | 'geoip_reference' | 'user_supplied'; measurement_provenance?: Record<string, string>;
  routing?: Routing | null;
  client: Location; vpn: Location; relay: Location | null; vps: VP[];
  strategy: Strategy; physical_mode: boolean; propagation_km_per_ms: number;
  network_km_per_ms: number; samples: number; measurement_statistic: 'min' | 'median' | 'mean'; region_depth: number;
};
export type Measurement = {
  id: string; original_rtt_ms: number; observed_rtt_ms: number; target_rtt_ms: number | null;
  residual_ms: number | null; added_latency_ms: number; physically_infeasible: boolean;
  propagation_floor_ms: number; reason: string | null;
  theoretical_rtt_ms?: number; reference_source?: string; policy_known?: boolean; protocol?: string;
};
export type Group = {
  id: string; endpoint: Location; vp_ids: string[];
  constraints: { id: string; lat: number; lon: number; radius_km: number }[];
  cbg: { status: string; area_lower_km2: number; area_upper_km2: number; area_estimate_km2: number;
    contains_endpoint: boolean | null; contains_client: boolean | null; contains_reference_endpoint?: boolean; cells: { bounds: [number, number, number, number]; kind: string }[] };
  wls: Estimator; statistical?: Estimator;
};
export type Simulation = {
  config: Config; measurements: Measurement[]; baseline: Group[]; obfuscated: Group[];
  metrics: { mean_added_latency_ms: number; p95_added_latency_ms: number; infeasible_vps: number; mean_signed_rtt_change_ms: number };
  warnings: string[];
  effective_vps?: VP[]; optimization?: Optimization | null;
};
export type Interval = { mean: number | null; low: number | null; high: number | null; n: number };
export type Comparison = { ci_method: string; rows: {
  strategy: string; group: string; mode: string; repetitions: number;
  added_latency_ms: Interval; area_km2: Interval; wls_error_km: Interval;
  area_lower_km2: number; area_upper_km2: number; endpoint_containment_rate: number | null; infeasible_vps_mean: number;
}[] };

export type Estimator = { status: string; estimate: { lat: number; lon: number } | null; endpoint_error_km: number | null; client_error_km: number | null; reference_distance_km?: number | null; error_basis?: string };
export type Routing = { mode: 'direct' | 'full_tunnel' | 'split_tunnel' | 'ipv6_leakage' | 'custom'; ipv6_enabled: boolean;
  default_action: 'direct' | 'vpn' | 'reject'; direct_countries: string[]; rules: Record<string, unknown>[];
  protected_protocols: ('icmp' | 'tcp' | 'udp')[]; dns_route: 'direct' | 'vpn' | 'unknown'; webrtc_exposure: 'unknown' | 'simulated_direct' | 'simulated_relay' };
export type Optimization = { algorithm_version: string; converged: boolean; message: string; iterations: number;
  surrogate_before: number; surrogate_after: number; mean_added_ms: number; trained_ids: string[]; unknown_ids: string[]; truth_used_by_optimizer: boolean };

