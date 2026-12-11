import type { SpecVersion } from "./api";

/** MIRROR's mark: an object and its reflection across a glowing axis. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 64 64" aria-hidden>
      <defs>
        <linearGradient id="bm-a" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#38bdf8" />
          <stop offset="1" stopColor="#a78bfa" />
        </linearGradient>
        <filter id="bm-glow">
          <feGaussianBlur stdDeviation="1.6" result="b" />
          <feMerge>
            <feMergeNode in="b" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>
      <path d="M29 8 L8 32 L29 56 Z" fill="url(#bm-a)" opacity="0.95" />
      <path d="M35 8 L56 32 L35 56 Z" fill="none" stroke="url(#bm-a)" strokeWidth="2" strokeDasharray="3 3" opacity="0.85" />
      <line x1="32" y1="4" x2="32" y2="60" stroke="#e0f2fe" strokeWidth="1.5" filter="url(#bm-glow)" />
    </svg>
  );
}

export function Gauge({ value, max, color = "#38bdf8", label }: { value: number; max: number; color?: string; label?: string }) {
  const r = 34;
  const c = 2 * Math.PI * r;
  const frac = max > 0 ? Math.min(1, value / max) : 0;
  return (
    <svg className="gauge" viewBox="0 0 84 84" role="img" aria-label={`${value} of ${max}`}>
      <circle className="gauge-track" cx="42" cy="42" r={r} fill="none" strokeWidth="7" />
      <circle
        className="gauge-arc"
        cx="42"
        cy="42"
        r={r}
        fill="none"
        stroke={color}
        strokeWidth="7"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={c * (1 - frac)}
        transform="rotate(-90 42 42)"
      />
      <text className="gauge-text" x="42" y="49" textAnchor="middle">
        {label ?? `${Math.round(frac * 100)}%`}
      </text>
    </svg>
  );
}

/**
 * Per spec version: validation agreement (line) over the number of confirmed /
 * inferred / unresolved rules (stacked bars). Versions without validation results
 * have no point on the line.
 */
export function LearningCurve({ versions }: { versions: SpecVersion[] }) {
  const W = 640;
  const H = 220;
  const pad = { l: 40, r: 40, t: 14, b: 28 };
  const n = versions.length;
  if (n === 0) return null;
  const x = (i: number) => pad.l + (n === 1 ? (W - pad.l - pad.r) / 2 : (i / (n - 1)) * (W - pad.l - pad.r));
  const y = (p: number) => pad.t + (1 - p) * (H - pad.t - pad.b);
  const maxRules = Math.max(1, ...versions.map((v) => v.confirmed + v.inferred + v.unresolved));
  const yr = (k: number) => (k / maxRules) * (H - pad.t - pad.b);
  const bw = Math.min(26, ((W - pad.l - pad.r) / Math.max(1, n)) * 0.55);
  const pts = versions
    .map((v, i) => (v.diff_total ? ([x(i), y(v.diff_matched / v.diff_total)] as const) : null))
    .filter((p): p is readonly [number, number] => p !== null);
  const line = pts.map(([px, py], i) => `${i ? "L" : "M"}${px},${py}`).join(" ");
  const area = pts.length ? `${line} L${pts[pts.length - 1]![0]},${y(0)} L${pts[0]![0]},${y(0)} Z` : "";
  return (
    <>
      <svg className="curve" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="Learning curve">
        <defs>
          <linearGradient id="curveFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#38bdf8" stopOpacity="0.35" />
            <stop offset="1" stopColor="#38bdf8" stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0, 0.25, 0.5, 0.75, 1].map((p) => (
          <g key={p}>
            <line className="axis" x1={pad.l} x2={W - pad.r} y1={y(p)} y2={y(p)} />
            <text className="label" x={pad.l - 6} y={y(p) + 4} textAnchor="end">
              {p * 100}%
            </text>
          </g>
        ))}
        {versions.map((v, i) => {
          const base = H - pad.b;
          const hc = yr(v.confirmed);
          const hi = yr(v.inferred);
          const hu = yr(v.unresolved);
          return (
            <g key={v.id}>
              <title>{`v${v.version}: ${v.confirmed} confirmed, ${v.inferred} inferred, ${v.unresolved} unresolved${v.diff_total ? `; validation ${v.diff_matched}/${v.diff_total}` : ""}`}</title>
              <rect className="bar-c" x={x(i) - bw / 2} y={base - hc} width={bw} height={hc} rx="2" />
              <rect className="bar-i" x={x(i) - bw / 2} y={base - hc - hi} width={bw} height={hi} rx="2" />
              <rect className="bar-u" x={x(i) - bw / 2} y={base - hc - hi - hu} width={bw} height={hu} rx="2" />
              <text className="label" x={x(i)} y={H - 8} textAnchor="middle">
                v{v.version}
              </text>
            </g>
          );
        })}
        <text className="label" x={W - pad.r + 6} y={pad.t + 8}>
          {maxRules}
        </text>
        <text className="label" x={W - pad.r + 6} y={H - pad.b}>
          0
        </text>
        {area ? <path className="area" d={area} /> : null}
        {line ? <path className="line" d={line} /> : null}
        {pts.map(([px, py], i) => (
          <circle key={i} className="pt" cx={px} cy={py} r="4" />
        ))}
      </svg>
      <div className="chart-legend">
        <span>
          <i style={{ background: "#38bdf8" }} />
          validation agreement (left axis)
        </span>
        <span>
          <i style={{ background: "rgba(52,211,153,.7)" }} />
          confirmed
        </span>
        <span>
          <i style={{ background: "rgba(251,191,36,.7)" }} />
          inferred
        </span>
        <span>
          <i style={{ background: "rgba(251,113,133,.7)" }} />
          unresolved (rules, right axis)
        </span>
      </div>
    </>
  );
}
