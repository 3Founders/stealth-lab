// The wheel's speed curve (lib/chat/wheel.ts): one notch moves one notch, a run of notches in one direction builds up
// to three, and a pause or a change of direction starts again. A trackpad's stream of small deltas never ramps.
// Owner, 2026-12-05: "scrolling in the output page is too slow ... at the beginning slow, and then fast if the person
// keeps scrolling".
import { describe, expect, it } from "vitest";
import { GESTURE, LINE_PX, WHEEL, wheelStep, type WheelGesture } from "@/lib/chat/wheel";

/** Feed notches in order, returning the step each one asked for. `gap` is the ms between them. */
function run(deltas: number[], gap = 40, start = 1000): { steps: number[]; last: WheelGesture } {
  let g: WheelGesture = { ...GESTURE };
  const steps: number[] = [];
  let now = start;
  for (const d of deltas) {
    const r = wheelStep(d, g, now);
    steps.push(r.step);
    g = r.gesture;
    now += gap;
  }
  return { steps, last: g };
}

describe("the wheel's speed curve", () => {
  it("the first notch is exactly one notch", () => {
    expect(run([100]).steps).toEqual([100]);
  });

  it("keeping going gets faster, and stops at three notches' worth", () => {
    const { steps } = run(Array(12).fill(100));
    expect(steps[1]).toBeGreaterThan(steps[0]);
    expect(steps[2]).toBeGreaterThan(steps[1]);
    // monotonic until the cap, then flat
    for (let i = 1; i < steps.length; i++) expect(steps[i]).toBeGreaterThanOrEqual(steps[i - 1]);
    expect(Math.max(...steps)).toBeCloseTo(100 * WHEEL.max, 6);
    expect(steps[steps.length - 1]).toBeCloseTo(100 * WHEEL.max, 6);
  });

  it("a pause longer than the gap starts again at one notch", () => {
    const { steps } = run([100, 100, 100, 100]);
    expect(steps[3]).toBeGreaterThan(100);
    const after = wheelStep(100, { factor: 3, at: 0, dir: 1 }, WHEEL.gapMs + 1);
    expect(after.step).toBe(100);
    expect(after.gesture.factor).toBe(1);
  });

  it("turning around starts again at one notch", () => {
    const { steps } = run([100, 100, 100, -100]);
    expect(steps[3]).toBe(-100);
  });

  it("a trackpad's small deltas are never amplified", () => {
    const { steps, last } = run(Array(20).fill(6));
    expect(new Set(steps)).toEqual(new Set([6]));
    expect(last.factor).toBe(1);
  });

  it("a line is worth the same as the browser's own 3-line notch", () => {
    // Firefox sends 3 lines for one notch; Chrome sends ~100 px for the same physical notch.
    expect(3 * LINE_PX).toBeGreaterThanOrEqual(100);
    expect(3 * LINE_PX).toBeLessThanOrEqual(130);
  });

  it("a clock that goes backwards does not invent a gesture", () => {
    const r = wheelStep(100, { factor: 2, at: 5000, dir: 1 }, 1000);
    expect(r.step).toBe(100);
  });
});
