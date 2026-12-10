"use client";
import { useEffect, useState } from "react";
import { useDevicePhoto } from "@/components/DevicePhoto";
import { personPhoto } from "@/lib/chat/people-photos";

/** A person's avatar in a room or public Way page: their profile photo when available, else their initials. */
export default function PersonAvatar({ sub, mine, selfSub, initials, photoUrl, className = "dg-avatar" }: {
  sub?: string; mine?: boolean; selfSub: string; initials: string; photoUrl?: string | null; className?: string;
}) {
  const own = useDevicePhoto(mine ? selfSub : null);
  const [other, setOther] = useState<string | null>(null);
  const [fallbackFailed, setFallbackFailed] = useState(false);
  useEffect(() => { setFallbackFailed(false); }, [photoUrl]);
  useEffect(() => {
    if (mine || !sub) { setOther(null); return; }
    let live = true;
    void personPhoto(sub).then((u) => { if (live) setOther(u); });
    return () => { live = false; };
  }, [sub, mine]);
  const src = mine ? own : (other || (!fallbackFailed ? photoUrl || null : null));
  return (
    <span className={className} data-kind="human" aria-hidden="true">
      {/* eslint-disable-next-line @next/next/no-img-element -- a local blob:, data:, or public avatar URL */}
      {src ? <img src={src} alt="" onError={() => { if (!mine && !other) setFallbackFailed(true); }} /> : initials}
    </span>
  );
}
