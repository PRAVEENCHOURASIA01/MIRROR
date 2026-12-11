/**
 * Exact JSON for display.
 *
 * The API sends numbers exactly as the target produced them (`2.50`, `-0.001`), but
 * `JSON.parse` turns them into doubles (`2.5`). Where the browser supports JSON.parse
 * source text access (the reviver's third `context` argument), a number whose text
 * differs from its double's rendering is kept as an `ExactNumber`, so the dashboard
 * shows what was observed. Elsewhere it falls back to plain doubles; values are only
 * displayed, never computed with.
 */

export class ExactNumber {
  constructor(readonly source: string) {}
  toString(): string {
    return this.source;
  }
  toJSON(): number {
    return Number(this.source);
  }
}

type Reviver = (key: string, value: unknown, context?: { source?: string }) => unknown;

const reviver: Reviver = (_key, value, context) => {
  if (typeof value === "number" && context?.source !== undefined) {
    if (context.source !== String(value)) return new ExactNumber(context.source);
  }
  return value;
};

export function parseExact(text: string): unknown {
  return JSON.parse(text, reviver as (k: string, v: unknown) => unknown);
}

/** Compact, single-line JSON with exact numbers; strings longer than `max` are cut. */
export function formatJson(value: unknown, max = 160): string {
  const out = render(value);
  return out.length > max ? out.slice(0, max - 1) + "…" : out;
}

function render(value: unknown): string {
  if (value instanceof ExactNumber) return value.source;
  if (value === null || value === undefined) return "null";
  if (Array.isArray(value)) return "[" + value.map(render).join(", ") + "]";
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return "{" + entries.map(([k, v]) => `${JSON.stringify(k)}: ${render(v)}`).join(", ") + "}";
  }
  return JSON.stringify(value);
}

/** Multi-line JSON with exact numbers, for rule and spec bodies. */
export function prettyJson(value: unknown, indent = 0): string {
  const pad = "  ".repeat(indent);
  const inner = "  ".repeat(indent + 1);
  if (value instanceof ExactNumber) return value.source;
  if (Array.isArray(value)) {
    if (value.length === 0) return "[]";
    const flat = render(value);
    if (flat.length <= 60) return flat;
    return "[\n" + value.map((v) => inner + prettyJson(v, indent + 1)).join(",\n") + "\n" + pad + "]";
  }
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    if (entries.length === 0) return "{}";
    const flat = render(value);
    if (flat.length <= 60) return flat;
    return (
      "{\n" +
      entries.map(([k, v]) => `${inner}${JSON.stringify(k)}: ${prettyJson(v, indent + 1)}`).join(",\n") +
      "\n" +
      pad +
      "}"
    );
  }
  return render(value);
}

/** A number for arithmetic (scores, counts): ExactNumber or number → number. */
export function num(value: unknown): number {
  if (value instanceof ExactNumber) return Number(value.source);
  return typeof value === "number" ? value : Number.NaN;
}
