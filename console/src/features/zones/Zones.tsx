import { useEffect, useMemo, useRef, useState, type JSX, type PointerEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { adaptRestTrack, type SceneTrack } from "../../api/adapters";
import { sceneSchema, type Scene } from "../../api/schemas";
import { QueryError, LoadingSkeleton } from "../../components/QueryState";
import { ZoneOverlay } from "../../components/ZoneOverlay";
import { useLiveStore } from "../../ws/store";

type Zone = Scene["zones"][number];
type DragPoint = { zoneIndex: number; pointIndex: number; before: Scene };

export function Zones(): JSX.Element {
  const queryClient = useQueryClient();
  const zonesQuery = useQuery({ queryKey: ["zones"], queryFn: api.zones, refetchInterval: 5_000 });
  const tracksQuery = useQuery({ queryKey: ["tracks"], queryFn: api.tracks, refetchInterval: 2_000 });
  const liveTracks = useLiveStore((state) => state.tracks);
  const original = zonesQuery.data?.scenes[0];
  const [draft, setDraft] = useState<Scene | null>(null);
  const [editing, setEditing] = useState(false);
  const [selectedZone, setSelectedZone] = useState("");
  const [streamKey, setStreamKey] = useState(0);
  const [streamError, setStreamError] = useState(false);
  const undoHistory = useRef<Scene[]>([]);

  const working = draft ?? original;
  const tracks = useMemo<SceneTrack[]>(() => {
    if (liveTracks.length > 0) return liveTracks;
    return (tracksQuery.data?.tracks ?? []).map((track) =>
      adaptRestTrack(track, working?.frame_size ?? [960, 540]),
    );
  }, [liveTracks, tracksQuery.data, working?.frame_size]);
  const hasChanges = Boolean(original && draft && JSON.stringify(original) !== JSON.stringify(draft));
  const errors = draft ? validateScene(draft) : [];

  const save = useMutation({
    mutationFn: (scene: Scene) => api.saveScene(scene),
    onSuccess: async (saved) => {
      setDraft(null);
      setEditing(false);
      undoHistory.current = [];
      await queryClient.invalidateQueries({ queryKey: ["zones"] });
      setSelectedZone(saved.zones[0]?.id ?? "");
    },
  });

  const beginEditing = (): void => {
    if (!original) return;
    setDraft(structuredClone(original));
    setSelectedZone(original.zones[0]?.id ?? "");
    undoHistory.current = [];
    setEditing(true);
  };

  const remember = (scene: Scene): void => {
    undoHistory.current.push(structuredClone(scene));
    if (undoHistory.current.length > 100) undoHistory.current.shift();
  };

  const undo = (): void => {
    const previous = undoHistory.current.pop();
    if (previous) {
      setDraft(previous);
    }
  };

  const updatePoint = (zoneIndex: number, pointIndex: number, x: number, y: number): void => {
    setDraft((current) => {
      if (!current) return current;
      const next = structuredClone(current);
      const zone = next.zones[zoneIndex];
      if (!zone) return current;
      zone.points[pointIndex] = [x, y];
      return next;
    });
  };

  const addPoint = (zoneId: string, x: number, y: number): void => {
    setDraft((current) => {
      if (!current) return current;
      const next = structuredClone(current);
      const zone = next.zones.find((item) => item.id === zoneId);
      if (!zone) return current;
      remember(current);
      zone.points.push([x, y]);
      return next;
    });
  };

  const editCoordinate = (zoneId: string, pointIndex: number, axis: 0 | 1, value: number): void => {
    setDraft((current) => {
      if (!current || !Number.isFinite(value)) return current;
      const next = structuredClone(current);
      const zone = next.zones.find((item) => item.id === zoneId);
      const point = zone?.points[pointIndex];
      if (!zone || !point) return current;
      remember(current);
      zone.points[pointIndex] = axis === 0 ? [value, point[1]] : [point[0], value];
      return next;
    });
  };

  const submit = (): void => {
    if (!draft || !original) return;
    const validation = validateScene(draft);
    if (draft.camera_id !== original.camera_id) validation.push("camera_id must match the fetched scene.");
    if (validation.length === 0) save.mutate(draft);
  };

  const selected = working?.zones.find((zone) => zone.id === selectedZone) ?? working?.zones[0];
  const diff = original && draft ? sceneDiff(original, draft) : [];

  if (zonesQuery.isPending) return <main className="screen"><LoadingSkeleton rows={5} /></main>;
  if (zonesQuery.isError) return <main className="screen"><QueryError error={zonesQuery.error} retry={() => void zonesQuery.refetch()} /></main>;
  if (!original) {
    return (
      <main className="screen">
        <div className="section-heading">
          <div><div className="eyebrow">05 / INTERSECTION GEOMETRY</div><h1>Zones</h1></div>
        </div>
        <section className="panel">
          <div className="empty-state">NO ZONE SCENES CONFIGURED<span>GET /zones returned no camera scenes.</span></div>
        </section>
      </main>
    );
  }

  return (
    <main className="screen">
      <div className="section-heading">
        <div><div className="eyebrow">05 / INTERSECTION GEOMETRY</div><h1>Zones</h1></div>
        {editing ? (
          <div className="zone-actions">
            <button className="button button-outline" onClick={undo} disabled={undoHistory.current.length === 0}>↶ UNDO</button>
            <button className="button button-outline" onClick={() => {
              setEditing(false);
              setDraft(null);
            }}>CANCEL</button>
            <button className="button" onClick={submit} disabled={!hasChanges || errors.length > 0 || save.isPending}>{save.isPending ? "SAVING…" : "SAVE ZONES"}</button>
          </div>
        ) : <button className="button button-outline" onClick={beginEditing} disabled={!original}>EDIT ZONES</button>}
      </div>

      <section className="panel zones-panel">
        <div className="panel-heading"><div><span className="panel-index">{working?.camera_id ?? "CAM0"}</span><strong>{editing ? "ZONE EDITOR" : "READ-ONLY OVERLAY"}</strong></div><span className="panel-meta">{working?.frame_size.join(" × ") ?? "—"} PX · NORMALIZED COORDINATES</span></div>
        <div className="zone-scene">
          <img
            src={`/camera/stream?zone=${streamKey}`}
            alt="Intersection scene with configured zones"
            onError={() => {
              setStreamError(true);
              window.setTimeout(() => {
                setStreamKey((key) => key + 1);
                setStreamError(false);
              }, 1_500);
            }}
            onLoad={() => setStreamError(false)}
          />
          {working && (editing ? (
            <ZoneEditorCanvas
              scene={working}
              selectedZone={selected?.id ?? ""}
              onSelect={setSelectedZone}
              onBeginDrag={() => remember(working)}
              onMove={updatePoint}
              onAdd={(x, y) => addPoint(selected?.id ?? "", x, y)}
            />
          ) : <ZoneOverlay scene={working} tracks={tracks} />)}
          {streamError && <div className="scene-error">GET /camera/stream FAILED · RETRYING</div>}
        </div>
        {tracksQuery.isError && <QueryError error={tracksQuery.error} retry={() => void tracksQuery.refetch()} />}
        {working && (
          <div className="zone-workspace">
            <div className="zone-list">
              <div className="evidence-heading"><span>CONFIGURED ZONES</span><span>{working.zones.length}</span></div>
              {working.zones.map((zone) => (
                <button className={`zone-list-item ${selected?.id === zone.id ? "selected" : ""}`} key={zone.id} onClick={() => setSelectedZone(zone.id)}>
                  <i className={`zone-marker zone-${zone.kind}`} />
                  <span><b>{zone.name ?? zone.id}</b><small>{zone.kind.replaceAll("_", " ").toUpperCase()} · {zone.points.length} POINTS</small></span>
                  {selected?.id === zone.id && <span className="zone-selected">SELECTED</span>}
                </button>
              ))}
            </div>
            {editing && selected && draft && (
              <div className="zone-point-editor">
                <div className="evidence-heading"><span>POINTS · {selected.name ?? selected.id}</span><span>0..1 NORMALIZED</span></div>
                <div className="point-table">
                  {selected.points.map(([x, y], index) => (
                    <div className="point-row" key={`${selected.id}-${index}`}>
                      <span>{String(index + 1).padStart(2, "0")}</span>
                      <label>X<input type="number" min="0" max="1" step="0.001" value={x} onChange={(event) => editCoordinate(selected.id, index, 0, event.currentTarget.valueAsNumber)} /></label>
                      <label>Y<input type="number" min="0" max="1" step="0.001" value={y} onChange={(event) => editCoordinate(selected.id, index, 1, event.currentTarget.valueAsNumber)} /></label>
                    </div>
                  ))}
                </div>
                <p className="editor-help">Drag a vertex on the scene to move it. Click the scene to add a point to the selected zone. Use Tab and the coordinate fields for keyboard editing.</p>
              </div>
            )}
          </div>
        )}
        {editing && (
          <div className="zone-save-review">
            <div className="evidence-heading"><span>SAVE REVIEW / DIFF</span><span>{diff.length} CHANGES</span></div>
            {diff.length ? <ul>{diff.map((line) => <li key={line}>{line}</li>)}</ul> : <p>No changes to save.</p>}
            {errors.length > 0 && <ul className="validation-errors" role="alert">{errors.map((error) => <li key={error}>{error}</li>)}</ul>}
            {save.isError && <QueryError error={save.error} retry={submit} />}
          </div>
        )}
      </section>
    </main>
  );
}

function ZoneEditorCanvas({
  scene,
  selectedZone,
  onSelect,
  onBeginDrag,
  onMove,
  onAdd,
}: {
  scene: Scene;
  selectedZone: string;
  onSelect: (id: string) => void;
  onBeginDrag: () => void;
  onMove: (zoneIndex: number, pointIndex: number, x: number, y: number) => void;
  onAdd: (x: number, y: number) => void;
}): JSX.Element {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const drag = useRef<DragPoint | null>(null);

  const normalizedPointer = (event: PointerEvent<HTMLCanvasElement>): [number, number] => {
    const bounds = event.currentTarget.getBoundingClientRect();
    return [
      Math.min(1, Math.max(0, (event.clientX - bounds.left) / bounds.width)),
      Math.min(1, Math.max(0, (event.clientY - bounds.top) / bounds.height)),
    ];
  };

  const onPointerDown = (event: PointerEvent<HTMLCanvasElement>): void => {
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width;
    const y = (event.clientY - bounds.top) / bounds.height;
    let nearestZoneIndex = -1;
    let nearestPointIndex = -1;
    let nearestDistance = 16;
    scene.zones.forEach((zone, zoneIndex) => zone.points.forEach(([px, py], pointIndex) => {
      const distance = Math.hypot((px - x) * bounds.width, (py - y) * bounds.height);
      if (distance <= nearestDistance) {
        nearestZoneIndex = zoneIndex;
        nearestPointIndex = pointIndex;
        nearestDistance = distance;
      }
    }));
    if (nearestZoneIndex >= 0) {
      const zone = scene.zones[nearestZoneIndex];
      if (!zone) return;
      onSelect(zone.id);
      onBeginDrag();
      drag.current = {
        zoneIndex: nearestZoneIndex,
        pointIndex: nearestPointIndex,
        before: structuredClone(scene),
      };
      event.currentTarget.setPointerCapture(event.pointerId);
      return;
    }
    if (selectedZone) {
      const [nextX, nextY] = normalizedPointer(event);
      onAdd(nextX, nextY);
    }
  };

  const onPointerMove = (event: PointerEvent<HTMLCanvasElement>): void => {
    const point = drag.current;
    if (!point) return;
    const [x, y] = normalizedPointer(event);
    onMove(point.zoneIndex, point.pointIndex, x, y);
  };

  const draw = (): void => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;
    const bounds = canvas.getBoundingClientRect();
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, bounds.width, bounds.height);
    const colors: Record<Zone["kind"], string> = {
      stop_line: "#ff5868",
      zebra: "#e5e9f2",
      signal_roi: "#ffd166",
      junction: "#d785ff",
    };
    scene.zones.forEach((zone) => {
      const points = zone.points.map(([x, y]) => [x * bounds.width, y * bounds.height] as const);
      const color = colors[zone.kind];
      context.beginPath();
      points.forEach(([x, y], index) => index === 0 ? context.moveTo(x, y) : context.lineTo(x, y));
      if (zone.kind !== "stop_line") context.closePath();
      context.strokeStyle = color;
      context.lineWidth = zone.id === selectedZone ? 3 : 1.5;
      context.setLineDash(zone.kind === "junction" ? [7, 5] : []);
      context.stroke();
      context.setLineDash([]);
      points.forEach(([x, y], index) => {
        context.beginPath();
        context.arc(x, y, zone.id === selectedZone ? 7 : 5, 0, Math.PI * 2);
        context.fillStyle = zone.id === selectedZone ? color : "#071017";
        context.fill();
        context.strokeStyle = color;
        context.stroke();
        context.fillStyle = "#071017";
        context.font = "600 9px ui-monospace, monospace";
        context.fillText(String(index + 1), x + 8, y - 6);
      });
    });
  };

  useEffect(() => {
    const observer = new ResizeObserver(draw);
    const canvas = canvasRef.current;
    if (canvas) observer.observe(canvas);
    draw();
    return () => observer.disconnect();
  }, [scene, selectedZone]);

  return (
    <canvas
      className="scene-overlay zone-editor-canvas"
      ref={canvasRef}
      role="group"
      aria-label="Editable normalized zone points. Drag vertices or click to add a point."
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={() => { drag.current = null; }}
      onPointerCancel={() => { drag.current = null; }}
    />
  );
}

function validateScene(scene: Scene): string[] {
  const errors: string[] = [];
  const parsed = sceneSchema.safeParse(scene);
  if (!parsed.success) errors.push("Scene does not match the zones API contract.");
  for (const zone of scene.zones) {
    const minimum = zone.kind === "stop_line" ? 2 : 3;
    if ((zone.kind === "stop_line" && zone.points.length !== 2) ||
      (zone.kind !== "stop_line" && zone.points.length < minimum)) {
      errors.push(`${zone.name ?? zone.id} needs ${zone.kind === "stop_line" ? "exactly 2" : "at least 3"} points.`);
    }
    if (zone.points.some(([x, y]) => !Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > 1 || y < 0 || y > 1)) {
      errors.push(`${zone.name ?? zone.id} points must stay within the normalized 0..1 frame.`);
    }
  }
  return [...new Set(errors)];
}

function sceneDiff(original: Scene, draft: Scene): string[] {
  const changes: string[] = [];
  if (original.camera_id !== draft.camera_id) changes.push(`Camera: ${original.camera_id} → ${draft.camera_id}`);
  const before = new Map(original.zones.map((zone) => [zone.id, zone]));
  for (const zone of draft.zones) {
    const old = before.get(zone.id);
    if (!old) {
      changes.push(`Added zone ${zone.name ?? zone.id}`);
    } else if (JSON.stringify(old.points) !== JSON.stringify(zone.points)) {
      changes.push(`${zone.name ?? zone.id}: points changed (${old.points.length} → ${zone.points.length})`);
    }
  }
  const afterIds = new Set(draft.zones.map((zone) => zone.id));
  for (const zone of original.zones) {
    if (!afterIds.has(zone.id)) changes.push(`Removed zone ${zone.name ?? zone.id}`);
  }
  return changes;
}
