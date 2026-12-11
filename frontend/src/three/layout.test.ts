import { describe, expect, it } from "vitest";
import { parseExact } from "../json";
import {
  asNumber,
  ballPoint,
  census,
  layoutClusters,
  makeAxis,
  NON_NUMERIC,
  place,
  prng,
  profileFields,
  symlog,
  type Timeline,
} from "./layout";

describe("census", () => {
  it("counts alive and refuted hypotheses after each experiment", () => {
    const tl: Timeline = {
      max_seq: 4,
      statuses: ["proposed", "consistent", "confirmed", "refuted", "superseded"],
      behaviors: [{ key: "k", family: "f", field: "x", label: "confirmed" }],
      behavior: [0, 0, 0, 0],
      born: [1, 1, 2, 3],
      died: [null, 3, 2, null],
      status: [2, 3, 3, 4], // confirmed, refuted@3, refuted at birth, superseded
      llm: [0, 0, 0, 0],
    };
    const c = census(tl);
    expect([...c.born]).toEqual([0, 2, 3, 3, 3]);
    expect([...c.refuted]).toEqual([0, 0, 1, 2, 2]);
    expect([...c.alive]).toEqual([0, 2, 2, 1, 1]); // superseded never counted
  });
});

describe("layout", () => {
  it("is deterministic and keeps points inside their ball", () => {
    const a = prng(7);
    const b = prng(7);
    expect([a(), a(), a()]).toEqual([b(), b(), b()]);
    const r = prng(1);
    for (let i = 0; i < 500; i++) {
      const { offset, dir } = ballPoint(r, 2);
      expect(Math.hypot(...offset)).toBeLessThanOrEqual(2 + 1e-9);
      expect(Math.hypot(...dir)).toBeCloseTo(1, 9);
    }
  });

  it("stacks a field's behaviors without overlap and grows clusters with their counts", () => {
    const behaviors = [
      { key: "a", family: "range_min", field: "x", label: "confirmed" },
      { key: "b", family: "range_max", field: "x", label: "confirmed" },
      { key: "c", family: "lookup", field: "y", label: "inferred" },
    ];
    const [a, b, c] = layoutClusters(behaviors, [10, 1000, 1]);
    expect(a!.center[0]).toBeCloseTo(b!.center[0]);
    expect(Math.abs(a!.center[1] - b!.center[1])).toBeGreaterThanOrEqual(a!.radius + b!.radius);
    expect(b!.radius).toBeGreaterThan(a!.radius);
    expect(c!.center[0]).not.toBeCloseTo(a!.center[0]);
  });
});

describe("experiment space", () => {
  it("reads numbers, numeric strings and exact numbers; nothing else", () => {
    const v = parseExact('{"p": 2.50}') as { p: unknown };
    expect(asNumber(v.p)).toBe(2.5);
    expect(asNumber("20.0")).toBe(20);
    expect(asNumber("-1e3")).toBe(-1000);
    expect(asNumber("abc")).toBeNull();
    expect(asNumber(true)).toBeNull();
    expect(asNumber(null)).toBeNull();
    expect(asNumber("")).toBeNull();
  });

  it("profiles fields: numeric share and categories", () => {
    const p = profileFields([
      { a: 1, op: "add" },
      { a: "2", op: "sub" },
      { a: "x", op: "add", extra: true },
    ]);
    expect(p[0]).toMatchObject({ name: "a", numericShare: 2 / 3 });
    expect(p.find((f) => f.name === "op")!.categories).toEqual(["add", "sub"]); // by frequency
    const many = profileFields(Array.from({ length: 30 }, (_, i) => ({ t: i < 10 ? "gold" : `junk${i}` })));
    expect(many[0]!.categories).toHaveLength(10);
    expect(many[0]!.categories[0]).toBe("gold");
  });

  it("places values in the cube and non-numbers in their own lane", () => {
    const axis = makeAxis([-1000, 0, 1000], true);
    expect(place(axis, -1000)).toBeCloseTo(-5);
    expect(place(axis, 1000)).toBeCloseTo(5);
    expect(place(axis, 0)).toBeCloseTo(0);
    expect(place(axis, null)).toBe(NON_NUMERIC);
    expect(axis.ticks.map((t) => t.value)).toEqual([-1000, -100, -10, -1, 0, 1, 10, 100, 1000]);
    expect(symlog(-9)).toBeCloseTo(-1);
    const lin = makeAxis([0, 10], false);
    expect(lin.ticks.map((t) => t.value)).toEqual([0, 2, 4, 6, 8, 10]);
  });
});
