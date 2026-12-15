"use client";
/**
 * Spring scrolling for a pane, from docs/ios_animation.md 4.1: a wheel notch retargets one `SpringValue` instead of
 * jumping the box by whole lines, so the pane glides and the next notch bends the motion instead of restarting it.
 *
 * Two things decide how fast it feels, and both are deliberately not one fixed number:
 *
 *  - **The notch** (`lib/chat/wheel.ts`). `deltaMode` is normalised, so one notch travels the same distance in Firefox
 *    (which counts lines) as in Chrome and Edge (which count pixels) instead of crawling at 3 px a line.
 *  - **The gesture.** The first notch moves one notch; a run of notches in the same direction grows up to three, and a
 *    pause or a change of direction starts again at one. That is the "slow at the beginning, fast if you keep going"
 *    curve Windows has built in, and it is what makes a long page crossable without spinning the wheel. A trackpad's
 *    stream of small deltas never ramps: the OS already gives it momentum.
 *
 * The spring itself is `SPRINGS.scroll` (0.3 s response), not `smooth` (0.5 s): following the person's own hand with a
 * half-second spring reads as lag.
 *
 * The rules the doc keeps are kept here too:
 *  - the user taking over (touch, a pointer press such as a scrollbar drag, a key) cancels the spring at once;
 *  - the top and bottom ends are left to the browser (`overscroll-behavior: contain` stays on the pane), so a trackpad's
 *    momentum and the page behind it behave natively;
 *  - reduced motion means instant: no interception, no spring.
 *
 * `scrollTo` moves the pane with the same spring, which is what a page change and "keep the selected step in view" use,
 * so those are springs too rather than `scrollTop = x`.
 */
import { useCallback, useEffect, useRef } from "react";
import { SPRINGS, SpringValue } from "@/lib/chat/spring";
import { GESTURE, LINE_PX, WHEEL, wheelStep, type WheelGesture } from "@/lib/chat/wheel";

const reduced = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

type Axis = "x" | "y";

/** A rail laid out as a row scrolls sideways while its height fits; everything else scrolls down. */
function axisOf(el: HTMLElement): Axis {
  return el.scrollWidth > el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1 ? "x" : "y";
}
const posOf = (el: HTMLElement, axis: Axis) => (axis === "y" ? el.scrollTop : el.scrollLeft);
const maxOf = (el: HTMLElement, axis: Axis) =>
  axis === "y" ? el.scrollHeight - el.clientHeight : el.scrollWidth - el.clientWidth;
const put = (el: HTMLElement, axis: Axis, v: number) => {
  if (axis === "y") el.scrollTop = v; else el.scrollLeft = v;
};
const sizeOf = (el: HTMLElement, axis: Axis) => (axis === "y" ? el.clientHeight : el.clientWidth);

export function useSmoothScroll() {
  const spring = useRef<SpringValue | null>(null);
  const axis = useRef<Axis>("y");
  const bound = useRef<HTMLElement | null>(null);
  const gesture = useRef<WheelGesture>({ ...GESTURE });
  const detach = useRef<() => void>(() => {});
  // Set on attach: one spring for whichever element is bound, writing straight to the DOM (no React render per frame).
  const ensure = useRef<() => SpringValue | null>(() => null);

  const attach = useCallback((el: HTMLElement | null) => {
    if (bound.current === el) return;
    detach.current();
    detach.current = () => {};
    spring.current?.cancel();
    spring.current = null;
    bound.current = el;
    gesture.current = { ...GESTURE };
    if (!el) return;

    const write = (v: number) => { const node = bound.current; if (node) put(node, axis.current, v); };
    ensure.current = () => {
      if (!spring.current) spring.current = new SpringValue(posOf(el, axis.current), SPRINGS.scroll, write);
      else if (!spring.current.running) spring.current.set(posOf(el, axis.current));
      return spring.current;
    };
    const stop = () => { gesture.current = { ...GESTURE }; spring.current?.cancel(); };

    const hasScrollableInner = (target: EventTarget | null, a: Axis, d: number): boolean => {
      let node = target instanceof HTMLElement ? target : null;
      while (node && node !== el) {
        const style = window.getComputedStyle(node);
        const ov = a === "y" ? style.overflowY : style.overflowX;
        if (ov === "auto" || ov === "scroll" || ov === "overlay") {
          const hi = maxOf(node, a);
          if (hi > 1) {
            const cur = posOf(node, a);
            if ((d < 0 && cur > 0) || (d > 0 && cur < hi - 1)) return true;
          }
        }
        node = node.parentElement;
      }
      return false;
    };

    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey || reduced()) return;                       // pinch-zoom and reduced motion stay native
      const a = axisOf(el);
      const unit = e.deltaMode === 1 ? LINE_PX : e.deltaMode === 2 ? sizeOf(el, a) : 1;
      const d = (a === "y" ? e.deltaY : (e.deltaX || e.deltaY)) * unit;
      if (!d) return;
      if (hasScrollableInner(e.target, a, d)) return;           // let nested logs/consoles scroll first
      const cur = posOf(el, a);
      const hi = Math.max(0, maxOf(el, a));
      if ((cur <= 0 && d < 0) || (cur >= hi - 1 && d > 0)) return;   // at an end: let the browser chain
      e.preventDefault();
      // A run of notches in one direction grows (lib/chat/wheel.ts); one notch never jumps more than most of a pane.
      const { step, gesture: next } = wheelStep(d, gesture.current, performance.now());
      gesture.current = next;
      const room = Math.max(1, sizeOf(el, a) * WHEEL.jump);
      const move = Math.sign(step) * Math.min(Math.abs(step), room);
      axis.current = a;
      ensure.current()?.retarget(Math.min(hi, Math.max(0, cur + move)));
    };
    const onTouch = () => stop();
    const onKey = (e: KeyboardEvent) => {
      if (e.key.startsWith("Arrow") || ["PageUp", "PageDown", "Home", "End", " "].includes(e.key)) stop();
    };

    el.addEventListener("wheel", onWheel, { passive: false });
    el.addEventListener("touchstart", onTouch, { passive: true });
    el.addEventListener("pointerdown", onTouch, { passive: true });
    el.addEventListener("keydown", onKey);
    detach.current = () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchstart", onTouch);
      el.removeEventListener("pointerdown", onTouch);
      el.removeEventListener("keydown", onKey);
      spring.current?.cancel();
      spring.current = null;
      ensure.current = () => null;
    };
  }, []);

  useEffect(() => () => detach.current(), []);

  /** Move the pane with the same spring: a page change, or bringing a row into view. */
  const scrollTo = useCallback((value: number, a?: Axis) => {
    const el = bound.current;
    if (!el) return;
    const axisNow = a || axisOf(el);
    const to = Math.min(Math.max(0, maxOf(el, axisNow)), Math.max(0, value));
    if (Math.abs(posOf(el, axisNow) - to) < 1) return;
    axis.current = axisNow;
    if (reduced()) { spring.current?.cancel(); put(el, axisNow, to); return; }
    ensure.current()?.retarget(to);
  }, []);

  return { attach, scrollTo };
}
