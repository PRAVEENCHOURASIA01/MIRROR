import { useState } from "react";
import { api, type SpecRule, usePoll } from "../api";
import { Gauge, LearningCurve } from "../charts";
import { familyColor } from "../three/layout";
import { Badge, Empty, ErrorNote, JsonBlock, JsonInline, Panel, pct } from "../components";

export function SpecView({ runId, live }: { runId: string; live: boolean }) {
  const versions = usePoll(() => api.specs(runId), [runId], live);
  const [chosen, setChosen] = useState<string>();
  const list = versions.data ?? [];
  const latest = list[list.length - 1];
  const specId = chosen ?? latest?.id;
  // The difftest runs on the spec of each iteration; default to the latest measured one.
  const measured = list.filter((v) => v.diff_total > 0);
  const [diffChoice, setDiffChoice] = useState<string>();
  const diffId = diffChoice ?? measured[measured.length - 1]?.id;

  return (
    <>
      {list.length ? (
        <Panel title="Learning curve" actions={<span className="dim small">one point per spec version (iteration)</span>}>
          <LearningCurve versions={list} />
        </Panel>
      ) : null}
    <div className="grid2">
      <ErrorNote error={versions.error} />
      {versions.data && list.length === 0 ? <Empty>No spec built yet: the first one appears after iteration 1.</Empty> : null}
      {specId ? (
        <SpecPanel
          specId={specId}
          versions={list.map((v) => ({ id: v.id, label: `v${v.version}` }))}
          onPick={setChosen}
        />
      ) : null}
      {diffId ? (
        <DiffPanel
          specId={diffId}
          versions={measured.map((v) => ({
            id: v.id,
            label: `v${v.version}: ${v.diff_matched}/${v.diff_total} (${v.test_sets.join(", ")})`,
          }))}
          onPick={setDiffChoice}
        />
      ) : list.length ? (
        <Panel title="Compatibility">
          <Empty>
            No differential-test results stored for this run. The refinement loop tests each iteration's spec on
            MIRROR's own validation inputs (when the validation set is enabled); held-out results come from `make demo`
            and the benchmark.
          </Empty>
        </Panel>
      ) : null}
    </div>
    </>
  );
}

function groupByField(rules: SpecRule[]): [string, SpecRule[]][] {
  const m = new Map<string, SpecRule[]>();
  for (const r of rules) {
    const f = r.behavior_key.split("::").slice(2).join("::").split("@")[0] || "(request)";
    m.set(f, [...(m.get(f) ?? []), r]);
  }
  return [...m.entries()];
}

function Picker({
  value,
  versions,
  onPick,
}: {
  value: string;
  versions: { id: string; label: string }[];
  onPick: (id: string) => void;
}) {
  return (
    <select value={value} onChange={(e) => onPick(e.target.value)} aria-label="Spec version">
      {versions.map((v) => (
        <option key={v.id} value={v.id}>
          {v.label}
        </option>
      ))}
    </select>
  );
}

function SpecPanel({
  specId,
  versions,
  onPick,
}: {
  specId: string;
  versions: { id: string; label: string }[];
  onPick: (id: string) => void;
}) {
  const spec = usePoll(() => api.spec(specId), [specId], false);
  const [open, setOpen] = useState<string>();
  const s = spec.data?.spec;
  const ep = s?.endpoints[0];
  return (
    <Panel title="Spec" actions={<Picker value={specId} versions={versions} onPick={onPick} />}>
      <ErrorNote error={spec.error} />
      {s && ep ? (
        <>
          <p className="hint">
            <span className="mono">
              {ep.method} {ep.path}
            </span>{" "}
            · {ep.rules.filter((r) => r.label === "confirmed").length} confirmed,{" "}
            {ep.rules.filter((r) => r.label === "inferred").length} inferred, {s.unresolved.length} unresolved. Inferred
            rules are the best surviving guess, not confirmed by the checker.
          </p>
          <div className="rule-groups">
            {groupByField(ep.rules).map(([field, rules]) => (
              <div key={field}>
                <div className="rule-group-head">{field}</div>
                {rules.map((r) => (
                  <div key={r.behavior_key} className="rule-card" onClick={() => setOpen(open === r.behavior_key ? undefined : r.behavior_key)}>
                    <div className="rule-card-head">
                      <span className="family" style={{ color: familyColor(r.family) }}>
                        {r.family}
                      </span>
                      {r.behavior_key.includes("@") ? <span className="dim small mono">@{r.behavior_key.split("@")[1]}</span> : null}
                      <span style={{ marginLeft: "auto" }}>
                        <Badge value={r.label} />
                      </span>
                    </div>
                    {open === r.behavior_key ? <JsonBlock value={r.rule} /> : <JsonInline value={r.rule} max={110} />}
                  </div>
                ))}
              </div>
            ))}
          </div>
          {s.unresolved.length ? (
            <>
              <h3>Unresolved</h3>
              <ul className="plain">
                {s.unresolved.map((u) => (
                  <li key={u.behavior_key}>
                    <Badge value="unresolved" /> <span className="mono small">{u.behavior_key}</span>{" "}
                    <span className="dim">{u.reason}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {s.notes.length ? (
            <>
              <h3>Notes</h3>
              <ul className="plain">
                {s.notes.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            </>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

const GROUPS = [
  { key: "category", label: "mismatch category" },
  { key: "rule_family", label: "rule family" },
  { key: "stratum", label: "stratum" },
];

function DiffPanel({
  specId,
  versions,
  onPick,
}: {
  specId: string;
  versions: { id: string; label: string }[];
  onPick: (id: string) => void;
}) {
  const [groupBy, setGroupBy] = useState("category");
  const diff = usePoll(() => api.diff(specId, groupBy), [specId, groupBy], false);
  const d = diff.data;
  const maxGroup = Math.max(1, ...(d?.groups.map((g) => g.total) ?? [1]));
  return (
    <Panel
      title="Compatibility"
      actions={
        <>
          <Picker value={specId} versions={versions} onPick={onPick} />
          <select value={groupBy} onChange={(e) => setGroupBy(e.target.value)} aria-label="Group by">
            {GROUPS.map((g) => (
              <option key={g.key} value={g.key}>
                by {g.label}
              </option>
            ))}
          </select>
        </>
      }
    >
      <ErrorNote error={diff.error} />
      {d ? (
        <>
          <div className="score">
            <Gauge value={d.matched} max={d.total} color={d.matched === d.total ? "#34d399" : "#38bdf8"} label={pct(d.matched, d.total)} />
            <span className="dim">
              {d.matched} / {d.total} agree on status and JSON body ({d.test_sets.join(", ")} inputs).
              {d.test_sets.includes("validation")
                ? " MIRROR generates the validation inputs itself, so they can't contain behavior it never found (a valid coupon code, say) and this score overestimates. Held-out agreement comes from `make demo` and the benchmark."
                : " This measures these inputs only; it is not a claim of full replication."}
            </span>
          </div>
          {d.groups.length === 0 ? <Empty>No mismatches.</Empty> : null}
          <div className="bars">
            {d.groups.map((g) => (
              <div key={g.key} className="bar-row">
                <span className="bar-label">{g.key}</span>
                <div className="bar-track">
                  {groupBy === "stratum" ? (
                    <>
                      <div className="bar bar-good" style={{ width: `${(g.matched / maxGroup) * 100}%` }} />
                      <div className="bar bar-bad" style={{ width: `${((g.total - g.matched) / maxGroup) * 100}%` }} />
                    </>
                  ) : (
                    <div className="bar bar-bad" style={{ width: `${(g.total / maxGroup) * 100}%` }} />
                  )}
                </div>
                <span className="bar-value mono">
                  {groupBy === "stratum" ? `${g.matched}/${g.total}` : `${g.total} mismatches`}
                </span>
              </div>
            ))}
          </div>
          {d.examples.length ? (
            <>
              <h3>Mismatches</h3>
              <table className="table">
                <thead>
                  <tr>
                    <th>request</th>
                    <th>where</th>
                    <th>target</th>
                    <th>replica</th>
                  </tr>
                </thead>
                <tbody>
                  {d.examples.map((ex, i) => {
                    const m = ex.mismatches[0];
                    return (
                      <tr key={ex.case_id ?? i}>
                        <td>
                          <JsonInline value={ex.request} max={70} />
                          <div className="small dim">
                            {ex.category} · {ex.rule_family}
                          </div>
                        </td>
                        <td className="mono small">{m?.path}</td>
                        <td>
                          <JsonInline value={m?.target} max={50} />
                        </td>
                        <td>
                          <JsonInline value={m?.replica} max={50} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}
