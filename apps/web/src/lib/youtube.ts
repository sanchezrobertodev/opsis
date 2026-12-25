import type { Schemas } from "@opsis/api-client";
import { useQuery } from "@tanstack/react-query";
import { api, unwrap } from "./api";

export type Post = Schemas["PostOut"];

export const useYouTube = () => useQuery({ queryKey: ["youtube"], queryFn: () => unwrap(api.GET("/youtube")) });

/** A video's posts, the latest first; asked again while one is on its way. */
export function usePosts(assetId: string) {
  return useQuery({
    queryKey: ["posts", assetId],
    queryFn: () => unwrap(api.GET("/youtube/posts", { params: { query: { asset_id: assetId } } })),
    refetchInterval: (q) => (q.state.data?.some((p) => ["uploading", "processing"].includes(p.status)) ? 2000 : false),
  });
}

export const TERMS = "https://www.youtube.com/t/terms";
/** What YouTube takes, counted as it counts: a description in bytes, tags with what goes between them. */
export const DESCRIPTION_BYTES = 5000;
export const bytes = (text: string) => new TextEncoder().encode(text).length;
export const tagsOf = (text: string) => text.split(",").map((t) => t.trim().replace(/^#/, "")).filter(Boolean);
