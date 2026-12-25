"use client";

import type { Schemas } from "@opsis/api-client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap } from "./api";

export type FacelessStyle = Schemas["StyleOut"];
export type Channel = Schemas["ChannelOut"];
export type TopicIdea = Schemas["TopicOut"];

/** What a video made to look real says in its corner. */
export const AI_LABEL = "AI-generated";

/** The episode settings a channel can preset (the faceless recipe's input, minus topic, script and title). */
export type EpisodeSettings = {
  format: "stills" | "motion" | "song";
  minutes: number;
  aspect_ratio: "16:9" | "9:16";
  resolution: "720p" | "1080p";
  language: string;
  notes: string;
  voice_model: string;
  voice: Record<string, unknown>;
  image_model: string;
  image_params: Record<string, unknown>;
  video_model: string;
  video_params: Record<string, unknown>;
  /** The size the clips are filmed at; null leaves it to the model. */
  footage: string | null;
  music: boolean;
  music_model: string;
  captions: boolean;
  /** Small words kept in a corner of the video, such as `AI_LABEL`; none if empty. */
  ai_label: string;
  /** Claude also writes what to post it with. */
  posting_kit: boolean;
  /** Claude looks the topic up on the web first, and writes from what it finds. */
  research: boolean;
  thumbnail: boolean;
  review_script: boolean;
  /** Motion: stops once the pictures are drawn, before any clip is paid for. */
  review_pictures: boolean;
  /** Seconds of picture and sound before the narration starts; 0 starts at once. */
  open_seconds: number;
  /** A saved character's @handle who stars: its pictures keep its look in the shots it's in. */
  character: string | null;
  /** Motion: each clip made with its own sound, kept under the narration. */
  clip_sound: boolean;
  /** Stops before the clips once the voiced narration runs longer than this many seconds. */
  max_seconds: number | null;
};

/** What Claude read before it wrote (the `research` step): facts with the [numbers] of their sources. */
export type Research = { facts: string; sources: { title: string; url: string; quote: string }[]; unread: string[] };

export type CaptionLook = {
  font: string;
  size: number;
  bold: boolean;
  color: string;
  outline: string;
  highlight: string;
  uppercase: boolean;
};

const channelsKey = ["faceless", "channels"] as const;

export function useFacelessCatalog() {
  return useQuery({ queryKey: ["faceless", "catalog"], queryFn: () => unwrap(api.GET("/faceless/catalog")),
                    staleTime: 5 * 60_000 });
}

export function useChannels() {
  return useQuery({ queryKey: channelsKey, queryFn: () => unwrap(api.GET("/faceless/channels")) });
}

export function useChannelEpisodes(channelId: string | undefined) {
  return useQuery({
    queryKey: ["runs", "channel", channelId],
    queryFn: () => unwrap(api.GET("/pipelines", { params: { query: { channel_id: channelId!, limit: 6 } } })),
    enabled: Boolean(channelId),
  });
}

export function useSuggestTopics() {
  return useMutation({
    mutationFn: (body: { theme: string; channel_id?: string | null; notes?: string }) =>
      unwrap(api.POST("/faceless/topics", { body: { notes: "", ...body } })),
  });
}

/** Its episodes stay in Runs. */
export function useDeleteChannel() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => unwrap(api.DELETE("/faceless/channels/{channel_id}", { params: { path: { channel_id: id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: channelsKey }),
  });
}

export function useSaveChannel() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id?: string; name: string; theme: string; style: string; notes: string;
                                     defaults: Partial<EpisodeSettings> }) =>
      id
        ? unwrap(api.PATCH("/faceless/channels/{channel_id}", { params: { path: { channel_id: id } }, body }))
        : unwrap(api.POST("/faceless/channels", { body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: channelsKey }),
  });
}
