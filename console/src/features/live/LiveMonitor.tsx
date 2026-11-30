import { useEffect, useMemo, useRef, useState, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import {
  adaptRestTrack,
  adaptViolation,
  deduplicateAnnouncements,
  pixelTrajectoryToNormalized,
  type SceneTrack,
} from "../../api/adapters";
import type { Violation } from "../../api/schemas";
import { formatServiceTime } from "../../lib/time";
import { useLiveStore } from "../../ws/store";
import { QueryError, LoadingSkeleton } from "../../components/QueryState";
import { ZoneOverlay } from "../../components/ZoneOverlay";
import { ViolationDrawer } from "../violations/ViolationDrawer";
import { languageTag, severityCode, violationType } from "../violations/presentation";

export function LiveMonitor(): JSX.Element {
  const zones = useQuery({ queryKey: ["zones"], queryFn: api.zones, refetchInterval: 5_000 });
  const violationsQuery = useQuery({
    queryKey: ["violations"],
    queryFn: api.violations,
    refetchInterval: 2_000,
  });
  const tracksQuery = useQuery({
    queryKey: ["tracks"],
    queryFn: api.tracks,
    refetchInterval: 2_000,
  });
  const light = useQuery({ queryKey: ["light"], queryFn: api.light, refetchInterval: 2_000 });
  const announcementsQuery = useQuery({
    queryKey: ["announcement-log"],
    queryFn: api.announcementLog,
    refetchInterval: 2_000,
  });
  const announcementStatus = useQuery({
    queryKey: ["announcements"],
    queryFn: api.announcements,
    refetchInterval: 2_000,
  });
  const time = useQuery({ queryKey: ["time"], queryFn: api.time, refetchInterval: 2_000 });
  const liveViolations = useLiveStore((state) => state.liveViolations);
  const wsTracks = useLiveStore((state) => state.tracks);
  const [selected, setSelected] = useState<Violation | null>(null);
  const [streamKey, setStreamKey] = useState(0);
  const [streamError, setStreamError] = useState(false);
  const [voiceEnabled, setVoiceEnabled] = useState(false);
  const [audioError, setAudioError] = useState("");
  const audioRef = useRef<HTMLAudioElement>(null);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!streamError) return;
    const timer = window.setTimeout(() => {
      setStreamKey((key) => key + 1);
      setStreamError(false);
    }, 1_500);
    return () => window.clearTimeout(timer);
  }, [streamError]);

  const scene = zones.data?.scenes[0];
  const frameSize: [number, number] = scene?.frame_size ?? [960, 540];
  const violations = useMemo(() => {
    const byId = new Map<string, Violation>();
    for (const violation of [
      ...liveViolations,
      ...(violationsQuery.data?.violations ?? []),
    ]) {
      byId.set(violation.id, {
        ...byId.get(violation.id),
        ...adaptViolation(violation),
      });
    }
    return [...byId.values()].sort((a, b) => b.ts - a.ts).slice(0, 200);
  }, [liveViolations, violationsQuery.data]);
  const tracks = useMemo<SceneTrack[]>(() => {
    if (wsTracks.length > 0) return wsTracks;
    return (tracksQuery.data?.tracks ?? []).map((track) =>
      adaptRestTrack(track, frameSize),
    );
  }, [frameSize, tracksQuery.data, wsTracks]);
  const announcements = useMemo(
    () => deduplicateAnnouncements(announcementsQuery.data?.announcements ?? []),
    [announcementsQuery.data],
  );
  const lastAnnouncement = announcements[0];
  const stateSeconds = light.data
    ? light.data.seconds_in_state + Math.max(0, (now - light.dataUpdatedAt) / 1_000)
    : null;
  const trajectory = selected?.trajectory
    ? pixelTrajectoryToNormalized(selected.trajectory, frameSize[0], frameSize[1])
    : undefined;
  const latestViolation = violations[0];
  const announcementLanguage = languageTag(lastAnnouncement?.language);
  const clockOffset = time.data ? time.data.epoch_ms - time.dataUpdatedAt : 0;
  const timeZone = time.data?.timezone ?? "Asia/Kolkata";

  const replayAnnouncement = async (): Promise<void> => {
    if (!lastAnnouncement?.clip_id || !audioRef.current) return;
    setAudioError("");
    audioRef.current.src = `/announce/clips/${encodeURIComponent(lastAnnouncement.clip_id)}.wav?play=${Date.now()}`;
    try {
      await audioRef.current.play();
    } catch {
      setAudioError("Playback blocked. Press Replay again after enabling voice.");
    }
  };

  return (
    <main className="screen live-screen">
      <div className="section-heading">
        <div>
          <div className="eyebrow">01 / OPERATIONS</div>
          <h1>Live monitor</h1>
        </div>
        <div className="live-indicator"><span /> LIVE FEED</div>
      </div>

      <div className="live-layout">
        <section className="panel scene-panel" aria-label="Live intersection camera scene">
          <div className="panel-heading">
            <div><span className="panel-index">CAM 0</span><strong>INTERSECTION SCENE</strong></div>
            <span className="panel-meta">{scene?.frame_size.join(" × ") ?? "960 × 540"} PX</span>
          </div>
          <div className="scene-frame">
            <img
              className="scene-image"
              src={`/camera/stream?reconnect=${streamKey}`}
              alt="Live camera view of the signalized intersection"
              onError={() => setStreamError(true)}
              onLoad={() => setStreamError(false)}
            />
            <ZoneOverlay scene={scene} tracks={tracks} trajectory={trajectory} />
            {streamError && <div className="scene-error">GET /camera/stream FAILED · RECONNECTING</div>}
            <div className="scene-hud scene-hud-top"><span>CAM0 / SOURCE {scene ? "ACTIVE" : "SYNCING"}</span><span>{tracks.length} TRACKS</span></div>
            <div className="scene-hud scene-hud-bottom"><span>ZONE OVERLAY ON</span><span>960 × 540 · 16:9</span></div>
          </div>
          {zones.isPending && <LoadingSkeleton rows={1} />}
          {zones.isError && <QueryError error={zones.error} retry={() => void zones.refetch()} />}
          {tracksQuery.isError && <QueryError error={tracksQuery.error} retry={() => void tracksQuery.refetch()} />}
        </section>

        <aside className="right-rail">
          <section className="panel signal-panel" aria-label="Traffic signal">
            <div className="panel-heading"><div><span className="panel-index">STATE</span><strong>SIGNAL PHASE</strong></div><span className="panel-meta">SOURCE {light.data?.source?.toUpperCase() ?? "—"}</span></div>
            <div className={`signal-state ${light.data?.state ?? "unknown"}`}>
              <div className="signal-lamp" role="img" aria-label={`Traffic light ${light.data?.state ?? "unavailable"}`}>
                <span className={`lamp red ${light.data?.state === "red" ? "on" : ""}`} />
                <span className={`lamp yellow ${light.data?.state === "yellow" ? "on" : ""}`} />
                <span className={`lamp green ${light.data?.state === "green" ? "on" : ""}`} />
              </div>
              <div><strong>{light.data?.state?.toUpperCase() ?? "WAITING"}</strong><span>TRAFFIC SIGNAL</span></div>
              <div className="signal-clock"><b>{stateSeconds === null ? "—" : stateSeconds.toFixed(0)}</b><span>SEC</span></div>
            </div>
            {light.isError && <QueryError error={light.error} retry={() => void light.refetch()} />}
          </section>

          <section className="panel feed-panel" aria-label="Recent violations">
            <div className="panel-heading">
              <div><span className="panel-index">EVENTS</span><strong>LIVE VIOLATIONS</strong></div>
              <span className="count-chip">{violations.length.toString().padStart(2, "0")}</span>
            </div>
            <div className="violation-feed">
              {violationsQuery.isPending && <LoadingSkeleton rows={3} />}
              {violations.length === 0 && !violationsQuery.isPending && <div className="empty-state">NO VIOLATIONS YET<span>Monitoring the approach lanes.</span></div>}
              {violations.slice(0, 8).map((violation, index) => (
                <button
                  className={`feed-item ${index === 0 ? "feed-new" : ""} severity-${violation.type}`}
                  key={violation.id}
                  onClick={() => setSelected(violation)}
                >
                  <span className="severity-code">{severityCode(violation.type)}</span>
                  <span className="feed-copy"><b>{violation.vehicle_class ?? "Vehicle"} · {violationType(violation.type)}</b><small>{violation.id} / {formatServiceTime(violation.ts, clockOffset, timeZone)}</small></span>
                  <span className="feed-arrow" aria-hidden="true">↗</span>
                </button>
              ))}
            </div>
            {violationsQuery.isError && <QueryError error={violationsQuery.error} retry={() => void violationsQuery.refetch()} />}
            <div className="panel-footer">{latestViolation ? `${latestViolation.id} · NEWEST EVENT` : "AWAITING FIRST EVENT"}<span>OPEN FULL LOG →</span></div>
          </section>

          <section className="panel announcement-panel" aria-label="Last voice announcement">
            <div className="panel-heading"><div><span className="panel-index">PUBLIC ADDRESS</span><strong>LAST ANNOUNCEMENT</strong></div><span className={`status-tag ${lastAnnouncement?.status === "played" ? "ok" : ""}`}>{lastAnnouncement?.status?.toUpperCase() ?? "IDLE"}</span></div>
            {lastAnnouncement ? (
              <>
                <p className="announcement-text" lang={announcementLanguage}>{lastAnnouncement.text}</p>
                <div className="announcement-meta">{lastAnnouncement.violation_id ?? "TEST ANNOUNCEMENT"} · {lastAnnouncement.language.toUpperCase()}</div>
                <div className="announcement-actions">
                  {!voiceEnabled ? (
                    <button className="button button-outline" onClick={() => setVoiceEnabled(true)}>ENABLE VOICE</button>
                  ) : (
                    <button className="button button-outline" onClick={() => void replayAnnouncement()} disabled={!lastAnnouncement.clip_id}>↻ REPLAY</button>
                  )}
                  {audioError && <span className="inline-error">{audioError}</span>}
                </div>
              </>
            ) : <div className="empty-state compact">NO ANNOUNCEMENT RECEIVED<span>Announcements will appear here.</span></div>}
            {announcementsQuery.isError && <QueryError error={announcementsQuery.error} retry={() => void announcementsQuery.refetch()} />}
            <audio ref={audioRef} hidden />
            {announcementStatus.isError && <span className="sr-only">Announcement status endpoint unavailable.</span>}
          </section>
        </aside>
      </div>

      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {latestViolation ? `New violation ${severityCode(latestViolation.type)} ${latestViolation.id}` : ""}
      </div>
      {selected && (
        <ViolationDrawer
          violation={selected}
          frameSize={frameSize}
          onClose={() => setSelected(null)}
        />
      )}
    </main>
  );
}

