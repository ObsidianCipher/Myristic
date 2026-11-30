import { useState, type FormEvent, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { CloudViolation } from "../../api/schemas";
import { VerifiedPlate } from "../../components/VerifiedPlate";
import { QueryError } from "../../components/QueryState";

export function Cloud(): JSX.Element {
  const [apiKey, setApiKey] = useState("");
  const [submittedKey, setSubmittedKey] = useState("");
  const edge = useQuery({ queryKey: ["cloud"], queryFn: api.cloud, refetchInterval: 2_000 });
  const stats = useQuery({
    queryKey: ["cloud-stats", submittedKey],
    queryFn: () => api.cloudStats(submittedKey),
    enabled: Boolean(submittedKey),
    retry: false,
  });
  const violations = useQuery({
    queryKey: ["cloud-violations", submittedKey],
    queryFn: () => api.cloudViolations(submittedKey),
    enabled: Boolean(submittedKey),
    retry: false,
  });

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    setSubmittedKey(apiKey.trim());
  };

  return (
    <main className="screen">
      <div className="section-heading">
        <div><div className="eyebrow">06 / EDGE SYNCHRONIZATION</div><h1>Cloud view</h1></div>
        <span className={`status-tag ${edge.data?.online ? "ok" : ""}`}>EDGE {edge.data?.online ? "ONLINE" : "OFFLINE"}</span>
      </div>

      <section className="panel cloud-key-panel">
        <div className="panel-heading"><div><span className="panel-index">PRIVATE SESSION</span><strong>CLOUD API KEY</strong></div><span className="panel-meta">MEMORY ONLY · NEVER PERSISTED</span></div>
        <form className="cloud-key-form" onSubmit={submit}>
          <label htmlFor="cloud-key">API key</label>
          <input
            id="cloud-key"
            type="password"
            autoComplete="off"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            placeholder="Enter X-Api-Key to query cloud data"
          />
          <button className="button" type="submit" disabled={!apiKey.trim()}>LOAD CLOUD DATA</button>
          {submittedKey && <button className="text-button" type="button" onClick={() => {
            setApiKey("");
            setSubmittedKey("");
          }}>CLEAR KEY</button>}
        </form>
        {!submittedKey && <p className="cloud-note">The key is held in this view's memory and sent only as the X-Api-Key request header.</p>}
      </section>

      {edge.isError && <QueryError error={edge.error} retry={() => void edge.refetch()} />}
      <div className="outbox-grid cloud-outbox">
        <Counter label="Edge backlog" value={edge.data?.backlog} />
        <Counter label="Sent" value={edge.data?.sent} />
        <Counter label="Failed" value={edge.data?.failed} />
        <Counter label="Parked" value={edge.data?.parked} />
      </div>
      {edge.data?.last_error && <div className="last-error">{edge.data.last_error}</div>}

      {submittedKey && (
        <>
          <div className="metrics-grid cloud-metrics">
            <CloudMetric label="Cloud records" value={stats.data?.items} />
            <CloudMetric label="Evidence storage" value={stats.data ? formatBytes(stats.data.evidence_bytes) : undefined} />
          </div>
          <section className="panel cloud-kind-panel">
            <div className="panel-heading"><div><span className="panel-index">SYNCED DATA</span><strong>COUNTS BY KIND</strong></div></div>
            <div className="cloud-kinds">{Object.entries(stats.data?.by_kind ?? {}).map(([kind, count]) => <div key={kind}><span>{kind.replaceAll("_", " ")}</span><b>{count}</b></div>)}</div>
            {stats.isPending && <div className="empty-state compact">LOADING CLOUD STATISTICS</div>}
            {stats.isError && <QueryError error={stats.error} retry={() => void stats.refetch()} />}
          </section>
          <section className="panel cloud-violations-panel">
            <div className="panel-heading"><div><span className="panel-index">REMOTE STORE</span><strong>CLOUD VIOLATIONS</strong></div><span className="panel-meta">{violations.data?.violations.length ?? 0} / 100</span></div>
            {violations.isPending && <div className="empty-state compact">LOADING CLOUD VIOLATIONS</div>}
            {violations.isError && <QueryError error={violations.error} retry={() => void violations.refetch()} />}
            {violations.data && violations.data.violations.length === 0 && <div className="empty-state">NO CLOUD VIOLATIONS<span>The remote store has no records yet.</span></div>}
            <div className="cloud-record-list">
              {violations.data?.violations.map((item) => <CloudRecord key={item.id} item={item} />)}
            </div>
          </section>
        </>
      )}
    </main>
  );
}

function CloudRecord({ item }: { item: CloudViolation }): JSX.Element {
  const status = stringField(item.payload, "plate_status");
  return (
    <article className="cloud-record">
      <code>{item.id}</code>
      <span>{stringField(item.payload, "type") ?? stringField(item.payload, "kind") ?? "Violation"}</span>
      <span>{stringField(item.payload, "vehicle_class") ?? "Vehicle unavailable"}</span>
      <VerifiedPlate
        status={status}
        text={status === "verified" ? stringField(item.payload, "plate_text") : null}
      />
      <span>{stringField(item.payload, "evidence_status") ?? "Evidence unavailable"}</span>
    </article>
  );
}

function stringField(payload: Record<string, unknown>, key: string): string | null {
  const value = payload[key];
  return typeof value === "string" ? value : null;
}

function CloudMetric({ label, value }: { label: string; value: number | string | undefined }): JSX.Element {
  return <article className="panel metric-card cloud-metric"><span className="metric-title">{label}</span><strong className="metric-number">{value ?? "—"}</strong></article>;
}

function Counter({ label, value }: { label: string; value: number | undefined }): JSX.Element {
  return <div className="counter"><b>{value ?? "—"}</b><span>{label}</span></div>;
}

function formatBytes(bytes: number): string {
  if (bytes < 1_000_000) return `${(bytes / 1_000).toFixed(1)} KB`;
  return `${(bytes / 1_000_000).toFixed(2)} MB`;
}
