import assert from "node:assert/strict";
import { test } from "node:test";
import { flat, type Paged, withTop } from "./paged.ts";

type Row = { id: string; created_at: string };
/** Rows by the minute they were made, newest first. */
const rows = (...minutes: number[]): Row[] => minutes.map((m) => ({ id: `r${m}`, created_at: `2026-12-25T10:${String(m).padStart(2, "0")}:00Z` }));
const list = (...pages: number[][]): Paged<Row> => ({
  pages: pages.map((p, i) => ({ items: rows(...p), next_cursor: i === pages.length - 1 && p.at(-1) === 1 ? null : `after${p.at(-1)}` })),
  pageParams: pages.map((_, i) => (i ? `after${pages[i - 1].at(-1)}` : null)),
});
const ids = (d: Paged<Row> | null) => d && flat(d).items.map((r) => r.id).join(" ");

test("a new item goes on top and every page loaded before stays", () => {
  const was = list([9, 8, 7], [6, 5, 4], [3, 2, 1]);
  const now = withTop(was, { items: rows(10, 9, 8), next_cursor: "after8" });
  assert.equal(ids(now), "r10 r9 r8 r7 r6 r5 r4 r3 r2 r1");
  assert.deepEqual(now!.pageParams, was.pageParams); // so a full reload still asks for as many pages
  assert.equal(flat(now!).next_cursor, null);
});

test("an item deleted from the newest page leaves the list, and what moves up isn't doubled", () => {
  assert.equal(ids(withTop(list([9, 8, 7], [6, 5, 4]), { items: rows(9, 7, 6), next_cursor: "after6" })), "r9 r7 r6 r5 r4");
});

test("a first page that is the whole list replaces it", () => {
  assert.equal(ids(withTop(list([9, 8, 7], [6, 5, 4]), { items: rows(9, 8), next_cursor: null })), "r9 r8");
  assert.equal(ids(withTop(list([9, 8, 7], [6, 5, 4]), { items: [], next_cursor: null })), "");
});

test("an item pushed past the newest page that then changed isn't kept as it was", () => {
  const pushed = withTop(list([9, 8, 7], [6, 5, 4]), { items: rows(10, 9, 8), next_cursor: "after8" })!; // 7 is still in pages[0]
  const top = { items: rows(10, 9, 8), next_cursor: "after8" };
  assert.equal(withTop(pushed, top, (x) => x.id === "r7"), null);
  assert.equal(ids(withTop(pushed, top, (x) => x.id === "r9")), "r10 r9 r8 r7 r6 r5 r4"); // in the page just read
});

test("a page that doesn't meet what was loaded can't be joined to it", () => {
  assert.equal(withTop(list([9, 8, 7], [6, 5, 4]), { items: rows(30, 29, 28), next_cursor: "after28" }), null);
});
