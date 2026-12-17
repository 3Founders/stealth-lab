"use client";

import { useEffect, useRef } from "react";
import { emitRankingEvent } from "@/lib/slice28-client";

const SENT_KEYS = new Set<string>();

function viewerPseudoId(): string {
  if (typeof window === "undefined") return "anon-ssr";
  const key = "kell:viewer-pseudo-id";
  let id = window.sessionStorage.getItem(key);
  if (!id) {
    id = `v-${Math.random().toString(36).slice(2, 12)}`;
    window.sessionStorage.setItem(key, id);
  }
  return id;
}

/**
 * Fires an idempotent visible-impression event ONLY when the element is >= 50% visible
 * in the viewport for >= 500 ms. Never infers an impression merely from backend responses.
 */
export function useVisibleImpression<T extends HTMLElement>({
  requestId,
  surface,
  subjectType,
  subjectId,
  position,
  enabled = true,
}: {
  requestId: string;
  surface: string;
  subjectType: string;
  subjectId: string;
  position?: number;
  enabled?: boolean;
}) {
  const ref = useRef<T | null>(null);

  useEffect(() => {
    if (!enabled || !requestId || !subjectId || typeof IntersectionObserver === "undefined") return;
    const dedupeKey = `${requestId}:${surface}:${subjectId}`;
    if (SENT_KEYS.has(dedupeKey)) return;

    const el = ref.current;
    if (!el) return;

    let timer: ReturnType<typeof setTimeout> | null = null;
    const obs = new IntersectionObserver(
      (entries) => {
        const visible = entries.some((e) => e.isIntersecting && e.intersectionRatio >= 0.5);
        if (visible && !SENT_KEYS.has(dedupeKey)) {
          if (!timer) {
            timer = setTimeout(() => {
              if (SENT_KEYS.has(dedupeKey)) return;
              SENT_KEYS.add(dedupeKey);
              void emitRankingEvent({
                event_id: `imp-${dedupeKey}`,
                request_id: requestId,
                surface,
                subject_type: subjectType,
                subject_id: subjectId,
                event_kind: "impression",
                viewer_pseudo_id: viewerPseudoId(),
                position,
                cohort: "customer",
              });
              obs.disconnect();
            }, 500);
          }
        } else if (timer) {
          clearTimeout(timer);
          timer = null;
        }
      },
      { threshold: 0.5 },
    );
    obs.observe(el);
    return () => {
      if (timer) clearTimeout(timer);
      obs.disconnect();
    };
  }, [enabled, requestId, surface, subjectType, subjectId, position]);

  return ref;
}
