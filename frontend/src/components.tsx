import type { ReactNode } from "react";
import { formatJson, prettyJson } from "./json";

const TONE: Record<string, string> = {
  confirmed: "good",
  finished: "good",
  consistent: "info",
  inferred: "warn",
  running: "live",
  proposed: "muted",
  open: "muted",
  "not in spec": "muted",
  created: "muted",
  refuted: "bad",
  unresolved: "bad",
  failed: "bad",
  interrupted: "warn",
  stopped: "warn",
  superseded: "muted",
};

export function Badge({ value, tone }: { value: string; tone?: string }) {
  return <span className={`badge badge-${tone ?? TONE[value] ?? "muted"}`}>{value}</span>;
}

export function SourceBadge({ source }: { source: string }) {
  const llm = source.startsWith("llm:");
  return (
    <span className={`badge ${llm ? "badge-llm" : "badge-det"}`} title={source}>
      {llm ? "LLM" : "deterministic"}
    </span>
  );
}

export function JsonInline({ value, max }: { value: unknown; max?: number }) {
  const text = formatJson(value, max ?? 120);
  return (
    <code className="json-inline" title={formatJson(value, 100_000)}>
      {text}
    </code>
  );
}

export function JsonBlock({ value }: { value: unknown }) {
  return <pre className="json-block">{prettyJson(value)}</pre>;
}

export function Progress({ value, max, label }: { value: number; max: number; label?: string }) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  return (
    <div className={label ? "progress labelled" : "progress"} title={label ?? `${value} / ${max}`}>
      <div className="progress-bar" style={{ width: `${pct}%` }} />
      <span className="progress-label">{label ?? `${value} / ${max}`}</span>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function ErrorNote({ error }: { error?: string }) {
  return error ? <div className="error-note">{error}</div> : null;
}

export function Panel({ title, actions, children }: { title: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>{title}</h2>
        {actions ? <div className="panel-actions">{actions}</div> : null}
      </header>
      <div className="panel-body">{children}</div>
    </section>
  );
}

/** "POST /calculate::range_max::a" → family and field, for compact display. */
export function behaviorParts(key: string | null): { family: string; field: string } {
  if (!key) return { family: "", field: "" };
  const parts = key.split("::");
  return { family: parts[1] ?? key, field: parts.slice(2).join("::") };
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}

export function pct(matched: number, total: number): string {
  return total ? `${((matched / total) * 100).toFixed(1)}%` : "n/a";
}
