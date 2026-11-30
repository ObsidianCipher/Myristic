import { useMemo, useRef, useState, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { deduplicateAnnouncements } from "../../api/adapters";
import { formatServiceTime } from "../../lib/time";
import { QueryError, LoadingSkeleton } from "../../components/QueryState";
import { useLiveStore } from "../../ws/store";
import { AnnouncementTestPanel } from "./AnnouncementTestPanel";

export function Voice(): JSX.Element {
  const log = useQuery({ queryKey: ["announcement-log"], queryFn: api.announcementLog, refetchInterval: 2_000 });
  const status = useQuery({ queryKey: ["announcements"], queryFn: api.announcements, refetchInterval: 2_000 });
  const zones = useQuery({ queryKey: ["zones"], queryFn: api.zones, refetchInterval: 5_000 });
  const time = useQuery({ queryKey: ["time"], queryFn: api.time, refetchInterval: 2_000 });
  const liveAnnouncements = useLiveStore((state) => state.announcements);
  const announcements = useMemo(
    () => deduplicateAnnouncements([...(log.data?.announcements ?? []), ...liveAnnouncements]).slice(0, 500),
    [log.data, liveAnnouncements],
  );
  const [voiceEnabled, setVoiceEnabled] = useState(false);
  const [audioFailure, setAudioFailure] = useState("");
  const audio = useRef<HTMLAudioElement>(null);

  const play = async (clipId: string | null | undefined): Promise<void> => {
    if (!clipId || !audio.current) return;
    setAudioFailure("");
    audio.current.src = `/announce/clips/${encodeURIComponent(clipId)}.wav?play=${Date.now()}`;
    try {
      await audio.current.play();
    } catch {
      setAudioFailure(`GET /announce/clips/${clipId}.wav · playback unavailable`);
    }
  };

  const offset = time.data ? time.data.epoch_ms - time.dataUpdatedAt : 0;
  const timezone = time.data?.timezone ?? "Asia/Kolkata";

  return (
    <main className="screen">
      <div className="section-heading">
        <div><div className="eyebrow">04 / PUBLIC ADDRESS</div><h1>Voice announcements</h1></div>
        <div className="voice-gate">
          <span className={`voice-enabled-dot ${voiceEnabled ? "enabled" : ""}`} />
          {voiceEnabled ? "VOICE ENABLED" : "AUDIO BLOCKED UNTIL ENABLED"}
          {!voiceEnabled && <button className="button button-outline" onClick={() => setVoiceEnabled(true)}>ENABLE VOICE</button>}
        </div>
      </div>

      <div className="voice-layout">
        <section className="panel voice-log">
          <div className="panel-heading"><div><span className="panel-index">EVENT LOG</span><strong>ANNOUNCEMENT HISTORY</strong></div><span className="panel-meta">{announcements.length} UNIQUE · MAX 500</span></div>
          {log.isPending ? <LoadingSkeleton rows={5} /> : (
            <div className="announcement-list">
              {announcements.map((item) => (
                <article className="announcement-row" key={item.announcement_id}>
                  <div className="announcement-row-meta">
                    <span className={`status-tag ${item.status === "played" ? "ok" : ""}`}>{item.status.toUpperCase()}</span>
                    <code>{item.announcement_id}</code>
                    <span>{formatServiceTime(item.queued_ts, offset, timezone)}</span>
                  </div>
                  <p className="announcement-text" lang={languageTag(item.language)}>{item.text}</p>
                  <div className="announcement-row-footer">
                    <span>{item.violation_id ?? "OPERATOR TEST"} · {item.language.toUpperCase()} · {item.output ?? "browser"}</span>
                    {voiceEnabled
                      ? <button className="text-button" disabled={!item.clip_id} onClick={() => void play(item.clip_id)}>↻ REPLAY</button>
                      : <span className="muted">Enable voice to play</span>}
                  </div>
                </article>
              ))}
              {announcements.length === 0 && <div className="empty-state">NO ANNOUNCEMENTS YET<span>Verified violations and operator tests will appear here.</span></div>}
            </div>
          )}
          {log.isError && <QueryError error={log.error} retry={() => void log.refetch()} />}
          {status.isError && <QueryError error={status.error} retry={() => void status.refetch()} />}
          <div className="voice-stats"><span>QUEUED <b>{status.data?.counts.queued ?? "—"}</b></span><span>PLAYED <b>{status.data?.counts.played ?? "—"}</b></span><span>DROPPED <b>{status.data?.counts.dropped ?? "—"}</b></span><span>TTS FALLBACKS <b>{status.data?.counts.tts_fallbacks ?? "—"}</b></span></div>
          {audioFailure && <div className="query-error" role="alert">{audioFailure}</div>}
        </section>
        <div className="voice-side">
          <AnnouncementTestPanel scene={zones.data?.scenes[0]} />
          {zones.isError && <QueryError error={zones.error} retry={() => void zones.refetch()} />}
          <section className="panel voice-guidance">
            <div className="panel-heading"><div><span className="panel-index">AUDIO OUTPUT</span><strong>PLAYBACK GATE</strong></div></div>
            <p>Browsers block audio until you enable it with a user gesture. Clips are fetched only when Replay is pressed; queued warnings do not autoplay.</p>
            <audio ref={audio} hidden />
          </section>
        </div>
      </div>
    </main>
  );
}

function languageTag(language: string): string {
  if (language === "hi") return "hi";
  if (language === "ta") return "ta";
  return "en";
}
