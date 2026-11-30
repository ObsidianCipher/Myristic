import { useMemo, useState, type JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { adaptViolation } from "../../api/adapters";
import type { Violation } from "../../api/schemas";
import { formatServiceTime } from "../../lib/time";
import { QueryError, LoadingSkeleton } from "../../components/QueryState";
import { VerifiedPlate } from "../../components/VerifiedPlate";
import { useLiveStore } from "../../ws/store";
import { ViolationDrawer } from "./ViolationDrawer";
import { severityCode, violationType } from "./presentation";

type SortOrder = "newest" | "oldest";
type PlateFilter = "all" | "verified" | "unverified";

export function Violations(): JSX.Element {
  const query = useQuery({ queryKey: ["violations"], queryFn: api.violations, refetchInterval: 2_000 });
  const time = useQuery({ queryKey: ["time"], queryFn: api.time, refetchInterval: 2_000 });
  const liveViolations = useLiveStore((state) => state.liveViolations);
  const [typeFilter, setTypeFilter] = useState("all");
  const [classFilter, setClassFilter] = useState("all");
  const [plateFilter, setPlateFilter] = useState<PlateFilter>("all");
  const [search, setSearch] = useState("");
  const [sortOrder, setSortOrder] = useState<SortOrder>("newest");
  const [selected, setSelected] = useState<Violation | null>(null);

  const rows = useMemo(() => {
    const byId = new Map<string, Violation>();
    for (const item of [...liveViolations, ...(query.data?.violations ?? [])]) {
      byId.set(item.id, { ...byId.get(item.id), ...adaptViolation(item) });
    }
    return [...byId.values()].slice(0, 500);
  }, [liveViolations, query.data]);

  const classes = useMemo(
    () => [...new Set(rows.map((item) => item.vehicle_class).filter((value): value is string => Boolean(value)))].sort(),
    [rows],
  );
  const filtered = useMemo(() => {
    const needle = search.trim().toLocaleLowerCase();
    return rows
      .filter((item) => typeFilter === "all" || item.type === typeFilter)
      .filter((item) => classFilter === "all" || item.vehicle_class === classFilter)
      .filter((item) => plateFilter === "all" || item.plate_status === plateFilter)
      .filter((item) => {
        if (!needle) return true;
        const searchable = [
          item.id,
          item.vehicle_class,
          item.body_colour,
          item.rider_colour,
          item.type,
          item.plate_status === "verified" ? item.plate_text : "",
          item.announced_text,
        ].filter(Boolean).join(" ").toLocaleLowerCase();
        return searchable.includes(needle);
      })
      .sort((a, b) => sortOrder === "newest" ? b.ts - a.ts : a.ts - b.ts);
  }, [classFilter, plateFilter, rows, search, sortOrder, typeFilter]);

  const timeOffset = time.data ? time.data.epoch_ms - time.dataUpdatedAt : 0;
  const timezone = time.data?.timezone ?? "Asia/Kolkata";

  return (
    <main className="screen">
      <div className="section-heading">
        <div><div className="eyebrow">02 / REVIEW</div><h1>Violations</h1></div>
        <button className="button button-outline" onClick={() => exportCsv(filtered)}>↓ EXPORT FILTERED CSV</button>
      </div>
      <section className="panel violation-table-panel">
        <div className="table-toolbar">
          <label className="search-field"><span>⌕</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search ID, class, colour, text…" aria-label="Search violations" /></label>
          <label className="filter-field"><span>TYPE</span><select value={typeFilter} onChange={(event) => setTypeFilter(event.target.value)}><option value="all">All types</option><option value="red_light_jump">RLJ · Red-light</option><option value="stop_line_encroachment">SLE · Stop-line</option><option value="zebra_encroachment">ZBR · Zebra</option></select></label>
          <label className="filter-field"><span>CLASS</span><select value={classFilter} onChange={(event) => setClassFilter(event.target.value)}><option value="all">All classes</option>{classes.map((vehicleClass) => <option key={vehicleClass}>{vehicleClass}</option>)}</select></label>
          <label className="filter-field"><span>PLATE</span><select value={plateFilter} onChange={(event) => setPlateFilter(event.target.value as PlateFilter)}><option value="all">All plates</option><option value="verified">Verified</option><option value="unverified">Not verified</option></select></label>
          <button className="sort-control" onClick={() => setSortOrder((order) => order === "newest" ? "oldest" : "newest")}>TIME {sortOrder === "newest" ? "↓" : "↑"}</button>
        </div>
        {query.isPending ? <LoadingSkeleton rows={7} /> : (
          <div className="table-scroll">
            <table className="violation-table">
              <thead><tr><th>TIME / ID</th><th>TYPE</th><th>VEHICLE</th><th>REGISTRATION</th><th>ANNOUNCEMENT</th><th>EVIDENCE</th><th><span className="sr-only">Open details</span></th></tr></thead>
              <tbody>
                {filtered.map((item) => (
                  <tr key={item.id}>
                    <td><span className="table-time">{formatServiceTime(item.ts, timeOffset, timezone)}</span><code>{item.id}</code></td>
                    <td><span className={`severity-pill severity-${item.type}`}><b>{severityCode(item.type)}</b> {violationType(item.type)}</span></td>
                    <td><span className="vehicle-value">{item.vehicle_class ?? "Unknown"}</span><ColourChip colour={item.body_colour} /></td>
                    <td><VerifiedPlate
                      status={item.plate_status}
                      text={item.plate_text}
                      reason={item.plate_unverified_reason ?? item.plate_reason}
                    /></td>
                    <td><span className={`status-tag ${item.announce_status === "played" ? "ok" : ""}`}>{item.announce_status ?? "pending"}</span></td>
                    <td><span className={`evidence-indicator ${item.evidence_status === "complete" ? "ok" : ""}`}>{item.evidence_status ?? "pending"}</span></td>
                    <td><button className="row-open" onClick={() => setSelected(item)} aria-label={`Open ${item.id}`}>↗</button></td>
                  </tr>
                ))}
                {filtered.length === 0 && !query.isPending && <tr><td className="table-empty" colSpan={7}>NO VIOLATIONS YET · Adjust filters or wait for a new event.</td></tr>}
              </tbody>
            </table>
          </div>
        )}
        {query.isError && <QueryError error={query.error} retry={() => void query.refetch()} />}
        <div className="table-footer"><span>{filtered.length} SHOWN / {rows.length} LOADED</span><span>MAX 500 ROWS · LIVE UPDATES ON</span></div>
      </section>
      {selected && <ViolationDrawer violation={selected} frameSize={[960, 540]} onClose={() => setSelected(null)} />}
    </main>
  );
}

function ColourChip({ colour }: { colour: string | null | undefined }): JSX.Element {
  if (!colour) return <span className="colour-chip unknown">Colour unavailable</span>;
  return <span className="colour-chip"><i className={`colour-swatch swatch-${colour.toLowerCase().replace(/[^a-z0-9-]/g, "")}`} />{colour}</span>;
}

function exportCsv(rows: Violation[]): void {
  const headers = ["time_epoch_s", "id", "type", "severity_code", "vehicle_class", "body_colour", "rider_colour", "plate_status", "plate_text", "announce_status", "evidence_status", "announced_text"];
  const values = rows.map((item) => [
    item.ts,
    item.id,
    item.type,
    severityCode(item.type),
    item.vehicle_class ?? "",
    item.body_colour ?? "",
    item.rider_colour ?? "",
    item.plate_status ?? "unverified",
    item.plate_status === "verified" ? item.plate_text ?? "" : "",
    item.announce_status ?? "",
    item.evidence_status ?? "",
    item.announced_text ?? "",
  ]);
  const csv = [headers, ...values].map((row) => row.map(csvCell).join(",")).join("\r\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "myristic-violations.csv";
  anchor.click();
  URL.revokeObjectURL(url);
}

function csvCell(value: string | number): string {
  return `"${String(value).replaceAll('"', '""')}"`;
}
