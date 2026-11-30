import { useEffect, useState, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, EndpointError } from "../api/client";
import { formatServiceTime, serviceClockOffset } from "../lib/time";
import { useLiveStore } from "../ws/store";
import { useWebSocket } from "../ws/useWebSocket";

export type Screen = "live" | "violations" | "system" | "voice" | "zones" | "cloud" | "simulation";

const navigation: Array<{ id: Screen; label: string; number: string }> = [
  { id: "live", label: "Live monitor", number: "01" },
  { id: "violations", label: "Violations", number: "02" },
  { id: "system", label: "System health", number: "03" },
  { id: "voice", label: "Voice", number: "04" },
  { id: "zones", label: "Zones", number: "05" },
  { id: "cloud", label: "Cloud", number: "06" },
  { id: "simulation", label: "Simulation", number: "07" },
];

export function Header({
  screen,
  onScreenChange,
}: {
  screen: Screen;
  onScreenChange: (screen: Screen) => void;
}): JSX.Element {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 2_000 });
  const camera = useQuery({ queryKey: ["camera"], queryFn: api.camera, refetchInterval: 2_000 });
  const vision = useQuery({ queryKey: ["vision"], queryFn: api.vision, refetchInterval: 2_000 });
  const light = useQuery({ queryKey: ["light"], queryFn: api.light, refetchInterval: 2_000 });
  const enrichment = useQuery({
    queryKey: ["enrichment"],
    queryFn: api.enrichment,
    refetchInterval: 2_000,
  });
  const cloud = useQuery({ queryKey: ["cloud"], queryFn: api.cloud, refetchInterval: 2_000 });
  const wsStatus = useQuery({
    queryKey: ["websocket"],
    queryFn: api.websocket,
    refetchInterval: 2_000,
  });
  const time = useQuery({ queryKey: ["time"], queryFn: api.time, refetchInterval: 2_000 });
  const connected = useLiveStore((state) => state.connected);
  const [token, setToken] = useState("");
  const [now, setNow] = useState(Date.now());

  useWebSocket(Boolean(wsStatus.data && (wsStatus.data.auth === "local_only" || token)), token);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);

  const clockLabel = time.data
    ? formatServiceTime(
        now / 1_000,
        serviceClockOffset(time.data.epoch_ms, time.dataUpdatedAt),
        time.data.timezone,
      )
    : "--:--:--";
  const offline = health.isError || health.data?.ok === false;
  const retrySeconds = Math.max(
    0,
    Math.ceil((2_000 - (now - (health.errorUpdatedAt || now))) / 1_000),
  );
  const mismatch = [
    health,
    camera,
    vision,
    light,
    enrichment,
    cloud,
    wsStatus,
    time,
  ].some((query) => query.error instanceof EndpointError && query.error.contractMismatch);
  const stale = (updatedAt: number): boolean => updatedAt > 0 && now - updatedAt > 5_000;

  return (
    <>
      <header className="topbar">
        <a className="brand" href="#live" onClick={(event) => {
          event.preventDefault();
          onScreenChange("live");
        }}>
          <span className="brand-mark" aria-hidden="true">M</span>
          <span className="brand-text">MYRISTIC <b>CONSOLE</b></span>
        </a>
        <div className="intersection-label">
          <span className="signal-dot" />
          <span>INTERSECTION 01</span>
          <span className="muted">/ CAM0</span>
        </div>
        <div className="topbar-right">
          {mismatch && <span className="contract-badge">CONTRACT MISMATCH</span>}
          {wsStatus.data?.auth === "token" && (
            <label className="token-entry">
              <span>WS TOKEN</span>
              <input
                type="password"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                autoComplete="off"
                aria-label="WebSocket token, held in memory"
                placeholder="enter token"
              />
            </label>
          )}
          <time className="clock" dateTime={time.data?.local_iso}>{clockLabel} <small>IST</small></time>
        </div>
      </header>

      <section className="health-strip" aria-label="System health">
        <HealthPill
          label="CAMERA"
          value={camera.data ? `${camera.data.fps?.toFixed(1) ?? "—"} FPS` : "—"}
          detail={camera.data?.last_frame_age_s === null || camera.data?.last_frame_age_s === undefined
            ? undefined
            : `${camera.data.last_frame_age_s.toFixed(1)}s age`}
          tone={!camera.data ? "unknown" : camera.isError || stale(camera.dataUpdatedAt) ? "warning" :
            camera.data.last_frame_age_s !== null && camera.data.last_frame_age_s !== undefined && camera.data.last_frame_age_s > 2 ? "warning" : "good"}
        />
        <HealthPill
          label="VISION"
          value={vision.data ? `${vision.data.fps.toFixed(1)} FPS` : "—"}
          detail={vision.data?.latency_ms.total?.p50 == null
            ? undefined
            : `${vision.data.latency_ms.total.p50.toFixed(0)}ms p50`}
          tone={vision.data?.running && !vision.isError && !stale(vision.dataUpdatedAt) ? "good" : "warning"}
        />
        <HealthPill
          label="SIGNAL"
          value={light.data?.state ?? "—"}
          tone={!light.data ? "unknown" : light.isError || stale(light.dataUpdatedAt) ? "warning" : light.data.state}
        />
        <HealthPill
          label="ENRICHMENT"
          value={enrichment.data?.running ? "ONLINE" : "OFFLINE"}
          tone={enrichment.data?.running && !enrichment.isError && !stale(enrichment.dataUpdatedAt) ? "good" : "warning"}
        />
        <HealthPill
          label="CLOUD"
          value={cloud.data?.online ? "ONLINE" : "OFFLINE"}
          detail={cloud.data ? `${cloud.data.backlog} backlog` : undefined}
          tone={cloud.data?.online && !cloud.isError && !stale(cloud.dataUpdatedAt) ? "good" : "warning"}
        />
        <HealthPill
          label="EVENT LINK"
          value={connected ? "CONNECTED" : "RECONNECTING"}
          detail={wsStatus.data ? `${wsStatus.data.clients} / ${wsStatus.data.max_clients} clients` : undefined}
          tone={connected && !wsStatus.isError && !stale(wsStatus.dataUpdatedAt) ? "good" : "warning"}
        />
      </section>

      {offline && (
        <div className="offline-banner" role="alert">
          <strong>BACKEND OFFLINE</strong>
          <span>REST and live updates will retry in {retrySeconds}s.</span>
          <button className="text-button" onClick={() => void health.refetch()}>Retry now</button>
        </div>
      )}

      <nav className="main-nav" aria-label="Console screens">
        {navigation.filter((item) => item.id !== "simulation" || light.data?.source === "sim").map((item) => (
          <button
            className={`nav-item ${screen === item.id ? "active" : ""}`}
            key={item.id}
            onClick={() => onScreenChange(item.id)}
            aria-current={screen === item.id ? "page" : undefined}
          >
            <span className="nav-number">{item.number}</span>
            {item.label}
          </button>
        ))}
        <span className="nav-spacer" />
        <span className="system-timezone">{time.data?.timezone ?? "Asia/Kolkata"} · LOCAL NODE</span>
      </nav>
    </>
  );
}

function HealthPill({
  label,
  value,
  detail,
  tone,
}: {
  label: string;
  value: string;
  detail?: string;
  tone: string;
}): JSX.Element {
  return (
    <div className={`health-pill tone-${tone}`} role="group" aria-label={`${label}: ${value}${detail ? `, ${detail}` : ""}`}>
      <span className="health-label">{label}</span>
      <span className="health-value">{value}</span>
      {detail && <span className="health-detail">{detail}</span>}
    </div>
  );
}
