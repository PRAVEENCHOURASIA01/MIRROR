import { useFrame } from "@react-three/fiber";
import { type MutableRefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { prefersReducedMotion } from "../hooks";

export interface Replay {
  seqRef: MutableRefObject<number>; // fractional replay position, read every frame
  seq: number; // integer position, for the UI
  max: number;
  playing: boolean;
  speed: number;
  setPlaying: (p: boolean) => void;
  setSpeed: (s: number) => void;
  seek: (s: number) => void;
  report: (s: number) => void; // the render loop's integer position
}

/**
 * Replay position over experiment numbers 0..max. Starts at the end (the finished
 * state); press play to watch from the beginning. While the run is live and the
 * replay sits at the end, it follows new experiments.
 */
export function useReplay(max: number): Replay {
  const seqRef = useRef(max);
  const [seq, setSeq] = useState(max);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(12);
  const lastMax = useRef(max);

  useEffect(() => {
    // Follow a live run when parked at the end.
    if (seqRef.current >= lastMax.current - 0.5 && !playing) {
      seqRef.current = max;
      setSeq(max);
    }
    lastMax.current = max;
  }, [max, playing]);

  const seek = useCallback((s: number) => {
    seqRef.current = s;
    setSeq(Math.floor(s));
  }, []);

  const play = useCallback(
    (p: boolean) => {
      if (p && seqRef.current >= max - 0.01) seek(0);
      setPlaying(p);
    },
    [max, seek],
  );

  return { seqRef, seq, max, playing, speed, setPlaying: play, setSpeed, seek, report: setSeq };
}

/** Advances the replay inside the render loop; reports integer steps to React. */
export function ReplayClock({ replay }: { replay: Replay }) {
  const last = useRef(-1);
  useFrame((_, dt) => {
    if (replay.playing) {
      replay.seqRef.current = Math.min(replay.max, replay.seqRef.current + dt * replay.speed);
      if (replay.seqRef.current >= replay.max) replay.setPlaying(false);
    }
    const s = Math.floor(replay.seqRef.current);
    if (s !== last.current) {
      last.current = s;
      replay.report(s);
    }
  });
  return null;
}

const SPEEDS = [4, 12, 40];

export function ReplayBar({
  replay,
  series,
  marks,
  seriesLabel,
}: {
  replay: Replay;
  series?: Int32Array;
  marks?: number[];
  seriesLabel?: string;
}) {
  const { max, seq } = replay;
  const reduced = useMemo(prefersReducedMotion, []);
  const path = useMemo(() => {
    if (!series || series.length < 2) return "";
    const top = Math.max(1, ...series);
    const pts: string[] = [];
    const step = Math.max(1, Math.floor(series.length / 400));
    for (let i = 0; i < series.length; i += step) {
      pts.push(`${(i / Math.max(1, max)) * 1000},${40 - (series[i]! / top) * 36}`);
    }
    return `M0,40 L${pts.join(" L")} L${(Math.min(series.length - 1, max) / Math.max(1, max)) * 1000},40 Z`;
  }, [series, max]);

  return (
    <div className="replay">
      <button
        className="replay-play"
        onClick={() => replay.setPlaying(!replay.playing)}
        aria-label={replay.playing ? "Pause replay" : "Play replay"}
        title={reduced ? "Reduced motion is on: replay only plays when you press this" : undefined}
      >
        {replay.playing ? "❚❚" : "▶"}
      </button>
      <div className="replay-track">
        <svg className="replay-spark" viewBox="0 0 1000 40" preserveAspectRatio="none" aria-hidden>
          {path ? <path d={path} /> : null}
          {marks?.map((m) => (
            <line key={m} x1={(m / Math.max(1, max)) * 1000} x2={(m / Math.max(1, max)) * 1000} y1={0} y2={7} />
          ))}
          <line className="replay-head" x1={(seq / Math.max(1, max)) * 1000} x2={(seq / Math.max(1, max)) * 1000} y1={0} y2={40} />
        </svg>
        <input
          type="range"
          min={0}
          max={max}
          step={1}
          value={seq}
          aria-label="Replay position (experiment number)"
          onChange={(e) => {
            replay.setPlaying(false);
            replay.seek(Number(e.target.value));
          }}
        />
      </div>
      <div className="replay-meta">
        <span className="mono">
          #{seq}
          <span className="dim"> / {max}</span>
        </span>
        {seriesLabel ? <span className="dim small">{seriesLabel}</span> : null}
      </div>
      <div className="seg" role="group" aria-label="Replay speed">
        {SPEEDS.map((s) => (
          <button key={s} className={replay.speed === s ? "on" : ""} onClick={() => replay.setSpeed(s)}>
            {s}/s
          </button>
        ))}
      </div>
    </div>
  );
}
