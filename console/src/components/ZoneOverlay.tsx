import { useEffect, useRef, type JSX } from "react";
import type { Scene } from "../api/schemas";
import type { SceneTrack } from "../api/adapters";

const zoneColors: Record<string, string> = {
  stop_line: "#ff5868",
  zebra: "#e5e9f2",
  signal_roi: "#ffd166",
  junction: "#d785ff",
};

export function ZoneOverlay({
  scene,
  tracks,
  trajectory,
}: {
  scene: Scene | undefined;
  tracks: SceneTrack[];
  trajectory?: Array<[number, number]>;
}): JSX.Element {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const context = canvas.getContext("2d");
    if (!context) return;

    const draw = (): void => {
      const bounds = canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.round(bounds.width * ratio);
      canvas.height = Math.round(bounds.height * ratio);
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.clearRect(0, 0, bounds.width, bounds.height);
      if (scene) {
        for (const zone of scene.zones) {
          const points = zone.points.map(([x, y]) => [x * bounds.width, y * bounds.height] as const);
          context.strokeStyle = zoneColors[zone.kind];
          context.fillStyle = `${zoneColors[zone.kind]}22`;
          context.lineWidth = zone.kind === "stop_line" ? 2.5 : 1.5;
          context.setLineDash(zone.kind === "junction" ? [7, 5] : []);
          context.beginPath();
          points.forEach(([x, y], index) => {
            if (index === 0) context.moveTo(x, y);
            else context.lineTo(x, y);
          });
          if (zone.kind !== "stop_line") context.closePath();
          if (zone.kind !== "stop_line") context.fill();
          context.stroke();
          context.setLineDash([]);

          if (zone.kind === "stop_line" && zone.approach) {
            const middle = points[0] && points[1]
              ? [(points[0][0] + points[1][0]) / 2, (points[0][1] + points[1][1]) / 2]
              : null;
            if (middle) drawArrow(context, middle[0], middle[1], zone.approach[0], zone.approach[1], bounds.width, bounds.height);
          }
          if (zone.name && points[0]) {
            const labelX = points[0][0] + (zone.kind === "zebra" ? 11 : 4);
            const labelY = points[0][1] + (zone.kind === "stop_line" ? 18 : -7);
            context.font = "600 10px ui-monospace, monospace";
            const labelWidth = context.measureText(zone.name.toUpperCase()).width;
            context.fillStyle = "#071017d9";
            context.fillRect(labelX - 2, labelY - 11, labelWidth + 5, 14);
            context.fillStyle = zoneColors[zone.kind];
            context.fillText(zone.name.toUpperCase(), labelX, labelY);
          }
        }
      }

      for (const track of tracks) {
        const [x1, y1, x2, y2] = track.bbox;
        const left = x1 * bounds.width;
        const top = y1 * bounds.height;
        const width = (x2 - x1) * bounds.width;
        const height = (y2 - y1) * bounds.height;
        context.strokeStyle = "#56e0f2";
        context.lineWidth = 2;
        context.strokeRect(left, top, width, height);
        context.fillStyle = "#071217dd";
        context.fillRect(left, Math.max(0, top - 18), Math.max(48, track.id.length * 8 + 22), 17);
        context.fillStyle = "#a9f7ff";
        context.font = "600 10px ui-monospace, monospace";
        context.fillText(`#${track.id} ${track.vehicleClass}`, left + 4, Math.max(12, top - 6));
      }

      if (trajectory && trajectory.length > 1) {
        context.strokeStyle = "#ffca62";
        context.lineWidth = 2;
        context.setLineDash([5, 4]);
        context.beginPath();
        trajectory.forEach(([x, y], index) => {
          if (index === 0) context.moveTo(x * bounds.width, y * bounds.height);
          else context.lineTo(x * bounds.width, y * bounds.height);
        });
        context.stroke();
        context.setLineDash([]);
      }
    };

    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    draw();
    return () => observer.disconnect();
  }, [scene, tracks, trajectory]);

  return <canvas className="scene-overlay" ref={canvasRef} aria-hidden="true" />;
}

function drawArrow(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  dx: number,
  dy: number,
  width: number,
  height: number,
): void {
  const magnitude = Math.hypot(dx, dy) || 1;
  const length = Math.min(42, width * 0.07);
  const endX = x + (dx / magnitude) * length;
  const endY = y + (dy / magnitude) * Math.min(length, height * 0.1);
  context.strokeStyle = "#ff5868";
  context.fillStyle = "#ff5868";
  context.lineWidth = 2;
  context.beginPath();
  context.moveTo(x, y);
  context.lineTo(endX, endY);
  context.stroke();
  const angle = Math.atan2(endY - y, endX - x);
  context.beginPath();
  context.moveTo(endX, endY);
  context.lineTo(endX - 8 * Math.cos(angle - Math.PI / 6), endY - 8 * Math.sin(angle - Math.PI / 6));
  context.lineTo(endX - 8 * Math.cos(angle + Math.PI / 6), endY - 8 * Math.sin(angle + Math.PI / 6));
  context.closePath();
  context.fill();
}
