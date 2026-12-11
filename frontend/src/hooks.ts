import { useEffect, useRef, useState } from "react";
import { api, type Experiment, POLL_MS } from "./api";

/**
 * Every finished experiment of a run, loaded incrementally with the API cursor and
 * re-polled while the run is live. A pending experiment stops the page, so it is
 * re-read (finished) on the next poll rather than skipped.
 */
export function useAllExperiments(runId: string, live: boolean) {
  const [items, setItems] = useState<Experiment[]>([]);
  const [error, setError] = useState<string>();
  const [loaded, setLoaded] = useState(false);
  const cursor = useRef(0);

  useEffect(() => {
    let cancelled = false;
    cursor.current = 0;
    setItems([]);
    setLoaded(false);
    async function pull() {
      try {
        let more = true;
        while (more && !cancelled) {
          const page = await api.experiments(runId, cursor.current);
          const firstPending = page.items.find((e) => e.status !== "done");
          const stable = page.items.filter((e) => e.status === "done" && (!firstPending || e.seq < firstPending.seq));
          if (stable.length) {
            cursor.current = stable[stable.length - 1]!.seq;
            if (!cancelled) setItems((prev) => [...prev, ...stable]);
          }
          more = page.next_cursor !== null && !firstPending;
        }
        if (!cancelled) {
          setError(undefined);
          setLoaded(true);
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      }
    }
    void pull();
    const timer = live ? window.setInterval(() => void pull(), POLL_MS) : undefined;
    return () => {
      cancelled = true;
      if (timer) window.clearInterval(timer);
    };
  }, [runId, live]);

  return { items, error, loaded };
}

/** True when the browser can create a WebGL context (the 3D views need one). */
export function webglAvailable(): boolean {
  try {
    const canvas = document.createElement("canvas");
    return !!(canvas.getContext("webgl2") ?? canvas.getContext("webgl"));
  } catch {
    return false;
  }
}

/** The user's reduced-motion preference: 3D views start paused and don't auto-rotate. */
export function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}
