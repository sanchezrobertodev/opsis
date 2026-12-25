import type { InfiniteData } from "@tanstack/react-query";

/** A list loaded a page at a time, newest first. */
export type Paged<T> = InfiniteData<{ items: T[]; next_cursor?: string | null }>;

/** Every page loaded so far, as one page. */
export function flat<T>(d: Paged<T>) {
  return { items: d.pages.flatMap((p) => p.items), next_cursor: d.pages.at(-1)?.next_cursor ?? null };
}

/** The list with its newest page as the server has it now (`top`), keeping the older items loaded past that page's end.
 * Null when nothing loaded is in `top` (there may be items between the two), or when one it would keep has `changed`. */
export function withTop<T extends { id: string; created_at: string }>(
  d: Paged<T>, top: Paged<T>["pages"][number], changed: (x: T) => boolean = () => false,
): Paged<T> | null {
  const end = top.items.at(-1);
  if (!end || !top.next_cursor) return { pages: [top], pageParams: [null] };
  const fresh = new Set(top.items.map((x) => x.id));
  if (!d.pages.some((p) => p.items.some((x) => fresh.has(x.id)))) return null;
  // newer than the page's end and not in it: deleted
  const [first, ...rest] = d.pages.map((p) => ({ ...p, items: p.items.filter((x) => !fresh.has(x.id) && x.created_at <= end.created_at) }));
  if ([first, ...rest].some((p) => p.items.some(changed))) return null;
  return { ...d, pages: [{ ...first, items: [...top.items, ...first.items] }, ...rest] };
}
