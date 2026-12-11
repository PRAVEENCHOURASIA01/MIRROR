import { OrbitControls } from "@react-three/drei";
import { Canvas, type ThreeEvent, useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import type { Experiment } from "../api";
import { Badge, ErrorNote, JsonBlock, JsonInline } from "../components";
import { prefersReducedMotion, useAllExperiments, webglAvailable } from "../hooks";
import { num } from "../json";
import { asNumber, type Axis, familyColor, makeAxis, NON_NUMERIC, place, profileFields, statusColor } from "./layout";
import { type Label, LabelLayer, LabelProjector } from "./labels";
import { type Replay, ReplayBar, ReplayClock, useReplay } from "./replay";
import { experimentFragment, experimentVertex } from "./shaders";

const SEQ = "experiment #";
const SCORE = "score";
const CATEGORY_COLORS = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#a78bfa", "#2dd4bf", "#fb7185", "#facc15", "#60a5fa", "#4ade80", "#f0abfc", "#fdba74"];

export default function ExperimentSpace({ runId, live }: { runId: string; live: boolean }) {
  const exps = useAllExperiments(runId, live);
  if (!webglAvailable()) return <div className="empty">This view needs WebGL, which this browser doesn't provide.</div>;
  if (exps.error) return <ErrorNote error={exps.error} />;
  if (!exps.loaded && exps.items.length === 0) return <div className="loading">Loading experiments…</div>;
  if (exps.items.length === 0) return <div className="empty">No experiments yet.</div>;
  return <Scene key={runId} experiments={exps.items} />;
}

function value(e: Experiment, field: string): number | null {
  if (field === SEQ) return e.seq;
  if (field === SCORE) {
    const s = num(e.score);
    return Number.isNaN(s) ? null : s;
  }
  const req = e.request;
  if (!req || typeof req !== "object" || Array.isArray(req)) return null;
  return asNumber((req as Record<string, unknown>)[field]);
}

function Scene({ experiments }: { experiments: Experiment[] }) {
  const max = experiments[experiments.length - 1]?.seq ?? 0;
  const replay = useReplay(max);
  const seq = replay.seq;
  const profile = useMemo(() => profileFields(experiments.map((e) => e.request)), [experiments]);
  const numeric = profile.filter((f) => f.numericShare >= 0.25).map((f) => f.name);
  const options = [...numeric, SEQ, SCORE];
  const categorical = profile.filter((f) => f.categories.length >= 2).map((f) => f.name);

  const [x, setX] = useState(numeric[0] ?? SEQ);
  const [y, setY] = useState(numeric[1] ?? SCORE);
  const [z, setZ] = useState(numeric[2] ?? (numeric[0] && numeric[1] ? SEQ : SCORE));
  const [colorBy, setColorBy] = useState("response");
  const [log, setLog] = useState(true);
  const [hover, setHover] = useState<{ e: Experiment; px: number; py: number } | null>(null);
  const [selected, setSelected] = useState<Experiment | null>(null);
  const reduced = useMemo(prefersReducedMotion, []);
  const [inside, setInside] = useState(false); // rotation pauses under the pointer

  const axes = useMemo(() => {
    const mk = (f: string) => makeAxis(experiments.map((e) => value(e, f)).filter((v): v is number => v !== null), log && f !== SEQ && f !== SCORE);
    return { x: mk(x), y: mk(y), z: mk(z) };
  }, [experiments, x, y, z, log]);

  const layer = useRef<HTMLDivElement>(null);
  const labels = useMemo(() => frameLabels(axes, { x, y, z }), [axes, x, y, z]);

  const colorOf = useMemo(() => {
    if (colorBy === "response") return (e: Experiment) => statusColor(e.response_status);
    if (colorBy === "family") return (e: Experiment) => familyColor(e.category ?? "");
    if (colorBy === "surprising") return (e: Experiment) => (e.surprising ? "#fb923c" : "#334155");
    const cats = profile.find((f) => f.name === colorBy)?.categories ?? [];
    return (e: Experiment) => {
      const v = (e.request as Record<string, unknown> | null)?.[colorBy];
      const i = typeof v === "string" ? cats.indexOf(v) : -1;
      return i >= 0 ? CATEGORY_COLORS[i % CATEGORY_COLORS.length]! : "#475569";
    };
  }, [colorBy, profile]);

  const legend = useMemo(() => {
    if (colorBy === "response") return [["2xx accepted", "#34d399"], ["4xx rejected", "#fbbf24"], ["5xx / error", "#f43f5e"]];
    if (colorBy === "surprising") return [["surprising", "#fb923c"], ["predicted", "#334155"]];
    if (colorBy === "family") {
      const fams = [...new Set(experiments.map((e) => e.category ?? ""))].filter(Boolean).sort();
      return fams.map((f) => [f, familyColor(f)]);
    }
    const cats = profile.find((f) => f.name === colorBy)?.categories ?? [];
    return [...cats.map((c, i) => [c, CATEGORY_COLORS[i % CATEGORY_COLORS.length]!]), ["other / missing", "#475569"]];
  }, [colorBy, experiments, profile]);

  // Information per experiment (smoothed), for the replay bar: how much each experiment was expected to teach.
  const series = useMemo(() => {
    const s = new Int32Array(max + 1);
    let avg = 0;
    for (const e of experiments) {
      const v = num(e.score);
      avg = avg * 0.85 + (Number.isNaN(v) ? 0 : v) * 0.15;
      s[e.seq] = Math.round(avg * 1000);
    }
    for (let i = 1; i <= max; i++) if (s[i] === 0) s[i] = s[i - 1]!;
    return s;
  }, [experiments, max]);
  const surprises = useMemo(() => experiments.filter((e) => e.surprising).map((e) => e.seq), [experiments]);

  return (
    <div className="stage" onPointerEnter={() => setInside(true)} onPointerLeave={() => setInside(false)}>
      <Canvas
        camera={{ position: [17, 11, 21], fov: 45 }}
        dpr={[1, 2]}
        raycaster={{ params: { Points: { threshold: 0.25 }, Mesh: {}, Line: { threshold: 1 }, LOD: {}, Sprite: {} } }}
        onPointerMissed={() => setSelected(null)}
      >
        <color attach="background" args={["#04060c"]} />
        <fog attach="fog" args={["#04060c", 28, 60]} />
        <ReplayClock replay={replay} />
        <Frame />
        <LabelProjector labels={labels} layerRef={layer} />
        <ExperimentPoints
          experiments={experiments}
          axes={axes}
          fields={{ x, y, z }}
          colorOf={colorOf}
          replay={replay}
          hoverSeq={hover?.e.seq ?? -1}
          selectedSeq={selected?.seq ?? -1}
          onHover={setHover}
          onSelect={setSelected}
        />
        <OrbitControls makeDefault enableDamping dampingFactor={0.08} autoRotate={!reduced && !inside && !selected && !replay.playing} autoRotateSpeed={0.4} maxDistance={50} minDistance={3} />
      </Canvas>
      <LabelLayer labels={labels} layerRef={layer} />

      <div className="hud hud-tl">
        <div className="hud-title">Experiment space</div>
        <div className="hud-sub">
          Every request MIRROR sent, placed by its input values. Clusters show where it probed: boundaries,
          thresholds, types. Hollow rings had a value that isn't a number (they sit in the lane outside the cube).
        </div>
        <div className="controls">
          <AxisPicker label="X" value={x} options={options} onChange={setX} />
          <AxisPicker label="Y" value={y} options={options} onChange={setY} />
          <AxisPicker label="Z" value={z} options={options} onChange={setZ} />
          <label className="ctl">
            colour
            <select value={colorBy} onChange={(e) => setColorBy(e.target.value)}>
              <option value="response">response status</option>
              <option value="family">behavior family</option>
              <option value="surprising">surprising</option>
              {categorical.map((c) => (
                <option key={c} value={c}>
                  field: {c}
                </option>
              ))}
            </select>
          </label>
          <label className="check">
            <input type="checkbox" checked={log} onChange={(e) => setLog(e.target.checked)} /> log scale
          </label>
        </div>
      </div>

      <div className="hud hud-tr legend">
        {legend.map(([label, color]) => (
          <div key={label} className="legend-row">
            <span className="dot" style={{ background: color, boxShadow: `0 0 8px ${color}` }} /> {label}
          </div>
        ))}
        <div className="legend-row">
          <span className="dot dot-halo" /> surprising (halo)
        </div>
        <div className="dim small">size = expected information</div>
      </div>

      {hover && !selected ? (
        <div className="tooltip" style={{ left: hover.px + 16, top: hover.py + 12 }}>
          <ExperimentCard e={hover.e} compact />
        </div>
      ) : null}

      {selected ? (
        <aside className="drawer">
          <button className="drawer-close" onClick={() => setSelected(null)} aria-label="Close">
            ×
          </button>
          <ExperimentCard e={selected} />
        </aside>
      ) : null}

      <div className="hud hud-bottom">
        <ReplayBar replay={replay} series={series} marks={surprises} seriesLabel={`information per experiment (smoothed) · showing #1–#${seq}`} />
      </div>
    </div>
  );
}

function AxisPicker({ label, value, options, onChange }: { label: string; value: string; options: string[]; onChange: (v: string) => void }) {
  return (
    <label className="ctl">
      {label}
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map((o) => (
          <option key={o}>{o}</option>
        ))}
      </select>
    </label>
  );
}

function ExperimentCard({ e, compact }: { e: Experiment; compact?: boolean }) {
  const parts = e.behavior_key?.split("::") ?? [];
  return (
    <div className="xcard">
      <div className="xcard-head">
        <span className="mono">#{e.seq}</span>
        <span style={{ color: familyColor(e.category ?? "") }}>{parts.slice(1).join(" · ") || e.category}</span>
        <span className="mono" style={{ color: statusColor(e.response_status) }}>
          {e.response_status ?? "error"}
        </span>
        {e.surprising ? <Badge value="surprising" tone="warn" /> : null}
      </div>
      <div className="xcard-reason">{e.reason}</div>
      {compact ? (
        <JsonInline value={e.request} max={110} />
      ) : (
        <>
          <h3>request</h3>
          <JsonBlock value={e.request} />
          <h3>response</h3>
          <JsonBlock value={e.response} />
          <div className="dim small">
            score {Number.isNaN(num(e.score)) ? "n/a" : num(e.score).toFixed(3)} · scorer {e.scorer ?? "n/a"} · {e.hypotheses} hypotheses in play
          </div>
        </>
      )}
    </div>
  );
}

function ExperimentPoints({
  experiments,
  axes,
  fields,
  colorOf,
  replay,
  hoverSeq,
  selectedSeq,
  onHover,
  onSelect,
}: {
  experiments: Experiment[];
  axes: { x: Axis; y: Axis; z: Axis };
  fields: { x: string; y: string; z: string };
  colorOf: (e: Experiment) => string;
  replay: Replay;
  hoverSeq: number;
  selectedSeq: number;
  onHover: (h: { e: Experiment; px: number; py: number } | null) => void;
  onSelect: (e: Experiment) => void;
}) {
  const size = useThree((s) => s.size);
  const dpr = useThree((s) => s.viewport.dpr);
  const geometry = useMemo(() => {
    const n = experiments.length;
    const pos = new Float32Array(n * 3);
    const color = new Float32Array(n * 3);
    const seq = new Float32Array(n);
    const sz = new Float32Array(n);
    const surprise = new Float32Array(n);
    const odd = new Float32Array(n);
    const c3 = new THREE.Color();
    experiments.forEach((e, i) => {
      const vx = value(e, fields.x);
      const vy = value(e, fields.y);
      const vz = value(e, fields.z);
      pos.set([place(axes.x, vx), place(axes.y, vy), place(axes.z, vz)], i * 3);
      c3.set(colorOf(e));
      color.set([c3.r, c3.g, c3.b], i * 3);
      seq[i] = e.seq;
      const score = num(e.score);
      sz[i] = 4 + Math.min(1.5, Number.isNaN(score) ? 0 : score) * 5;
      surprise[i] = e.surprising ? 1 : 0;
      odd[i] = vx === null || vy === null || vz === null ? 1 : 0;
    });
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setAttribute("aColor", new THREE.BufferAttribute(color, 3));
    g.setAttribute("aSeq", new THREE.BufferAttribute(seq, 1));
    g.setAttribute("aSize", new THREE.BufferAttribute(sz, 1));
    g.setAttribute("aSurprise", new THREE.BufferAttribute(surprise, 1));
    g.setAttribute("aOdd", new THREE.BufferAttribute(odd, 1));
    g.computeBoundingSphere();
    return g;
  }, [experiments, axes, fields, colorOf]);
  useEffect(() => () => geometry.dispose(), [geometry]);

  const material = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: experimentVertex,
        fragmentShader: experimentFragment,
        transparent: true,
        depthWrite: false,
        blending: THREE.NormalBlending,
        uniforms: { uSeq: { value: 0 }, uPixel: { value: 1 }, uTime: { value: 0 }, uHover: { value: -1 }, uSelected: { value: -1 } },
      }),
    [],
  );
  useEffect(() => () => material.dispose(), [material]);

  useFrame((state) => {
    const u = material.uniforms;
    u.uSeq!.value = replay.seqRef.current;
    u.uTime!.value = state.clock.elapsedTime;
    u.uPixel!.value = (dpr * size.height) / 900;
    u.uHover!.value = hoverSeq;
    u.uSelected!.value = selectedSeq;
  });

  const pick = (ev: ThreeEvent<PointerEvent | MouseEvent>): Experiment | null => {
    // The nearest visible point along the ray (points not yet replayed can't be picked).
    for (const hit of ev.intersections) {
      if (hit.object !== ev.object || hit.index === undefined) continue;
      const e = experiments[hit.index];
      if (e && e.seq <= replay.seqRef.current + 0.001) return e;
    }
    return null;
  };

  return (
    <points
      geometry={geometry}
      material={material}
      frustumCulled={false}
      onPointerMove={(ev) => {
        ev.stopPropagation();
        const e = pick(ev);
        const rect = (ev.nativeEvent.target as HTMLElement).getBoundingClientRect();
        onHover(e ? { e, px: ev.nativeEvent.clientX - rect.left, py: ev.nativeEvent.clientY - rect.top } : null);
        document.body.style.cursor = e ? "pointer" : "";
      }}
      onPointerOut={() => {
        onHover(null);
        document.body.style.cursor = "";
      }}
      onClick={(ev) => {
        ev.stopPropagation();
        const e = pick(ev);
        if (e) onSelect(e);
      }}
    />
  );
}

const H = 5;

function frameLabels(axes: { x: Axis; y: Axis; z: Axis }, names: { x: string; y: string; z: string }): Label[] {
  const at = (axis: Axis, v: number) => ((axis.transform(v) - axis.min) / (axis.max - axis.min)) * 2 * H - H;
  const tick = (id: string, position: [number, number, number], text: string, cls = "tick"): Label => ({
    id,
    position,
    content: <span className={cls}>{text}</span>,
    refDistance: 26,
  });
  return [
    ...axes.x.ticks.map((t) => tick(`x${t.value}`, [at(axes.x, t.value), -H - 0.5, H + 0.3], t.label)),
    ...axes.y.ticks.map((t) => tick(`y${t.value}`, [-H - 0.4, at(axes.y, t.value), H + 0.3], t.label)),
    ...axes.z.ticks.map((t) => tick(`z${t.value}`, [H + 0.5, -H - 0.5, at(axes.z, t.value)], t.label)),
    tick("name-x", [0, -H - 1.4, H + 0.6], names.x, "axis-name x"),
    tick("name-y", [-H - 1.6, 0, H + 0.6], names.y, "axis-name y"),
    tick("name-z", [H + 1.6, -H - 0.8, 0], names.z, "axis-name z"),
    tick("lane", [NON_NUMERIC, H + 0.6, 0], "not a number", "tick lane"),
  ];
}

function Frame() {
  const box = useMemo(() => new THREE.EdgesGeometry(new THREE.BoxGeometry(2 * H, 2 * H, 2 * H)), []);
  useEffect(() => () => box.dispose(), [box]);
  return (
    <group>
      <lineSegments geometry={box}>
        <lineBasicMaterial color="#1e3a5f" transparent opacity={0.9} />
      </lineSegments>
      <gridHelper args={[2 * H, 10, "#12304d", "#0b1a2b"]} position={[0, -H, 0]} />
      {/* the lane where non-numeric values are drawn, one slab per axis */}
      <mesh position={[NON_NUMERIC, 0, 0]} rotation={[0, Math.PI / 2, 0]}>
        <planeGeometry args={[2 * H, 2 * H]} />
        <meshBasicMaterial color="#f472b6" transparent opacity={0.025} side={THREE.DoubleSide} depthWrite={false} />
      </mesh>
    </group>
  );
}
