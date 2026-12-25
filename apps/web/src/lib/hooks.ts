"use client";

import { replaceEqualDeep } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

/** `value`, settled for `ms`. Keyed by its JSON so a new-but-equal object doesn't restart the timer. */
export function useDebounced<T>(value: T, ms: number): T {
  const key = JSON.stringify(value);
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(JSON.parse(key) as T), ms);
    return () => clearTimeout(t);
  }, [key, ms]);
  return v;
}

/** `value`, but the same object as last time while an equal one comes in, and with the parts that didn't change in one
 * that isn't, so a `memo`ed card made from it isn't drawn again. */
export function useSteady<T>(value: T): T {
  const [kept, keep] = useState(value);
  const now = replaceEqualDeep(kept, value);
  if (now !== kept) keep(now);
  return now;
}

/**
 * Saves a moment after the last edit: `save` runs `ms` after `changes` last changed, while there's something unsaved
 * and no save is in flight. Leaving the page saves at once, and closing the tab with unsaved edits asks first.
 */
export function useAutosave(unsaved: boolean, saving: boolean, changes: unknown, save: () => void, ms: number) {
  const latest = useRef({ ready: false, save });
  useEffect(() => {
    latest.current = { ready: unsaved && !saving, save };
  });
  useEffect(() => {
    if (!unsaved || saving) return;
    const timer = setTimeout(() => latest.current.save(), ms);
    return () => clearTimeout(timer);
  }, [unsaved, saving, changes, ms]);
  useEffect(() => () => {
    if (latest.current.ready) latest.current.save();
  }, []);
  useEffect(() => {
    if (!unsaved) return;
    const ask = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [unsaved]);
}
