/**
 * HTML labels pinned to 3D positions, without drei's <Html> (which mounts a separate
 * React root per label; tearing those down with the canvas threw `removeChild`
 * errors). Labels are ordinary elements in an overlay owned by the main React tree;
 * <LabelProjector> moves them every frame by projecting their 3D position.
 */

import { useFrame, useThree } from "@react-three/fiber";
import type { ReactNode, RefObject } from "react";
import * as THREE from "three";

export interface Label {
  id: string;
  position: [number, number, number];
  content: ReactNode;
  className?: string;
  /** Labels shrink with distance: scale = refDistance / distance, clamped. Omit for a fixed size. */
  refDistance?: number;
}

export function LabelLayer({ labels, layerRef }: { labels: Label[]; layerRef: RefObject<HTMLDivElement | null> }) {
  return (
    <div className="label-layer" ref={layerRef} aria-hidden>
      {labels.map((l) => (
        <div key={l.id} data-label={l.id} className={`label3d ${l.className ?? ""}`} style={{ opacity: 0 }}>
          {l.content}
        </div>
      ))}
    </div>
  );
}

const v = new THREE.Vector3();

export function LabelProjector({ labels, layerRef }: { labels: Label[]; layerRef: RefObject<HTMLDivElement | null> }) {
  const size = useThree((s) => s.size);
  useFrame(({ camera }) => {
    const layer = layerRef.current;
    if (!layer) return;
    const byId = new Map<string, HTMLElement>();
    for (const child of Array.from(layer.children)) {
      const id = (child as HTMLElement).dataset.label;
      if (id) byId.set(id, child as HTMLElement);
    }
    for (const l of labels) {
      const el = byId.get(l.id);
      if (!el) continue;
      v.set(l.position[0], l.position[1], l.position[2]);
      const distance = camera.position.distanceTo(v);
      v.project(camera);
      const onScreen = v.z < 1 && Math.abs(v.x) < 1.1 && Math.abs(v.y) < 1.1;
      const x = ((v.x + 1) / 2) * size.width;
      const y = ((1 - v.y) / 2) * size.height;
      const scale = l.refDistance ? Math.min(1.3, Math.max(0.55, l.refDistance / distance)) : 1;
      el.style.transform = `translate(${x}px, ${y}px) translate(-50%, -50%) scale(${scale})`;
      el.style.opacity = onScreen ? "1" : "0";
      el.style.zIndex = String(Math.round((1 - v.z) * 1000));
    }
  });
  return null;
}
