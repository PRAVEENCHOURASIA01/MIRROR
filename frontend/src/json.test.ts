import { describe, expect, it } from "vitest";
import { ExactNumber, formatJson, num, parseExact, prettyJson } from "./json";

describe("parseExact", () => {
  it("keeps the observed text of numbers a double would change", () => {
    const v = parseExact('{"price": 2.50, "n": 3, "tiny": 1e-7, "neg": -0.0010}') as Record<string, unknown>;
    expect(v.n).toBe(3);
    expect(v.price).toBeInstanceOf(ExactNumber);
    expect(formatJson(v)).toBe('{"price": 2.50, "n": 3, "tiny": 1e-7, "neg": -0.0010}');
    expect(num(v.price)).toBe(2.5);
  });

  it("formats nested values and truncates long ones", () => {
    const v = parseExact('{"a": [1.10, {"b": "x"}], "c": null}');
    expect(formatJson(v)).toBe('{"a": [1.10, {"b": "x"}], "c": null}');
    expect(formatJson(v, 10)).toHaveLength(10);
    expect(prettyJson(v)).toBe('{"a": [1.10, {"b": "x"}], "c": null}');
  });
});
