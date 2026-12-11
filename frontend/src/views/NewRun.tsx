import { type FormEvent, useEffect, useState } from "react";
import { api, type Run, usePoll } from "../api";
import { ErrorNote } from "../components";

const STRATEGY_HELP: Record<string, string> = {
  mirror_ig: "information gain: picks the experiment that best splits the surviving hypotheses",
  mirror_heuristic: "MIRROR's heuristic scorer (no information gain)",
  boundary: "baseline: probes boundaries around observed values",
  random: "baseline: random valid-looking requests",
};

export function NewRunDialog({ onClose, onStarted }: { onClose: () => void; onStarted: (run: Run) => void }) {
  const meta = usePoll(() => api.meta(), [], false);
  const targets = usePoll(() => api.targets(), [], true);
  const [target, setTarget] = useState("");
  const [provider, setProvider] = useState("deterministic");
  const [strategy, setStrategy] = useState("mirror_ig");
  const [budget, setBudget] = useState(400);
  const [seed, setSeed] = useState(0);
  const [tokens, setTokens] = useState<number | "">("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const chosen = target || targets.data?.[0]?.name || "";
  const reachable = targets.data?.find((t) => t.name === chosen)?.reachable;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      const body: Record<string, unknown> = { target: chosen, provider, strategy, budget, seed };
      if (provider === "anthropic" && tokens !== "") body.token_budget = tokens;
      onStarted(await api.start(body));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="new-run-title">
        <h2 id="new-run-title">New discovery run</h2>
        <p className="hint">MIRROR probes a local target you own, proposes rules, and refutes them with experiments.</p>
        <form className="form-grid" onSubmit={submit}>
          <label style={{ gridColumn: "1 / -1" }}>
            Target
            <select value={chosen} onChange={(e) => setTarget(e.target.value)}>
              {targets.data?.map((t) => (
                <option key={t.name} value={t.name}>
                  {t.name} · {t.base_url}
                  {t.reachable ? "" : " · not reachable"}
                </option>
              ))}
            </select>
          </label>
          <label style={{ gridColumn: "1 / -1" }}>
            Strategy
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)}>
              {meta.data?.strategies.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <span className="dim small">{STRATEGY_HELP[strategy] ?? ""}</span>
          </label>
          <label>
            Provider
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              {meta.data?.providers.map((p) => (
                <option key={p} value={p} disabled={p === "anthropic" && !meta.data?.anthropic_configured}>
                  {p}
                  {p === "anthropic" && !meta.data?.anthropic_configured ? " (no key configured)" : ""}
                </option>
              ))}
            </select>
          </label>
          <label>
            Experiment budget
            <input type="number" min={10} max={5000} value={budget} onChange={(e) => setBudget(Number(e.target.value))} />
          </label>
          <label>
            Seed
            <input type="number" min={0} value={seed} onChange={(e) => setSeed(Number(e.target.value))} />
          </label>
          {provider === "anthropic" ? (
            <label>
              Token budget
              <input
                type="number"
                min={0}
                placeholder={String(meta.data?.defaults.tokens ?? "")}
                value={tokens}
                onChange={(e) => setTokens(e.target.value === "" ? "" : Number(e.target.value))}
              />
            </label>
          ) : null}
          <div className="form-actions">
            {reachable === false ? <span className="warn-text">Target not reachable: start it with `make targets`.</span> : null}
            <button type="button" onClick={onClose}>
              Cancel
            </button>
            <button className="primary" disabled={busy || !chosen}>
              Start run
            </button>
          </div>
        </form>
        <ErrorNote error={error ?? targets.error} />
      </div>
    </div>
  );
}
