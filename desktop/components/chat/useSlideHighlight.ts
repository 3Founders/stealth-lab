"use client"
// The website's hook, copied (docs/ios_animation.md section 8: the two apps carry the same motion as copies, and the
// desktop had none of this one). Used by the execution rail: the selection slides between rows instead of jumping.
//
// It only measures. chat.css draws one soft shape (.dg-slide::before) and moves it on the Apple ease; a re-render must
// not rewire the listeners, so the same selector pair returns the same ref function every time.
import { useRef } from "react"

type RefFn = (el: HTMLElement | null) => void

/** Wires one list: finds the row under the pointer or the keyboard and tells the CSS where it is. Returns the ref callback. */
function makeRef(itemSel: string, active: string): RefFn {
  let undo: (() => void) | null = null
  return (el) => {
    undo?.()
    undo = null
    if (!el) return
    el.classList.add("dg-slide")

    const place = (row: HTMLElement | null) => {
      if (!row) { el.style.setProperty("--hl-on", "0"); return }
      const r = row.getBoundingClientRect()
      const c = el.getBoundingClientRect()
      if (el.style.getPropertyValue("--hl-on") !== "1") {            // first appearance: placed at once, not slid in from elsewhere
        el.setAttribute("data-snap", "")
        requestAnimationFrame(() => requestAnimationFrame(() => el.removeAttribute("data-snap")))
      }
      el.style.setProperty("--hl-x", `${r.left - c.left + el.scrollLeft - el.clientLeft}px`)
      el.style.setProperty("--hl-y", `${r.top - c.top + el.scrollTop - el.clientTop}px`)
      el.style.setProperty("--hl-w", `${r.width}px`)
      el.style.setProperty("--hl-h", `${r.height}px`)
      el.style.setProperty("--hl-on", "1")
    }
    const rowOf = (t: EventTarget | null) => (t instanceof Element ? t.closest<HTMLElement>(itemSel) : null)
    const hovered = () => [...el.querySelectorAll<HTMLElement>(itemSel)].find((n) => n.matches(":hover")) ?? null
    const current = () => hovered() ?? el.querySelector<HTMLElement>(active)

    const onOver = (e: PointerEvent) => { const r = rowOf(e.target); if (r && el.contains(r)) place(r) }
    const onLeave = () => place(el.querySelector<HTMLElement>(active))
    const onFocus = (e: FocusEvent) => { const r = rowOf(e.target); if (r && el.contains(r)) place(r) }
    el.addEventListener("pointerover", onOver)
    el.addEventListener("pointerleave", onLeave)
    el.addEventListener("focusin", onFocus)
    // A row chosen without the pointer (keyboard, or the run moving on) is marked active by the list: follow it.
    // `aria-current` is what the step rails use; the menus use data-active, settings data-active/aria-selected.
    const mo = new MutationObserver(() => { if (!hovered()) place(el.querySelector<HTMLElement>(active)) })
    mo.observe(el, { attributes: true, attributeFilter: ["data-active", "aria-current", "aria-selected"], subtree: true })
    place(current())

    undo = () => {
      el.removeEventListener("pointerover", onOver)
      el.removeEventListener("pointerleave", onLeave)
      el.removeEventListener("focusin", onFocus)
      mo.disconnect()
      el.classList.remove("dg-slide")
    }
  }
}

/**
 * The highlight under the row you point at (or reach with the keyboard) slides from the old row to the new one instead of
 * jumping, the way menus on iOS and macOS do.
 *
 * Use as a ref: <ol ref={slide('li > button')}>. `active` names the row the keyboard has chosen (default: data-active="true").
 */
export function useSlideHighlight(): (itemSel: string, active?: string) => RefFn {
  const cache = useRef(new Map<string, RefFn>())
  return (itemSel, active = '[data-active="true"]') => {
    const key = `${itemSel}\u0000${active}`
    let fn = cache.current.get(key)
    if (!fn) { fn = makeRef(itemSel, active); cache.current.set(key, fn) }
    return fn
  }
}
