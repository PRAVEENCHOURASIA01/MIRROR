/**
 * Pure geometry and data shaping for the 3D views: no three.js, no React, unit-tested.
 */

import { ExactNumber, num } from "../json";

// ------------------------------------------------------------------ random

/** Deterministic PRNG (mulberry32): the same run always lays out the same way. */
export function prng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function hashString(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

// ------------------------------------------------------------------ palette

/** One colour per hypothesis family, stable across runs. */
const FAMILY_COLORS: Record<string, string> = {
  required: "#5eead4",
  type: "#38bdf8",
  range_min: "#818cf8",
  range_max: "#a78bfa",
  enum: "#f0abfc",
  lookup: "#f472b6",
  default: "#fb7185",
  threshold: "#fbbf24",
  precedence: "#facc15",
  formula: "#4ade80",
  factor: "#a3e635",
  output: "#2dd4bf",
  validation: "#94a3b8",
  seed: "#e2e8f0",
};

export function familyColor(family: string): string {
  const known = FAMILY_COLORS[family];
  if (known) return known;
  const hue = hashString(family) % 360;
  return `hsl(${hue}, 80%, 65%)`;
}

export function statusColor(status: number | null): string {
  if (status === null) return "#f43f5e";
  if (status < 300) return "#34d399";
  if (status < 500) return "#fbbf24";
  return "#f43f5e";
}

// ------------------------------------------------------------------ hypothesis space

export interface BehaviorInfo {
  key: string;
  family: string;
  field: string;
  label: string;
}

export interface Cluster {
  index: number;
  key: string;
  family: string;
  field: string;
  label: string;
  center: [number, number, number];
  radius: number;
  count: number;
}

/**
 * Behaviors are grouped by the field they describe: each field is a pillar on a ring,
 * and its behaviors are stacked up the pillar. A cluster's radius grows with the cube
 * root of its hypothesis count, so volume is proportional to the number of candidates.
 */
export function layoutClusters(behaviors: BehaviorInfo[], counts: number[]): Cluster[] {
  const fieldName = (b: BehaviorInfo) => b.field.split("@")[0] || "(request)";
  const fields = [...new Set(behaviors.map(fieldName))].sort();
  const ringRadius = Math.max(6, fields.length * 1.9);
  const stackHeight: Record<string, number> = {};
  const order = behaviors
    .map((b, i) => ({ b, i }))
    .sort((x, y) => x.b.family.localeCompare(y.b.family) || x.b.key.localeCompare(y.b.key));
  const clusters: Cluster[] = new Array(behaviors.length);
  for (const { b, i } of order) {
    const f = fieldName(b);
    const angle = (fields.indexOf(f) / fields.length) * Math.PI * 2;
    const radius = 0.45 + Math.cbrt(Math.max(1, counts[i] ?? 1)) * 0.12;
    const y = (stackHeight[f] ?? 0) + radius;
    stackHeight[f] = y + radius + 0.5;
    clusters[i] = {
      index: i,
      key: b.key,
      family: b.family,
      field: b.field,
      label: b.label,
      center: [Math.cos(angle) * ringRadius, y, Math.sin(angle) * ringRadius],
      radius,
      count: counts[i] ?? 0,
    };
  }
  // Centre the whole structure vertically around y = 0.
  const top = Math.max(...Object.values(stackHeight), 1);
  for (const c of clusters) c.center[1] -= top / 2;
  return clusters;
}

/** Pillar labels: one per field, at the base of its pillar. */
export function fieldAnchors(clusters: Cluster[]): { field: string; position: [number, number, number] }[] {
  const byField = new Map<string, Cluster[]>();
  for (const c of clusters) {
    const f = c.field.split("@")[0] || "(request)";
    byField.set(f, [...(byField.get(f) ?? []), c]);
  }
  return [...byField.entries()].map(([field, cs]) => {
    const low = cs.reduce((a, b) => (a.center[1] - a.radius < b.center[1] - b.radius ? a : b));
    return { field, position: [low.center[0], low.center[1] - low.radius - 0.9, low.center[2]] };
  });
}

/** A point uniformly inside a ball, and its unit direction (used for the drift of a refuted point). */
export function ballPoint(rand: () => number, radius: number): { offset: [number, number, number]; dir: [number, number, number] } {
  const u = rand() * 2 - 1;
  const phi = rand() * Math.PI * 2;
  const s = Math.sqrt(1 - u * u);
  const dir: [number, number, number] = [s * Math.cos(phi), u, s * Math.sin(phi)];
  const r = radius * Math.cbrt(rand());
  return { offset: [dir[0] * r, dir[1] * r, dir[2] * r], dir };
}

export interface Timeline {
  max_seq: number;
  statuses: string[];
  behaviors: BehaviorInfo[];
  behavior: number[];
  born: number[];
  died: (number | null)[];
  status: number[];
  llm: number[];
}

export interface Census {
  alive: Int32Array; // index = experiment number
  refuted: Int32Array;
  born: Int32Array;
}

/** How many hypotheses were alive / refuted (cumulative) / proposed (cumulative) after each experiment. */
export function census(tl: Timeline): Census {
  const n = tl.max_seq + 1;
  const bornAt = new Int32Array(n + 1);
  const diedAt = new Int32Array(n + 1);
  const superseded = tl.statuses.indexOf("superseded");
  for (let i = 0; i < tl.born.length; i++) {
    if (tl.status[i] === superseded) continue;
    bornAt[Math.min(tl.born[i]!, n)]! += 1;
    const d = tl.died[i];
    if (d !== null && d !== undefined) diedAt[Math.min(d, n)]! += 1;
  }
  const alive = new Int32Array(n);
  const refuted = new Int32Array(n);
  const born = new Int32Array(n);
  let b = 0;
  let r = 0;
  for (let t = 0; t < n; t++) {
    b += bornAt[t]!;
    r += diedAt[t]!;
    born[t] = b;
    refuted[t] = r;
    alive[t] = b - r;
  }
  return { alive, refuted, born };
}

// ------------------------------------------------------------------ experiment space

/** A JSON value as a number when it is one, or a numeric string; otherwise null. */
export function asNumber(v: unknown): number | null {
  if (v instanceof ExactNumber) return num(v);
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "" && /^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(v.trim())) {
    return Number(v);
  }
  return null;
}

export interface FieldProfile {
  name: string;
  numericShare: number; // share of requests where the field is a number
  categories: string[]; // the most frequent non-numeric string values (at most 10)
}

/** Which request fields can be axes (mostly numeric) and which can colour points (few string values). */
export function profileFields(requests: unknown[]): FieldProfile[] {
  const stats = new Map<string, { numeric: number; strings: Map<string, number> }>();
  for (const req of requests) {
    if (!req || typeof req !== "object" || Array.isArray(req)) continue;
    for (const [k, v] of Object.entries(req as Record<string, unknown>)) {
      const s = stats.get(k) ?? { numeric: 0, strings: new Map<string, number>() };
      if (asNumber(v) !== null) s.numeric += 1;
      else if (typeof v === "string") s.strings.set(v, (s.strings.get(v) ?? 0) + 1);
      stats.set(k, s);
    }
  }
  const total = Math.max(1, requests.length);
  return [...stats.entries()]
    .map(([name, s]) => ({
      name,
      numericShare: s.numeric / total,
      categories: [...s.strings.entries()]
        .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
        .slice(0, 10)
        .map(([v]) => v),
    }))
    .sort((a, b) => b.numericShare - a.numericShare || a.name.localeCompare(b.name));
}

/** Symmetric log: keeps sign, compresses magnitude, finite at 0. */
export function symlog(v: number): number {
  return Math.sign(v) * Math.log10(1 + Math.abs(v));
}

export interface Axis {
  min: number; // in transformed space
  max: number;
  transform: (v: number) => number;
  ticks: { value: number; label: string }[]; // value in data space
}

const HALF = 5; // the plotted cube spans [-HALF, HALF]
export const NON_NUMERIC = -HALF - 1.6; // where values that aren't numbers are drawn

export function makeAxis(values: number[], log: boolean): Axis {
  const transform = log ? symlog : (v: number) => v;
  const finite = values.filter((v) => Number.isFinite(v));
  let lo = finite.length ? Math.min(...finite.map(transform)) : 0;
  let hi = finite.length ? Math.max(...finite.map(transform)) : 1;
  if (hi - lo < 1e-9) {
    lo -= 1;
    hi += 1;
  }
  const ticks: { value: number; label: string }[] = [];
  if (log) {
    const candidates = [0];
    for (let e = 0; e <= 9; e++) candidates.push(-(10 ** e), 10 ** e);
    for (const v of candidates.sort((a, b) => a - b)) {
      const t = transform(v);
      if (t >= lo - 1e-9 && t <= hi + 1e-9) ticks.push({ value: v, label: compact(v) });
    }
  } else {
    const step = niceStep((hi - lo) / 5);
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) ticks.push({ value: v, label: compact(v) });
  }
  return { min: lo, max: hi, transform, ticks };
}

/** Data value → plotted coordinate in [-HALF, HALF]; null (not a number) → the NON_NUMERIC lane. */
export function place(axis: Axis, v: number | null): number {
  if (v === null || !Number.isFinite(v)) return NON_NUMERIC;
  const t = axis.transform(v);
  return ((t - axis.min) / (axis.max - axis.min)) * 2 * HALF - HALF;
}

function niceStep(raw: number): number {
  const mag = 10 ** Math.floor(Math.log10(raw || 1));
  const n = raw / mag;
  return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * mag;
}

export function compact(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e9) return `${v / 1e9}B`;
  if (a >= 1e6) return `${v / 1e6}M`;
  if (a >= 1e3) return `${v / 1e3}k`;
  return String(Math.round(v * 1000) / 1000);
}
