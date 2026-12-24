"use client";

import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";

/** What someone typed into a recipe form (an episode's topic or a pasted script), kept when they leave the page. */
const useKeptText = create<{ text: Record<string, string>; set: (key: string, value: string) => void }>()(
  persist(
    (set) => ({ text: {}, set: (key, value) => set((s) => ({ text: { ...s.text, [key]: value } })) }),
    { name: "form-drafts", storage: createJSONStorage(() => localStorage), partialize: (s) => ({ text: s.text }) },
  ),
);

/** A text field's value that outlives the page, like `useState("")`; set it to "" once it's been used. */
export function useKept(key: string): [string, (value: string) => void] {
  const value = useKeptText((s) => s.text[key] ?? "");
  const set = useKeptText((s) => s.set);
  return [value, (v: string) => set(key, v)];
}
