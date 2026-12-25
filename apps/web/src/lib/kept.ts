"use client";

import { create } from "zustand";
import { createJSONStorage, persist, type PersistStorage, type StorageValue } from "zustand/middleware";

type Values = Record<string, unknown>;

/** Where a form is kept: each tab has its own copy, also after a reload, so two tabs on the same form never replace each
 * other's. A new tab starts from what was set last in any of them. */
export function tabStorage<S>(): PersistStorage<S> | undefined {
  const own = createJSONStorage<Values>(() => sessionStorage), shared = createJSONStorage<Values>(() => localStorage);
  if (!own || !shared) return undefined; // drawn on the server, or a browser that keeps nothing
  const read = (from: typeof own, name: string) => from.getItem(name) as StorageValue<Values> | null;
  let before: Values = {};
  return {
    getItem: (name) => {
      const all = read(shared, name), mine = read(own, name);
      const value = all && mine && mine.version === all.version ? { ...all, state: { ...all.state, ...mine.state } } : all ?? mine;
      before = value?.state ?? {};
      return value as StorageValue<S> | null;
    },
    setItem: (name, value) => {
      const { state, version } = value as StorageValue<Values>;
      const all = read(shared, name);
      const changed = Object.fromEntries(Object.entries(state).filter(([k, v]) => v !== before[k]));
      own.setItem(name, { state, version });
      shared.setItem(name, { state: { ...(all && all.version === version ? all.state : {}), ...changed }, version });
      before = state;
    },
    removeItem: (name) => { own.removeItem(name); shared.removeItem(name); },
  };
}

/** What someone put into a form (an episode's script, a series' settings, an object picked in a clip), kept when they
 * leave the page. */
const useKeptValues = create<Values>()(persist(() => ({}), {
  name: "form-drafts", version: 1, storage: tabStorage(),
  migrate: (old) => (old as { text?: Values }).text ?? {}, // v0 held them under `text`
}));

/** What a form holds right now, for an answer that comes back after its page was left. */
export const keptNow = (key: string) => useKeptValues.getState()[key];

/** A form value that outlives the page, like `useState(initial)`: anything that survives JSON. Set it to undefined once
 * it's been used. It can also be set after the page is gone, by an answer that was still on its way. */
export function useKept<T = string>(key: string, initial: T = "" as T) {
  const value = (useKeptValues((s) => s[key]) as T | undefined) ?? initial;
  const set = (next: T | undefined | ((cur: T) => T)) => useKeptValues.setState((s) => ({
    [key]: typeof next === "function" ? (next as (cur: T) => T)((s[key] as T | undefined) ?? initial) : next,
  }));
  return [value, set] as const;
}
