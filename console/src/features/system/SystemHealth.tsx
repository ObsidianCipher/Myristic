import { useEffect, useState, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { QueryError, LoadingSkeleton } from "../../components/QueryState";

const visibleInterval = (): number | false =>
  document.visibilityState === "visible" ? 2_000 : false;

export function SystemHealth(): JSX.Element {
  const vision = useQuery({ queryKey: ["vision"], queryFn: api.vision, refetchInterval: visibleInterval });
  const violations = useQuery({ queryKey: ["violation-status"], queryFn: api.violationStatus, refetchInterval: visibleInterval });
  const enrichment = useQuery({ queryKey: ["enrichment"], queryFn: api.enrichment, refetchInterval: visibleInterval });
  const announcements = useQuery({ queryKey: ["announcements"], queryFn: api.announcements, refetchInterval: visibleInterval });
  const cloud = useQuery({ queryKey: ["cloud"], queryFn: api.cloud, refetchInterval: visibleInterval });
  const events = useQuery({ queryKey: ["events"], queryFn: api.events, refetchInterval: visibleInterval });
  const websocket = useQuery({ queryKey: ["websocket"], queryFn: api.websocket, refetchInterval: visibleInterval });

  const detection = violations.data?.detection_latency_ms;
  const totalVision = vision.data?.latency_ms.total;
  const play = announcements.data?.timings_ms.violation_to_play_ms;
  const enrichLatency = enrichment.data?.latency_ms;
  const errors = [vision, violations, enrichment, announcements, cloud, events, websocket]
    .filter((query) => query.isError);
  const waterfall = [
    { label: "CAPTURE", value: 0 },
    { label: "VISION", value: totalVision?.p50 ?? 0 },
    { label: "DETECTION", value: detection?.p50 ?? 0 },
    { label: "ENRICHMENT", value: enrichLatency?.p50 ?? 0 },
    { label: "ANNOUNCEMENT", value: play?.p50 ?? 0 },
  ];
  const maximum = Math.max(1, ...waterfall.map((stage) => stage.value));

  return (
    <main className="screen">
      <div className="section-heading">
        <div><div className="eyebrow">03 / TELEMETRY</div><h1>System health</h1></div>
        <span className="polling-badge"><i /> REFRESH 2 SEC · PAUSES WHEN HIDDEN</span>
      </div>
      {vision.isPending && <LoadingSkeleton rows={3} />}
      <div className="metrics-grid">
        <MetricCard title="Vision latency" value={totalVision?.p50} suffix="ms" p95={totalVision?.p95} />
        <MetricCard title="Detection latency" value={detection?.p50} suffix="ms" p95={detection?.p95} />
        <MetricCard title="Violation → play" value={play?.p50} suffix="ms" p95={play?.p95} />
        <MetricCard title="Enrichment latency" value={enrichLatency?.p50} suffix="ms" p95={enrichLatency?.p95} />
      </div>

      <div className="system-grid">
        <section className="panel system-panel">
          <div className="panel-heading"><div><span className="panel-index">PIPELINE</span><strong>STAGE LATENCY WATERFALL</strong></div><span className="panel-meta">P50 · MS</span></div>
          <div className="waterfall">
            {waterfall.map((stage, index) => (
              <div className="waterfall-stage" key={stage.label}>
                <div className="waterfall-value">{stage.value ? `${stage.value.toFixed(1)} ms` : "—"}</div>
                <div className="waterfall-track"><span style={{ width: `${stage.value === 0 ? 2 : Math.max(5, stage.value / maximum * 100)}%` }} /></div>
                <span className="waterfall-label">{stage.label}</span>
                {index < waterfall.length - 1 && <span className="waterfall-arrow" aria-hidden="true">→</span>}
              </div>
            ))}
          </div>
          <div className="pipeline-caption">Capture → vision → violation → enrichment → announcement · stage percentiles are reported by separate backend services.</div>
        </section>

        <section className="panel system-panel">
          <div className="panel-heading"><div><span className="panel-index">ENRICHMENT</span><strong>PLATE VERIFICATION</strong></div><span className="status-tag">{enrichment.data?.running ? "RUNNING" : "STOPPED"}</span></div>
          <div className="plate-count-grid">
            <div><strong>{enrichment.data?.counts.plate_verified ?? 0}</strong><span>VERIFIED</span></div>
            <div><strong>{enrichment.data?.counts.plate_unverified ?? 0}</strong><span>NOT VERIFIED</span></div>
            <div><strong>{enrichment.data?.counts.body_colour_known ?? 0}</strong><span>COLOUR KNOWN</span></div>
          </div>
          <h3 className="subheading">UNVERIFIED REASONS</h3>
          {Object.entries(enrichment.data?.plate_unverified_reasons ?? {}).length === 0
            ? <div className="muted-row">No unverified plates reported.</div>
            : Object.entries(enrichment.data?.plate_unverified_reasons ?? {}).map(([reason, count]) => <div className="reason-row" key={reason}><span>{reason.replaceAll("_", " ")}</span><b>{count}</b></div>)}
        </section>

        <section className="panel system-panel">
          <div className="panel-heading"><div><span className="panel-index">VISION INPUT</span><strong>QUEUE PRESSURE</strong></div><span className="panel-meta">FRAMES</span></div>
          <div className="queue-stats">
            <div className="queue-stat"><span>Queue drops</span><b>{vision.data?.queue_drops ?? 0}</b><small title="Drops happen when the bounded processing queue is overloaded.">OVERLOAD <span aria-hidden="true">ⓘ</span></small></div>
            <div className="queue-stat"><span>Frames skipped</span><b>{vision.data?.frames_skipped ?? 0}</b><small title="Skipped frames are intentional decimation to meet configured processing rate.">NORMAL DECIMATION <span aria-hidden="true">ⓘ</span></small></div>
          </div>
          <div className="queue-size"><span>Current queue depth</span><b>{vision.data?.queue_size ?? 0}</b></div>
        </section>

        <section className="panel system-panel">
          <div className="panel-heading"><div><span className="panel-index">EDGE → CLOUD</span><strong>OUTBOX</strong></div><span className={`status-tag ${cloud.data?.online ? "ok" : ""}`}>{cloud.data?.online ? "ONLINE" : "OFFLINE"}</span></div>
          <div className="outbox-grid">
            <Counter label="Backlog" value={cloud.data?.backlog} tone="warning" />
            <Counter label="Sent" value={cloud.data?.sent} />
            <Counter label="Failed" value={cloud.data?.failed} tone="danger" />
            <Counter label="Parked" value={cloud.data?.parked} tone="warning" />
          </div>
          {cloud.data?.last_error && <div className="last-error">{cloud.data.last_error}</div>}
        </section>

        <section className="panel system-panel">
          <div className="panel-heading"><div><span className="panel-index">EVENT TRANSPORT</span><strong>BUS + WEBSOCKET</strong></div><span className={`status-tag ${events.data?.running ? "ok" : ""}`}>{events.data?.running ? "RUNNING" : "STOPPED"}</span></div>
          <div className="transport-grid">
            <Counter label="Published" value={events.data?.published} />
            <Counter label="History" value={events.data?.history} />
            <Counter label="Subscribers" value={events.data?.subscribers} />
            <Counter label="WS clients" value={websocket.data?.clients} />
          </div>
          <div className="muted-row">WebSocket capacity {websocket.data?.clients ?? 0} / {websocket.data?.max_clients ?? "—"}</div>
        </section>

        <section className="panel system-panel">
          <div className="panel-heading"><div><span className="panel-index">RECENT TELEMETRY</span><strong>LATENCY TREND</strong></div><span className="panel-meta">LAST 60 POLLS</span></div>
          <div className="sparkline-grid">
            <Sparkline label="Vision total · p50" value={totalVision?.p50 ?? null} />
            <Sparkline label="Detection · p50" value={detection?.p50 ?? null} />
            <Sparkline label="Enrichment · p50" value={enrichLatency?.p50 ?? null} />
            <Sparkline label="Violation → play · p50" value={play?.p50 ?? null} />
          </div>
        </section>
      </div>
      {errors.map((query, index) => query.error instanceof Error && <QueryError key={index} error={query.error} retry={() => void query.refetch()} />)}
    </main>
  );
}

function MetricCard({
  title,
  value,
  suffix,
  p95,
}: {
  title: string;
  value: number | null | undefined;
  suffix: string;
  p95: number | null | undefined;
}): JSX.Element {
  return (
    <article className="panel metric-card">
      <span className="metric-title">{title}</span>
      <strong className="metric-number">{value == null ? "—" : value.toFixed(1)}<small>{value == null ? "" : ` ${suffix}`}</small></strong>
      <span className="metric-p95">P95 <b>{p95 == null ? "—" : `${p95.toFixed(1)} ${suffix}`}</b></span>
      <Sparkline label={`${title} sparkline`} value={value ?? null} compact />
    </article>
  );
}

function Sparkline({
  label,
  value,
  compact = false,
}: {
  label: string;
  value: number | null;
  compact?: boolean;
}): JSX.Element {
  const [values, setValues] = useState<number[]>([]);
  useEffect(() => {
    if (value === null || !Number.isFinite(value)) return;
    setValues((current) => [...current, value].slice(-60));
  }, [value]);

  const points = values.map((item, index) => {
    const min = Math.min(...values);
    const span = Math.max(1, Math.max(...values) - min);
    const x = values.length < 2 ? 0 : (index / (values.length - 1)) * 100;
    const y = 30 - ((item - min) / span) * 26;
    return `${x},${y}`;
  }).join(" ");
  return (
    <div className={`sparkline ${compact ? "compact" : ""}`} role="group" aria-label={label}>
      {!compact && <span>{label}</span>}
      <svg viewBox="0 0 100 32" role="img" aria-label={`${label}, ${values.length} samples`}>
        <polyline points={points} fill="none" stroke="#56e0f2" strokeWidth="2" vectorEffect="non-scaling-stroke" />
      </svg>
    </div>
  );
}

function Counter({
  label,
  value,
  tone,
}: {
  label: string;
  value: number | undefined;
  tone?: string;
}): JSX.Element {
  return <div className={`counter tone-${tone ?? "normal"}`}><b>{value ?? "—"}</b><span>{label}</span></div>;
}
