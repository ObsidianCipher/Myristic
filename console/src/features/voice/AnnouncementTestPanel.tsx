import { useState, type FormEvent, type JSX } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { Scene } from "../../api/schemas";
import { QueryError } from "../../components/QueryState";

export function AnnouncementTestPanel({ scene }: { scene?: Scene }): JSX.Element {
  const [language, setLanguage] = useState("en");
  const [text, setText] = useState("");
  const [zone, setZone] = useState("");
  const mutation = useMutation({
    mutationFn: () => api.testAnnouncement({ lang: language, text, zone }),
  });

  const send = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    mutation.mutate();
  };

  return (
    <section className="panel test-panel">
      <div className="panel-heading"><div><span className="panel-index">OPERATOR ACTION</span><strong>TEST ANNOUNCEMENT</strong></div><span className="status-tag">MAX 300 CHARS</span></div>
      <form className="test-form" onSubmit={send}>
        <div className="test-form-row">
          <label className="filter-field"><span>LANGUAGE</span><select value={language} onChange={(event) => setLanguage(event.target.value)}><option value="en">English</option><option value="hi">Hindi</option><option value="ta">Tamil</option></select></label>
          <label className="filter-field zone-select"><span>ZONE</span><select value={zone} onChange={(event) => setZone(event.target.value)}><option value="">All / default</option>{scene?.zones.map((item) => <option value={item.name ?? item.id} key={item.id}>{item.name ?? item.id}</option>)}</select></label>
          <button className="button" type="submit" disabled={!text.trim() || mutation.isPending}>{mutation.isPending ? "QUEUING…" : "QUEUE TEST"}</button>
        </div>
        <label className="test-text-label">ANNOUNCEMENT TEXT
          <textarea value={text} onChange={(event) => setText(event.target.value)} maxLength={300} rows={3} placeholder="Enter a short operator test message…" />
        </label>
        <div className="test-form-footer"><span>{text.length} / 300</span><span>Language: {language.toUpperCase()}</span></div>
        {mutation.isSuccess && <div className="success-message" role="status">Queued {mutation.data.announcement_ids.length} announcement(s).</div>}
        {mutation.isError && <QueryError error={mutation.error} retry={() => mutation.mutate()} />}
      </form>
    </section>
  );
}
