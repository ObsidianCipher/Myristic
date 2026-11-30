import { useEffect, useMemo, useState, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { adaptViolation } from "../../api/adapters";
import type { Violation } from "../../api/schemas";
import { languageTag, severityCode, violationType } from "./presentation";
import { QueryError } from "../../components/QueryState";
import { VerifiedPlate } from "../../components/VerifiedPlate";

export function ViolationDrawer({
  violation: initial,
  frameSize,
  onClose,
}: {
  violation: Violation;
  frameSize: [number, number];
  onClose: () => void;
}): JSX.Element {
  const detail = useQuery({
    queryKey: ["violation", initial.id],
    queryFn: () => api.violation(initial.id),
  });
  const announcementStatus = useQuery({
    queryKey: ["announcements"],
    queryFn: api.announcements,
  });
  const [replayKey, setReplayKey] = useState<number | null>(null);
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [clipFailed, setClipFailed] = useState(false);
  const [snapshotRefresh, setSnapshotRefresh] = useState(0);
  const violation = adaptViolation(detail.data ?? initial);
  const points = useMemo(() => (violation.trajectory ?? [])
    .map(([, [x, y]]) => `${x},${y}`).join(" "), [violation.trajectory]);
  const detectionMs = violation.detected_ts === undefined
    ? null
    : Math.max(0, (violation.detected_ts - violation.ts) * 1_000);
  const violationToPlayMs = announcementStatus.data?.timings_ms.violation_to_play_ms?.p50 ?? null;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div className="drawer-backdrop" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose();
    }}>
      <section className="detail-drawer" role="dialog" aria-modal="true" aria-labelledby="detail-title">
        <header className="drawer-header">
          <div><div className="eyebrow">EVIDENCE REVIEW / {severityCode(violation.type)}</div><h2 id="detail-title">{violation.id}</h2></div>
          <button className="close-button" onClick={onClose} aria-label="Close violation details">×</button>
        </header>
        <div className="drawer-content">
          {detail.isError && <QueryError error={detail.error} retry={() => void detail.refetch()} />}
          <div className="evidence-heading"><span>CAPTURED SNAPSHOT</span><span>{violation.evidence_status ?? "PENDING"}</span></div>
          <div className="evidence-image">
            {snapshotFailed ? (
              <div className="evidence-unavailable" role="alert">
                <span>SNAPSHOT UNAVAILABLE</span>
                <code>GET /violations/{violation.id}/snapshot.jpg</code>
                <button className="text-button" onClick={() => {
                  setSnapshotFailed(false);
                  setSnapshotRefresh((value) => value + 1);
                }}>Retry snapshot</button>
              </div>
            ) : (
              <img
                src={`/violations/${encodeURIComponent(violation.id)}/snapshot.jpg?retry=${snapshotRefresh}`}
                alt={`Evidence snapshot for ${violation.id}`}
                onError={() => setSnapshotFailed(true)}
              />
            )}
            {points && (
              <svg viewBox={`0 0 ${frameSize[0]} ${frameSize[1]}`} preserveAspectRatio="none" aria-label="Vehicle trajectory">
                <polyline points={points} fill="none" stroke="#ffd166" strokeWidth="4" strokeDasharray="9 7" vectorEffect="non-scaling-stroke" />
                {violation.bbox && <rect x={violation.bbox[0]} y={violation.bbox[1]} width={violation.bbox[2] - violation.bbox[0]} height={violation.bbox[3] - violation.bbox[1]} fill="none" stroke="#56e0f2" strokeWidth="3" vectorEffect="non-scaling-stroke" />}
              </svg>
            )}
          </div>
          <button className="button button-outline replay-button" onClick={() => setReplayKey(Date.now())}>↻ REPLAY EVIDENCE CLIP</button>
          {replayKey !== null && (
            <div className="replay-frame">
              {clipFailed ? (
                <div className="evidence-unavailable" role="alert">
                  <span>REPLAY UNAVAILABLE</span>
                  <code>GET /violations/{violation.id}/clip.mjpeg</code>
                  <button className="text-button" onClick={() => {
                    setClipFailed(false);
                    setReplayKey(Date.now());
                  }}>Retry replay</button>
                </div>
              ) : (
                <img
                  src={`/violations/${encodeURIComponent(violation.id)}/clip.mjpeg?replay=${replayKey}`}
                  alt={`Finite replay clip for ${violation.id}`}
                  onError={() => setClipFailed(true)}
                />
              )}
            </div>
          )}

          <div className="detail-section">
            <div className="evidence-heading"><span>VIOLATION ATTRIBUTES</span><span className={`severity-pill severity-${violation.type}`}><b>{severityCode(violation.type)}</b> {violationType(violation.type)}</span></div>
            <div className="detail-grid">
              <DetailValue label="Vehicle class" value={violation.vehicle_class ?? "Unknown"} />
              <DetailValue label="Body colour" value={violation.body_colour ?? "Unavailable"} />
              <DetailValue label="Rider colour" value={violation.rider_colour ?? "Unavailable"} />
              <div className="detail-value"><span>Plate</span><VerifiedPlate
                status={violation.plate_status}
                text={violation.plate_text}
                reason={violation.plate_unverified_reason ?? violation.plate_reason}
              /></div>
              <DetailValue label="Announce status" value={violation.announce_status ?? "Not reported"} />
              <DetailValue label="Evidence status" value={violation.evidence_status ?? "Not reported"} />
            </div>
          </div>
          {violation.announced_text && (
            <div className="detail-section">
              <div className="evidence-heading"><span>SPOKEN WARNING</span><span>{violation.announced_lang?.toUpperCase() ?? "EN"}</span></div>
              <p className="spoken-text" lang={languageTag(violation.announced_lang)}>{violation.announced_text}</p>
            </div>
          )}
          <div className="detail-section">
            <div className="evidence-heading"><span>PIPELINE TIMINGS</span><span>STAGE LATENCY</span></div>
            <div className="timing-line">
              <Timing label="Detection" value={detectionMs} />
              <span className="timing-connector" />
              <Timing label="Violation → play p50" value={violationToPlayMs} />
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

function DetailValue({ label, value }: { label: string; value: string }): JSX.Element {
  return <div className="detail-value"><span>{label}</span><b>{value}</b></div>;
}

function Timing({ label, value, note }: { label: string; value: number | null; note?: string }): JSX.Element {
  return <div className="timing-item"><span>{label}</span><b>{value === null ? "—" : `${value.toFixed(1)} ms`}</b>{note && <small>{note}</small>}</div>;
}
