"use client";

import { useEffect, useRef } from "react";

const POLL_MS = 5000;

/** Gọi `refresh` mỗi 5 giây khi `active`, nghỉ khi tab bị ẩn và không gọi chồng lên nhau. */
export function usePolling(active: boolean, refresh: (signal: AbortSignal) => Promise<void>) {
  const latest = useRef(refresh);
  latest.current = refresh;

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let running = false;
    const tick = async () => {
      if (running || document.visibilityState === "hidden") return;
      running = true;
      await latest.current(controller.signal).catch(() => undefined);
      running = false;
    };
    const timer = window.setInterval(tick, POLL_MS);
    document.addEventListener("visibilitychange", tick);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [active]);
}
