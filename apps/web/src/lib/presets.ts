"use client";

import type { Schemas } from "@opsis/api-client";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, unwrap } from "./api";
import type { SlotAsset } from "./draft";
import { useKept } from "./kept";

export type Preset = Schemas["PresetOut"];
export type PresetCategory = "camera" | "effects" | "look" | "character" | "product" | "social" | "edit";

export const CATEGORY_LABEL: Record<PresetCategory, string> = {
  camera: "Camera",
  effects: "Effects",
  look: "Looks",
  character: "Character",
  product: "Product",
  social: "Social",
  edit: "Edits",
};

export function usePresets() {
  return useQuery({ queryKey: ["presets"], queryFn: () => unwrap(api.GET("/presets")), staleTime: 60_000 });
}

export function useRenderPreset() {
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string } & Schemas["PresetRenderIn"]) =>
      unwrap(api.POST("/presets/{preset_id}/render", { params: { path: { preset_id: id } }, body })),
  });
}

export type Template = Schemas["TemplateOut"];

export function useTemplates() {
  return useQuery({ queryKey: ["templates"], queryFn: () => unwrap(api.GET("/templates")), staleTime: 60_000 });
}

/** The template to open with a file already in it ("Use in…"), until its form is closed or started. */
export const useTemplateStart = () => useKept<{ id: string; key: string; asset: SlotAsset } | null>("template", null);

export function useRenderTemplate() {
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string } & Schemas["TemplateRenderIn"]) =>
      unwrap(api.POST("/templates/{template_id}/render", { params: { path: { template_id: id } }, body })),
  });
}
