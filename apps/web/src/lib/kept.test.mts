// What a form keeps: a tab's own copy, and what a new tab starts from (the web's `pnpm test`).
import assert from "node:assert/strict";
import { test } from "node:test";
import { tabStorage } from "./kept.ts";

function fake() {
  const items = new Map<string, string>();
  return { getItem: (k: string) => items.get(k) ?? null, setItem: (k: string, v: string) => void items.set(k, v),
           removeItem: (k: string) => void items.delete(k) };
}
const give = (name: string, value: unknown) => Object.defineProperty(globalThis, name, { value, configurable: true });

type State = Record<string, unknown>;
/** A browser tab on the form: `set` changes some values like the store does, `reload` keeps the tab's own storage. */
function tab(session = fake()) {
  give("sessionStorage", session);
  const storage = tabStorage<State>()!;
  let state = (storage.getItem("f") as { state: State } | null)?.state ?? {};
  return { get state() { return state; }, reload: () => tab(session),
           set: (patch: State) => { state = { ...state, ...patch }; storage.setItem("f", { state, version: 1 }); } };
}

test("two tabs keep their own form, and a new one starts from what was set last", () => {
  give("localStorage", fake());
  const a = tab();
  a.set({ script: "A's script", theme: "history" });
  const b = tab();
  assert.equal(b.state.script, "A's script");
  b.set({ script: "B's script" });
  a.set({ title: "A's title" }); // must not put A's script back over B's for others
  assert.deepEqual(a.reload().state, { script: "A's script", theme: "history", title: "A's title" });
  assert.deepEqual(b.reload().state, { script: "B's script", theme: "history", title: "A's title" });
  assert.equal(tab().state.script, "B's script");
});

test("what's been used is gone for a new tab, and another version's values aren't mixed in", () => {
  give("localStorage", fake());
  const a = tab();
  a.set({ plan: "paid for", notes: "keep" });
  a.set({ plan: undefined });
  assert.deepEqual(tab().state, { notes: "keep" });
  localStorage.setItem("f", JSON.stringify({ state: { text: { notes: "old" } }, version: 0 }));
  a.set({ notes: "new" });
  assert.deepEqual(tab().state, { notes: "new" });
});
