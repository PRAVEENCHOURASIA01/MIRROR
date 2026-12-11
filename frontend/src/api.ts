/** Typed client for the dashboard API (`backend/mirror/api/app.py`). */

import { useCallback, useEffect, useRef, useState } from "react";
import { parseExact } from "./json";
import type { Timeline } from "./three/layout";

export type Json = unknown;

export interface Meta {
  providers: string[];
  strategies: string[];
  anthropic_configured: boolean;
  defaults: { budget: number; tokens: number };
}

export interface Target {
  name: string;
  base_url: string;
  reachable: boolean;
}

export interface Run {
  id: string;
  target: string;
  base_url: string;
  provider: string;
  strategy: string;
  seed: number;
  status: string;
  budget: { experiments?: number; tokens?: number };
  experiments: number;
  tokens: number;
  llm_calls: number;
  cost_usd: unknown;
  iterations: number;
  stop_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface Experiment {
  seq: number;
  status: string;
  behavior_key: string | null;
  category: string | null;
  reason: string | null;
  score: unknown;
  scorer: string | null;
  request: Json;
  hypotheses: number;
  response_status: number | null;
  response: Json;
  surprising: boolean;
  duration_ms: unknown;
  created_at: string;
}

export interface Hypothesis {
  id: string;
  rule: Json;
  source: string;
  status: string;
  support: number[];
  support_total: number;
  contradict: number[];
  contradict_total: number;
}

export interface BehaviorGroup {
  behavior_key: string;
  family: string | null;
  label: string;
  note: string | null;
  counts: Record<string, number>;
  sources: Record<string, number>;
}

export interface BehaviorDetail extends BehaviorGroup {
  hypotheses: Hypothesis[];
  hidden: number;
}

export interface Decision {
  seq: number;
  kind: string;
  reason: string;
  data: Json;
  created_at: string;
}

export interface SpecRule {
  behavior_key: string;
  family: string;
  label: "confirmed" | "inferred";
  rule: Json;
  note: string;
}

export interface Spec {
  spec_version: number;
  target: string;
  run_id: string;
  endpoints: { method: string; path: string; executable: Json; rules: SpecRule[]; outputs: Record<string, string> }[];
  unresolved: { behavior_key: string; family: string; reason: string }[];
  notes: string[];
}

export interface SpecVersion {
  id: string;
  version: number;
  created_at: string;
  diff_total: number;
  diff_matched: number;
  test_sets: string[];
  confirmed: number;
  inferred: number;
  unresolved: number;
}

export interface Diff {
  spec_id: string;
  test_sets: string[];
  total: number;
  matched: number;
  group_by: string;
  groups: { key: string; total: number; matched: number }[];
  examples: {
    case_id: string | null;
    stratum: string | null;
    request: Json;
    category: string | null;
    rule_family: string | null;
    mismatches: { category: string; path: string; target: Json; replica: Json }[];
    target: Json;
    replica: Json;
  }[];
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const resp = await fetch(path, {
    method,
    headers: body === undefined ? {} : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await resp.text();
  if (!resp.ok) {
    let detail = text;
    try {
      detail = String((JSON.parse(text) as { detail?: unknown }).detail ?? text);
    } catch {
      /* not JSON */
    }
    throw new ApiError(resp.status, detail);
  }
  return parseExact(text) as T;
}

export const api = {
  meta: () => request<Meta>("GET", "/api/meta"),
  targets: () => request<Target[]>("GET", "/api/targets"),
  runs: () => request<Run[]>("GET", "/api/runs"),
  run: (id: string) => request<Run>("GET", `/api/runs/${id}`),
  start: (body: Record<string, unknown>) => request<Run>("POST", "/api/runs", body),
  stop: (id: string) => request<unknown>("POST", `/api/runs/${id}/stop`),
  resume: (id: string) => request<Run>("POST", `/api/runs/${id}/resume`),
  experiments: (id: string, cursor: number) =>
    request<{ items: Experiment[]; next_cursor: number | null }>(
      "GET",
      `/api/runs/${id}/experiments?cursor=${cursor}&limit=1000`,
    ),
  hypotheses: (id: string) => request<BehaviorGroup[]>("GET", `/api/runs/${id}/hypotheses`),
  behavior: (id: string, key: string, refutedLimit: number) =>
    request<BehaviorDetail>(
      "GET",
      `/api/runs/${id}/hypotheses?behavior_key=${encodeURIComponent(key)}&refuted_limit=${refutedLimit}`,
    ),
  timeline: (id: string) => request<Timeline>("GET", `/api/runs/${id}/timeline`),
  decisions: (id: string) => request<Decision[]>("GET", `/api/runs/${id}/decisions`),
  specs: (id: string) => request<SpecVersion[]>("GET", `/api/runs/${id}/specs`),
  spec: (specId: string) => request<{ id: string; version: number; spec: Spec }>("GET", `/api/specs/${specId}`),
  diff: (specId: string, groupBy: string) =>
    request<Diff>("GET", `/api/specs/${specId}/diff?group_by=${groupBy}&examples=30`),
};

export const POLL_MS = 2000;

/**
 * Load `fetcher` now and every `POLL_MS` while `live` is true (the frontend polls; there
 * is no push channel). Returns the latest data, the latest error, and a manual reload.
 */
export function usePoll<T>(fetcher: () => Promise<T>, deps: unknown[], live = true) {
  const [data, setData] = useState<T | undefined>(undefined);
  const [error, setError] = useState<string | undefined>(undefined);
  const fetchRef = useRef(fetcher);
  fetchRef.current = fetcher;

  const load = useCallback(async () => {
    try {
      setData(await fetchRef.current());
      setError(undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    setData(undefined);
    void load();
    if (!live) return undefined;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, live]);

  return { data, error, reload: load };
}
