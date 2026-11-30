import { useState, type FormEvent, type JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { QueryError } from "../../components/QueryState";
import { AnnouncementTestPanel } from "../voice/AnnouncementTestPanel";

export function SimulationTools(): JSX.Element {
  const queryClient = useQueryClient();
  const light = useQuery({ queryKey: ["light"], queryFn: api.light, refetchInterval: 2_000 });
  const zones = useQuery({ queryKey: ["zones"], queryFn: api.zones, refetchInterval: 5_000 });
  const [state, setState] = useState<"red" | "yellow" | "green">("red");
  const [duration, setDuration] = useState("10");
  const mutation = useMutation({
    mutationFn: () => api.forceLight({ state, duration_s: Number(duration) }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["light"] });
    },
  });

  const force = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    mutation.mutate();
  };
  const durationValue = Number(duration);
  const validDuration = Number.isFinite(durationValue) && durationValue > 0 && durationValue <= 3_600;

  return (
    <main className="screen">
      <div className="section-heading">
        <div><div className="eyebrow">07 / CONTROLLED DEMONSTRATION</div><h1>Simulation tools</h1></div>
        <span className="demo-only-tag">DEMO ONLY · NOT FOR TRAFFIC CONTROL</span>
      </div>
      {!light.data && light.isPending && <div className="panel"><div className="empty-state compact">CHECKING SIGNAL SOURCE…</div></div>}
      {light.data?.source !== "sim" && !light.isPending && (
        <div className="panel simulation-disabled" role="status">
          <strong>SIMULATION CONTROLS HIDDEN</strong>
          <span>The current signal source is {light.data?.source ?? "unavailable"}, not simulated.</span>
        </div>
      )}
      {light.data?.source === "sim" && (
        <div className="simulation-layout">
          <section className="panel force-light-panel">
            <div className="panel-heading"><div><span className="panel-index">SIMULATED SIGNAL</span><strong>FORCE LIGHT STATE</strong></div><span className={`signal-state-label ${light.data.state}`}>{light.data.state.toUpperCase()}</span></div>
            <form className="force-form" onSubmit={force}>
              <label className="filter-field"><span>FORCE TO</span><select value={state} onChange={(event) => setState(event.target.value as "red" | "yellow" | "green")}><option value="red">Red</option><option value="yellow">Yellow</option><option value="green">Green</option></select></label>
              <label className="filter-field"><span>DURATION (SECONDS)</span><input type="number" min="0.1" max="3600" step="0.1" value={duration} onChange={(event) => setDuration(event.target.value)} /></label>
              <button className="button button-danger" disabled={!validDuration || mutation.isPending}>{mutation.isPending ? "APPLYING…" : "FORCE SIMULATED LIGHT"}</button>
            </form>
            {mutation.isSuccess && <div className="success-message" role="status">Signal forced to {mutation.data.state} for {mutation.data.duration_s}s.</div>}
            {mutation.isError && <QueryError error={mutation.error} retry={() => mutation.mutate()} />}
            <p className="simulation-warning">This action modifies the software signal simulator only. It does not control any physical signal.</p>
          </section>
          {zones.isError && <QueryError error={zones.error} retry={() => void zones.refetch()} />}
          <AnnouncementTestPanel scene={zones.data?.scenes[0]} />
        </div>
      )}
    </main>
  );
}
