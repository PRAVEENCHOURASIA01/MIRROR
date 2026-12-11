import { OrbitControls, Stars } from "@react-three/drei";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { api, type Experiment, usePoll } from "../api";
import { Badge, ErrorNote } from "../components";
import { prefersReducedMotion, useAllExperiments, webglAvailable } from "../hooks";
import { BehaviorDetailPanel } from "../views/Hypotheses";
import { ballPoint, census, type Cluster, familyColor, fieldAnchors, hashString, layoutClusters, prng, type Timeline } from "./layout";
import { type Label, LabelLayer, LabelProjector } from "./labels";
import { type Replay, ReplayBar, ReplayClock, useReplay } from "./replay";
import { hypothesisVertex, pointFragment } from "./shaders";

const KIND = { alive: 0, refuted: 1, superseded: 2, confirmed: 3 };

export default function HypothesisSpace({ runId, live }: { runId: string; live: boolean }) {
  const tl = usePoll(() => api.timeline(runId), [runId], live);
  const exps = useAllExperiments(runId, live);
  if (!webglAvailable()) return <div className="empty">This view needs WebGL, which this browser doesn't provide.</div>;
  if (tl.error) return <ErrorNote error={tl.error} />;
  if (!tl.data) return <div className="loading">Loading the hypothesis space…</div>;
  if (tl.data.born.length === 0) return <div className="empty">No hypotheses yet. They appear after the first round.</div>;
  return <Scene key={runId} timeline={tl.data} experiments={exps.items} runId={runId} live={live} />;
}

function Scene({ timeline, experiments, runId, live }: { timeline: Timeline; experiments: Experiment[]; runId: string; live: boolean }) {
  const replay = useReplay(timeline.max_seq);
  const seq = replay.seq;
  const [hovered, setHovered] = useState<number | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [showDead, setShowDead] = useState(true);
  const reduced = useMemo(prefersReducedMotion, []);
  const [inside, setInside] = useState(false); // rotation pauses under the pointer

  const counts = useMemo(() => {
    const c = new Array(timeline.behaviors.length).fill(0) as number[];
    for (const b of timeline.behavior) c[b] = (c[b] ?? 0) + 1;
    return c;
  }, [timeline]);
  const clusters = useMemo(() => layoutClusters(timeline.behaviors, counts), [timeline, counts]);
  const byKey = useMemo(() => new Map(clusters.map((c) => [c.key, c])), [clusters]);
  const pop = useMemo(() => census(timeline), [timeline]);
  // Frame the whole structure: distance from the ring radius and the stack height.
  const home = useMemo(() => {
    const ring = Math.max(6, ...clusters.map((c) => Math.hypot(c.center[0], c.center[2]) + c.radius));
    const tall = Math.max(4, ...clusters.map((c) => Math.abs(c.center[1]) + c.radius));
    const d = Math.max(ring * 2.1, tall * 2.6);
    return new THREE.Vector3(0, d * 0.42, d);
  }, [clusters]);
  const bySeq = useMemo(() => new Map(experiments.map((e) => [e.seq, e])), [experiments]);
  const surprises = useMemo(() => experiments.filter((e) => e.surprising).map((e) => e.seq), [experiments]);

  const layer = useRef<HTMLDivElement>(null);
  const labels = useMemo<Label[]>(() => {
    const out: Label[] = fieldAnchors(clusters).map((a) => ({
      id: `field:${a.field}`,
      position: a.position,
      content: <span className="field3d">{a.field}</span>,
      refDistance: home.length() * 0.9,
    }));
    for (const i of new Set([hovered, selected])) {
      if (i === null) continue;
      const c = clusters[i]!;
      const color = familyColor(c.family);
      out.push({
        id: `tag:${c.key}`,
        position: [c.center[0], c.center[1] + c.radius + 0.7, c.center[2]],
        content: (
          <div className="tag3d" style={{ borderColor: color }}>
            <b style={{ color }}>{c.family}</b> <span className="mono">{c.field || "(request)"}</span>
            <div className="tag3d-sub">
              {c.count.toLocaleString()} candidates · {c.label}
            </div>
          </div>
        ),
      });
    }
    return out;
  }, [clusters, hovered, selected, home]);
  const current = bySeq.get(seq);
  const active = current?.behavior_key ? (byKey.get(current.behavior_key) ?? null) : null;
  const at = Math.min(seq, pop.alive.length - 1);
  const focus = selected ?? hovered;

  return (
    <div className="stage" onPointerEnter={() => setInside(true)} onPointerLeave={() => setInside(false)}>
      <Canvas camera={{ position: [home.x, home.y, home.z], fov: 48, far: 400 }} dpr={[1, 2]} gl={{ antialias: true }}>
        <color attach="background" args={["#04060c"]} />
        <fog attach="fog" args={["#04060c", home.length() * 1.2, home.length() * 2.6]} />
        <Stars radius={home.length() * 2.2} depth={60} count={3000} factor={4} fade speed={reduced ? 0 : 0.4} />
        <ReplayClock replay={replay} />
        <Points timeline={timeline} clusters={clusters} replay={replay} showDead={showDead} focus={focus} />
        <Floor clusters={clusters} />
        {clusters.map((c) => (
          <ClusterHandle
            key={c.key}
            cluster={c}
            hovered={hovered === c.index}
            selected={selected === c.index}
            onHover={(h) => setHovered(h ? c.index : (prev) => (prev === c.index ? null : prev))}
            onSelect={() => setSelected(selected === c.index ? null : c.index)}
          />
        ))}
        {active ? <ActiveRing cluster={active} /> : null}
        <LabelProjector labels={labels} layerRef={layer} />
        <CameraRig target={selected !== null ? clusters[selected]! : null} home={home} />
        <OrbitControls makeDefault enableDamping dampingFactor={0.08} autoRotate={!reduced && !inside && selected === null && !replay.playing} autoRotateSpeed={0.35} maxDistance={home.length() * 2} minDistance={3} />
      </Canvas>
      <LabelLayer labels={labels} layerRef={layer} />

      <div className="hud hud-tl">
        <div className="hud-title">Hypothesis space</div>
        <div className="hud-sub">
          Each point is a candidate rule; each cloud is one behavior, stacked by the field it describes. Play the
          run to watch experiments refute candidates.
        </div>
        <div className="stats">
          <Stat label="alive" value={pop.alive[at] ?? 0} tone="cyan" />
          <Stat label="refuted" value={pop.refuted[at] ?? 0} tone="red" />
          <Stat label="proposed" value={pop.born[at] ?? 0} tone="dim" />
        </div>
      </div>

      <div className="hud hud-tr legend">
        <div className="legend-row">
          <span className="dot dot-alive" /> surviving candidate
        </div>
        <div className="legend-row">
          <span className="dot dot-refuted" /> refuted by an experiment
        </div>
        <div className="legend-row">
          <span className="dot dot-confirmed" /> confirmed (at the end)
        </div>
        <div className="legend-row">
          <span className="dot dot-llm" /> proposed by the LLM
        </div>
        <label className="check">
          <input type="checkbox" checked={showDead} onChange={(e) => setShowDead(e.target.checked)} /> show refuted dust
        </label>
        <div className="dim small">drag to orbit · scroll to zoom · click a cloud</div>
      </div>

      {current ? (
        <div className="hud hud-bl now">
          <div className="now-head">
            <span className="mono">#{current.seq}</span>
            <span className="now-family" style={{ color: familyColor(current.category ?? "") }}>
              {current.behavior_key?.split("::").slice(1).join(" · ") ?? current.category}
            </span>
            {current.surprising ? <Badge value="surprising" tone="warn" /> : null}
          </div>
          <div className="now-reason">{current.reason}</div>
        </div>
      ) : null}

      {selected !== null ? (
        <aside className="drawer">
          <button className="drawer-close" onClick={() => setSelected(null)} aria-label="Close">
            ×
          </button>
          <BehaviorDetailPanel runId={runId} behaviorKey={clusters[selected]!.key} live={live} />
        </aside>
      ) : null}

      <div className="hud hud-bottom">
        <ReplayBar replay={replay} series={pop.alive} marks={surprises} seriesLabel="surviving candidates over time · ticks: surprising experiments" />
      </div>
    </div>
  );
}

function Stat({ label, value, tone }: { label: string; value: number; tone: string }) {
  return (
    <div className={`stat stat-${tone}`}>
      <div className="stat-value">{value.toLocaleString()}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

function Points({
  timeline,
  clusters,
  replay,
  showDead,
  focus,
}: {
  timeline: Timeline;
  clusters: Cluster[];
  replay: Replay;
  showDead: boolean;
  focus: number | null;
}) {
  const size = useThree((s) => s.size);
  const dpr = useThree((s) => s.viewport.dpr);
  const geometry = useMemo(() => {
    const n = timeline.born.length;
    const pos = new Float32Array(n * 3);
    const dir = new Float32Array(n * 3);
    const color = new Float32Array(n * 3);
    const born = new Float32Array(n);
    const died = new Float32Array(n);
    const kind = new Float32Array(n);
    const llm = new Float32Array(n);
    const cluster = new Float32Array(n);
    const st = timeline.statuses;
    const c3 = new THREE.Color();
    const rands = clusters.map((c) => prng(hashString(c.key)));
    for (let i = 0; i < n; i++) {
      const b = timeline.behavior[i]!;
      const cl = clusters[b]!;
      const { offset, dir: d } = ballPoint(rands[b]!, cl.radius);
      pos.set([cl.center[0] + offset[0], cl.center[1] + offset[1], cl.center[2] + offset[2]], i * 3);
      dir.set(d, i * 3);
      c3.set(familyColor(cl.family));
      color.set([c3.r, c3.g, c3.b], i * 3);
      born[i] = timeline.born[i]!;
      died[i] = timeline.died[i] ?? -1;
      const s = st[timeline.status[i]!];
      kind[i] = s === "refuted" ? KIND.refuted : s === "superseded" ? KIND.superseded : s === "confirmed" ? KIND.confirmed : KIND.alive;
      llm[i] = timeline.llm[i]!;
      cluster[i] = b;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setAttribute("aDir", new THREE.BufferAttribute(dir, 3));
    g.setAttribute("aColor", new THREE.BufferAttribute(color, 3));
    g.setAttribute("aBorn", new THREE.BufferAttribute(born, 1));
    g.setAttribute("aDied", new THREE.BufferAttribute(died, 1));
    g.setAttribute("aKind", new THREE.BufferAttribute(kind, 1));
    g.setAttribute("aLlm", new THREE.BufferAttribute(llm, 1));
    g.setAttribute("aCluster", new THREE.BufferAttribute(cluster, 1));
    g.computeBoundingSphere();
    return g;
  }, [timeline, clusters]);
  useEffect(() => () => geometry.dispose(), [geometry]);

  const material = useMemo(
    () =>
      new THREE.ShaderMaterial({
        vertexShader: hypothesisVertex,
        fragmentShader: pointFragment,
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
        uniforms: {
          uSeq: { value: 0 },
          uTime: { value: 0 },
          uPixel: { value: 1 },
          uShowDead: { value: 1 },
          uEnd: { value: 1 },
          uFocus: { value: -1 },
        },
      }),
    [],
  );
  useEffect(() => () => material.dispose(), [material]);

  useFrame((state) => {
    const u = material.uniforms;
    u.uSeq!.value = replay.seqRef.current;
    u.uTime!.value = state.clock.elapsedTime;
    u.uPixel!.value = (dpr * size.height) / 900;
    u.uShowDead!.value = showDead ? 1 : 0;
    u.uEnd!.value = replay.seqRef.current >= replay.max - 0.01 ? 1 : 0;
    u.uFocus!.value = focus ?? -1;
  });

  return <points geometry={geometry} material={material} frustumCulled={false} />;
}

function ClusterHandle({
  cluster,
  hovered,
  selected,
  onHover,
  onSelect,
}: {
  cluster: Cluster;
  hovered: boolean;
  selected: boolean;
  onHover: (h: boolean) => void;
  onSelect: () => void;
}) {
  const color = familyColor(cluster.family);
  return (
    <group position={cluster.center}>
      <mesh
        onPointerOver={(e) => {
          e.stopPropagation();
          onHover(true);
          document.body.style.cursor = "pointer";
        }}
        onPointerOut={() => {
          onHover(false);
          document.body.style.cursor = "";
        }}
        onClick={(e) => {
          e.stopPropagation();
          onSelect();
        }}
      >
        <sphereGeometry args={[cluster.radius * 1.15, 16, 12]} />
        <meshBasicMaterial color={color} transparent opacity={hovered || selected ? 0.09 : 0.025} depthWrite={false} />
      </mesh>
      {hovered || selected ? (
        <mesh>
          <sphereGeometry args={[cluster.radius * 1.2, 24, 16]} />
          <meshBasicMaterial color={color} wireframe transparent opacity={0.22} />
        </mesh>
      ) : null}
    </group>
  );
}

function ActiveRing({ cluster }: { cluster: Cluster }) {
  const ref = useRef<THREE.Mesh>(null);
  useFrame((state) => {
    if (!ref.current) return;
    const t = state.clock.elapsedTime;
    ref.current.lookAt(state.camera.position);
    const s = 1 + 0.08 * Math.sin(t * 6);
    ref.current.scale.setScalar(s);
  });
  return (
    <mesh ref={ref} position={cluster.center}>
      <ringGeometry args={[cluster.radius * 1.25, cluster.radius * 1.32, 64]} />
      <meshBasicMaterial color="#e0f2fe" transparent opacity={0.75} side={THREE.DoubleSide} depthWrite={false} />
    </mesh>
  );
}

function Floor({ clusters }: { clusters: Cluster[] }) {
  const anchors = useMemo(() => fieldAnchors(clusters), [clusters]);
  const ringR = Math.max(...clusters.map((c) => Math.hypot(c.center[0], c.center[2])), 6);
  const floorY = Math.min(...anchors.map((a) => a.position[1])) - 0.4;
  return (
    <group>
      <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, floorY, 0]}>
        <ringGeometry args={[ringR - 0.05, ringR + 0.05, 128]} />
        <meshBasicMaterial color="#1e3a5f" transparent opacity={0.8} side={THREE.DoubleSide} />
      </mesh>
      <gridHelper args={[ringR * 3, 30, "#0f2236", "#0b1726"]} position={[0, floorY - 0.01, 0]} />
      {anchors.map((a) => (
        <group key={a.field}>
          <mesh position={[a.position[0], (a.position[1] + floorY) / 2 + 0.2, a.position[2]]}>
            <cylinderGeometry args={[0.02, 0.02, Math.max(0.1, a.position[1] - floorY + 0.4), 6]} />
            <meshBasicMaterial color="#1e3a5f" />
          </mesh>
        </group>
      ))}
    </group>
  );
}

/** Glides the orbit target (and camera) to the selected cluster, or back to the centre. */
function CameraRig({ target, home }: { target: Cluster | null; home: THREE.Vector3 }) {
  const controls = useThree((s) => s.controls) as unknown as { target: THREE.Vector3 } | null;
  const camera = useThree((s) => s.camera);
  const goal = useRef<{ target: THREE.Vector3; camera: THREE.Vector3 } | null>(null);
  useEffect(() => {
    if (target) {
      const c = new THREE.Vector3(...target.center);
      const out = c.clone().setY(0).normalize().multiplyScalar(target.radius * 6 + 6);
      goal.current = { target: c, camera: c.clone().add(out).add(new THREE.Vector3(0, target.radius * 2 + 2, 0)) };
    } else {
      goal.current = { target: new THREE.Vector3(0, 0, 0), camera: camera.position.clone().setLength(home.length()) };
    }
  }, [target, camera, home]);
  useFrame(() => {
    const g = goal.current;
    if (!g || !controls) return;
    controls.target.lerp(g.target, 0.08);
    camera.position.lerp(g.camera, 0.06);
    if (controls.target.distanceTo(g.target) < 0.01 && camera.position.distanceTo(g.camera) < 0.05) goal.current = null;
  });
  return null;
}
