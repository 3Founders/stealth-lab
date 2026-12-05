/**
 * How far one wheel event should move a pane.
 *
 * Two things make a wheel feel right, and one fixed step gets both wrong:
 *
 * 1. **Units.** `WheelEvent.deltaMode` decides what a delta means. Chrome and Edge report pixels (about 100 a notch);
 *    Firefox reports *lines* (3 a notch). Reading 3 as 3 px is why the same pane crawls in one browser and glides in
 *    another, so a line is worth `LINE_PX` here. 40 px a line is what the browser's own 3-line notch comes to, and it
 *    is the value the widely copied SmoothScroll uses for `DOM_DELTA_LINE`.
 * 2. **The gesture.** A long page should not need twenty separate notches. A run of notches in one direction grows: the
 *    first is one notch, each following one adds `WHEEL.step` up to `WHEEL.max`, and a pause longer than `WHEEL.gapMs`
 *    or a change of direction starts again at one. Windows has this curve built in (and Firefox exposes it as
 *    `mousewheel.acceleration.start` / `.factor`); on the web it has to be drawn. Starting at 1 is the "slow at the
 *    beginning" half: a single nudge must still move a single notch, or the page feels twitchy.
 *
 * A trackpad is left alone on purpose. It sends a stream of small deltas every few milliseconds and the OS already adds
 * momentum, so amplifying those would make the pane run away: only a real notch (`|delta| >= WHEEL.notch`) ramps.
 *
 * Kept pure and free of React so the curve can be pinned by a test without a DOM (tests/wheel.test.ts).
 */

/** Pixels in one line, for `deltaMode === DOM_DELTA_LINE` (Firefox). */
export const LINE_PX = 40;

/** The acceleration curve. */
export const WHEEL = {
  gapMs: 250,   // a notch this soon after the last one is part of the same gesture
  notch: 40,    // px: below this it is a trackpad's stream, not a wheel's notch
  step: 0.35,   // each further notch in the gesture adds this much
  max: 3,       // three notches' worth at full speed, then it stops growing
  jump: 0.9,    // one notch never asks for more than 90% of the pane, however fast it comes
} as const;

export interface WheelGesture {
  /** What the last notch was multiplied by (1 at the start of a gesture). */
  factor: number;
  /** When it arrived, in ms. */
  at: number;
  /** Which way it went: -1, 0 (none yet) or 1. */
  dir: number;
}

/** At rest: one notch, nothing to build on. */
export const GESTURE: WheelGesture = { factor: 1, at: 0, dir: 0 };

/** The pixels one wheel event asks for, and the gesture it leaves behind. */
export function wheelStep(delta: number, g: WheelGesture, now: number): { step: number; gesture: WheelGesture } {
  const dir = Math.sign(delta);
  const quick = now >= g.at && now - g.at <= WHEEL.gapMs;
  const notch = Math.abs(delta) >= WHEEL.notch;
  const factor = quick && dir === g.dir && notch ? Math.min(WHEEL.max, g.factor + WHEEL.step) : 1;
  return { step: delta * factor, gesture: { factor, at: now, dir } };
}
