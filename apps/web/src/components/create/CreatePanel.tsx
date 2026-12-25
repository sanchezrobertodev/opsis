"use client";

import type { Schemas } from "@opsis/api-client";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { api, ApiError, isActive, type ModelSummary, noRouteReason, unwrap } from "@/lib/api";
import { cn, usd } from "@/lib/cn";
import { useDraft } from "@/lib/draft";
import { useElements } from "@/lib/elements";
import { useDebounced } from "@/lib/hooks";
import { mentionsIn, picturedMentions } from "@/lib/mentions";
import { type CreateBody, useBudget, useCreateGeneration, useGenerations, useModel } from "@/lib/queries";
import { KINDS, modeMatches, modelFor, type StudioKind } from "@/lib/studioKinds";
import { Button, Dialog, Field, LoadFailed, Segmented, Select } from "@/components/ui/controls";
import { CompareDialog, StylesDialog } from "./CompareDialog";
import { CostPanel } from "./CostPanel";
import { KeyframeHint } from "./KeyframeHint";
import { type Direction, DirectorPanel, mentionSlugs } from "./DirectorPanel";
import { StylePicker } from "./director/StylePicker";
import { MediaSlotField } from "./MediaSlots";
import { defaultModel, ModelPicker } from "./ModelPicker";
import { MotionPathsField } from "./MotionPathsField";
import { defaultsFor, isVisible, ParamField } from "./ParamField";
import { PromptBox } from "./PromptBox";

const PLACEHOLDER: Partial<Record<StudioKind, string>> = {
  edit: "Describe the change: make it snow, swap the jacket for a red raincoat, relight it as golden hour.",
  motion: "Optional: describe the character, outfit or setting to keep consistent.",
};

/**
 * The shared Create form. `models` is already narrowed to the studio; `ops` narrows which of a model's modes
 * show (Create video shows generation modes, Edit video only the chosen edit).
 */
export function CreatePanel({ studio, models, ops = KINDS[studio].ops, header }: {
  studio: StudioKind;
  models: ModelSummary[];
  ops?: string[];
  header?: React.ReactNode;
}) {
  const draft = useDraft((s) => s[studio]);
  const setDraft = useDraft((s) => s.set);
  const setParam = useDraft((s) => s.setParam);
  const addMedia = useDraft((s) => s.addMedia);
  const removeMedia = useDraft((s) => s.removeMedia);

  const preferred = KINDS[studio].preferred;
  const modelId = (draft.modelId && modelFor(models, draft.modelId)?.id) || defaultModel(models, preferred);
  const { data: model, error: modelError, refetch: reloadModel } = useModel(modelId);
  const { data: elements } = useElements();
  // the ring on Generate turns while anything renders (same query as the top bar's count)
  const { data: gens } = useGenerations();
  const rendering = gens?.items.some((g) => isActive(g.status)) ?? false;

  const modes = model ? (model.modes.filter((m) => modeMatches(m, ops)).length
    ? model.modes.filter((m) => modeMatches(m, ops))
    : model.modes) : [];
  const mode = modes.find((m) => m.id === draft.mode) ?? modes[0];
  const directed = studio === "video" || studio === "image";
  const params = useMemo(() => {
    // a virtual model's director params (era, lens...) are set in the director panel when it's shown
    const viaDirector = new Set(directed ? model?.virtual?.director ?? [] : []);
    const own = model && mode ? model.parameters.filter((p) => (!p.modes || p.modes.includes(mode.id)) && !viaDirector.has(p.name)) : [];
    // a multi-shot take is as long as its shots together
    return own.some((p) => p.type === "shots") ? own.filter((p) => p.name !== "duration") : own;
  }, [model, mode, directed]);
  const values = useMemo(
    () => ({ ...defaultsFor(params), ...(modelId ? draft.params[modelId] : {}) }),
    [params, draft.params, modelId],
  );
  // Only send params the current mode accepts.
  const sendParams = useMemo(
    () => Object.fromEntries(params.filter((p) => isVisible(p, values)).map((p) => [p.name, values[p.name]])),
    [params, values],
  );
  const media = useMemo(
    () =>
      (mode?.medias ?? []).filter((slot) => !slot.auto).flatMap((slot) =>
        (draft.media[slot.role] ?? []).map((a) => ({ role: slot.role, asset_id: a.id })),
      ),
    [mode, draft.media],
  );

  const body: CreateBody | null =
    model && mode
      ? {
          model_id: model.id,
          mode: mode.id,
          prompt: draft.prompt,
          negative_prompt: model.prompt.supports_negative ? draft.negativePrompt || null : null,
          params: sendParams,
          media,
          direction: directed && hasDirection(draft.direction) ? draft.direction : null,
        }
      : null;

  // a model's reference slot that @mentions fill: their pictures are attached when the prompt is resolved
  const refs = model?.elements as { strategy?: string; ref_role?: string } | null | undefined;
  const refRole = refs?.strategy === "refs_native" ? (refs.ref_role ?? "image_references") : null;
  const pictured = picturedMentions(draft.prompt, elements ?? []).length > 0;
  // say what's missing here rather than asking the server to refuse it
  const missingMedia = (mode?.medias ?? [])
    .filter((slot) => slot.required && !slot.auto && !draft.media[slot.role]?.length
      && !(pictured && slot.role === refRole))
    .map((slot) => `${slot.label ?? slot.role} is required`);
  // priced on the @mentions alone (the pictures they attach can cost), so typing the rest doesn't ask again
  const estimateBody = useDebounced(body && !missingMedia.length
    ? { ...body, prompt: body.prompt ? mentionsIn(body.prompt).map((m) => m.text).join(" ") || "x" : "" } : null, 300);
  // a route the model no longer has runs as Auto
  const stored = model && draft.routes?.[model.id];
  const pinned = stored && model.routes.some((r) => r.id === stored) ? stored : undefined;
  const routePolicy = pinned ? `pinned:${pinned}` : "cheapest_healthy";
  const estimate = useEstimate(estimateBody, routePolicy);
  // Auto's candidates give each provider's own reason; a pinned estimate says "route pinned to" for the others
  const providers = useEstimate(estimateBody, "cheapest_healthy").data?.candidates;
  const estimateErrors =
    estimate.error instanceof ApiError
      ? ((estimate.error.body as { errors?: string[] })?.errors ?? [estimate.error.message])
      : [];

  // The exact prompt the model will get, for the "see the prompt" preview. Debounced, free, no generation.
  const [showCompiled, setShowCompiled] = useState(false);
  const compileBody = useDebounced(
    showCompiled && body
      ? { model_id: body.model_id, mode: body.mode, media: body.media, prompt: body.prompt, params: body.params,
          direction: body.direction ?? null }
      : null,
    400,
  );
  const compiled = useQuery({
    queryKey: ["compile", compileBody],
    queryFn: () => unwrap(api.POST("/director/compile", { body: compileBody as never })),
    enabled: Boolean(compileBody),
    placeholderData: (prev) => prev,
  });

  const create = useCreateGeneration();
  const { data: budget } = useBudget();
  const [comparing, setComparing] = useState(false);
  const [styling, setStyling] = useState(false);
  // the price per take as the server quoted it, sent back unchanged (a total split again can round below it and ask
  // forever), and the takes still to start
  type Resume = { each: number; takes: number; group: string | null };
  const [confirm, setConfirm] = useState<(Resume & { route: string }) | null>(null);
  const sending = useRef(false); // a second press, or Enter in the prompt, while takes start must not start more
  const [showMore, setShowMore] = useState(false);

  const promptMissing = mode?.prompt === "required" && !draft.prompt.trim();
  // No route can run it right now (the pinned one can't, the local engine is off): say why, using the most relevant reason.
  const pin = estimate.data?.candidates.find((c) => c.route_id === pinned);
  const noRoute =
    estimate.data && !estimate.data.chosen_route_id
      ? (pin?.reason && `${pin.provider_name ?? pin.provider} can't run this: ${pin.reason}`) ||
        noRouteReason(estimate.data.candidates)
      : null;
  const blockers = [
    ...(promptMissing ? [studio === "edit" ? "Describe the change you want." : "Describe the shot to generate it."] : []),
    ...missingMedia,
    ...(missingMedia.length ? [] : estimateErrors),
    ...(noRoute ? [noRoute] : []),
  ];

  async function submit(resume?: Resume) {
    if (!body || sending.current) return;
    sending.current = true;
    const takes = resume?.takes ?? Math.max(1, Math.min(4, draft.takes));
    const group = resume ? resume.group : takes > 1 ? crypto.randomUUID() : null;
    try {
      if (!resume && takes > 1 && budget) {
        // the server asks about one take at a time, so takes under the threshold could add up past it unasked. A
        // refused estimate is left to the first take, which says why
        const quote = await unwrap(api.POST("/registry/estimate", { body: { ...body, route_policy: routePolicy } }))
          .catch(() => null);
        if (quote?.estimate_usd && quote.estimate_usd * takes > budget.confirm_over_usd) {
          setConfirm({ each: quote.estimate_usd, takes, group, route: quote.chosen_route_id ?? "" });
          return;
        }
      }
      for (let i = 0; i < takes; i++) {
        try {
          await create.mutateAsync({ ...body, route_policy: routePolicy, group_id: group, confirm_cost_usd: resume?.each ?? null });
        } catch (err) {
          if (err instanceof ApiError && err.status === 409) {
            const b = err.body as { estimate_usd: number; route_id: string };
            setConfirm({ each: b.estimate_usd, takes: takes - i, group, route: b.route_id });
            return;
          }
          toast.error(err instanceof Error ? err.message : "Could not start the generation");
          return;
        }
      }
    } finally {
      sending.current = false;
    }
  }

  if (!model || !mode) {
    return ( // drawn like the form below, so the header stays put (and keeps the focus) while a model loads
      <form className="flex h-full flex-col">
        <div className="flex-1 space-y-6 overflow-y-auto p-5 scrollbar-quiet">
          {header}
          {!model && modelError
            ? <LoadFailed what="the model" error={modelError} retry={reloadModel} className="mt-0" />
            : <p className="text-sm text-muted">Loading models…</p>}
        </div>
      </form>
    );
  }

  const drawn = params.filter((p) => p.type === "paths" && isVisible(p, values));
  const basic = params.filter((p) => p.type !== "paths" && p.group !== "advanced" && isVisible(p, values));
  const advanced = params.filter((p) => p.group === "advanced" && isVisible(p, values));
  const chosen = estimate.data?.candidates.find((c) => c.route_id === estimate.data?.chosen_route_id);
  const liveRef = estimate.data?.live_reference;

  return (
    <form
      className="flex h-full flex-col"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
      // Enter in a field (the seed, a number) would submit the form and start paid takes; Generate and the prompt's
      // own shortcut do that
      onKeyDown={(e) => {
        if (e.key === "Enter" && e.target instanceof HTMLInputElement) e.preventDefault();
      }}
    >
      <div className="flex-1 space-y-6 overflow-y-auto p-5 scrollbar-quiet">
        {header}
        <ModelPicker
          models={models}
          value={model.id}
          onChange={(id) => setDraft(studio, { modelId: id, mode: undefined })}
        />

        {modes.length > 1 && (
          <Segmented
            label="Mode"
            value={mode.id}
            options={modes.map((m) => m.id)}
            render={(id) => modes.find((m) => m.id === id)?.label}
            onChange={(id) => setDraft(studio, { mode: id })}
          />
        )}

        {mode.medias.filter((slot) => !slot.auto).map((slot) => (
          <MediaSlotField
            key={slot.role}
            slot={slot}
            value={draft.media[slot.role] ?? []}
            onAdd={(a) => addMedia(studio, slot.role, a, slot.max ?? 1)}
            onRemove={(id) => removeMedia(studio, slot.role, id)}
          />
        ))}

        {/* Drawn on the start frame, so it sits right under it rather than with the other settings. */}
        {drawn.map((p) => (
          <MotionPathsField
            key={p.name}
            param={p}
            value={values[p.name]}
            onChange={(v) => setParam(studio, model.id, p.name, v)}
            frame={(draft.media.start_image ?? [])[0]}
            aspect={String(values.aspect_ratio ?? model.aspect_ratios[0] ?? "16:9")}
          />
        ))}

        {mode.prompt !== "none" && (
          <PromptBox
            model={model}
            mode={mode.id}
            direction={body?.direction ?? null}
            value={draft.prompt}
            current={() => useDraft.getState()[studio].prompt}
            onChange={(prompt) => setDraft(studio, { prompt })}
            onSubmit={() => void submit()}
            placeholder={PLACEHOLDER[studio]}
          />
        )}

        {studio === "image" && mode.prompt !== "none" && (
          <StylePicker
            value={draft.direction.style as string | null | undefined}
            onChange={(style) => setDraft(studio, { direction: { ...draft.direction, style } })}
            aside={
              <button
                type="button"
                onClick={() => setStyling(true)}
                disabled={blockers.length > 0 || !body}
                title="The same take in 2 to 6 styles side by side; then you keep the one you like"
                className="text-2xs text-muted hover:text-chalk disabled:cursor-not-allowed disabled:opacity-45"
              >
                Try in several styles
              </button>
            }
          />
        )}

        {studio === "video" && mode.prompt !== "none" && (
          <KeyframeHint
            model={model}
            prompt={draft.prompt}
            params={sendParams}
            direction={body?.direction ?? null}
            hasStartFrame={(draft.media.start_image ?? []).length > 0 && Boolean(mode.medias.find((m) => m.role === "start_image"))}
          />
        )}

        {directed && (
          <DirectorPanel
            direction={draft.direction as Direction}
            onChange={(direction) => setDraft(studio, { direction: direction as Record<string, unknown> })}
            stills={model.output_type === "image"}
            cast={mentionSlugs(draft.prompt)}
          />
        )}

        {mode.prompt !== "none" && (
          <div>
            <button
              type="button"
              onClick={() => setShowCompiled((v) => !v)}
              aria-expanded={showCompiled}
              className="flex items-center gap-1.5 text-xs text-muted hover:text-chalk"
            >
              <ChevronDown className={cn("size-3.5 transition-transform", showCompiled && "rotate-180")} aria-hidden />
              See the prompt the model receives
            </button>
            {showCompiled && compiled.data && (
              <div className="mt-2 rounded-[var(--radius-control)] border border-line-soft bg-bay p-3">
                <p className="whitespace-pre-wrap text-xs leading-relaxed text-chalk">
                  {compiled.data.prompt || <span className="text-faint">Type a prompt first.</span>}
                </p>
                <p className="tabular mt-2 text-2xs text-faint">
                  {compiled.data.prompt.length} of {compiled.data.max_chars} characters, written for {model.name}
                </p>
                {compiled.data.warnings.map((w) => (
                  <p key={w} className="mt-1 text-2xs text-tungsten">
                    {w}
                  </p>
                ))}
              </div>
            )}
          </div>
        )}

        {basic.map((p) => (
          <ParamField key={p.name} param={p} value={values[p.name]} onChange={(v) => setParam(studio, model.id, p.name, v)} />
        ))}

        <ProviderField
          routes={model.routes}
          candidates={providers}
          value={pinned ?? ""}
          onChange={(id) => setDraft(studio, { routes: { ...draft.routes, [model.id]: id } })}
        />

        {(advanced.length > 0 || model.prompt.supports_negative) && (
          <div>
            <button
              type="button"
              onClick={() => setShowMore((v) => !v)}
              aria-expanded={showMore}
              className="flex items-center gap-1.5 text-xs text-muted hover:text-chalk"
            >
              <ChevronDown className={cn("size-3.5 transition-transform", showMore && "rotate-180")} aria-hidden />
              More settings
            </button>
            {showMore && (
              <div className="mt-4 space-y-6">
                {model.prompt.supports_negative && (
                  <label className="flex flex-col gap-2 text-xs text-muted">
                    Avoid
                    <textarea
                      rows={2}
                      value={draft.negativePrompt}
                      onChange={(e) => setDraft(studio, { negativePrompt: e.target.value })}
                      placeholder="What should not appear, e.g. text overlays, blur"
                      className="resize-y rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 py-2 text-sm text-chalk outline-none placeholder:text-faint focus:border-tungsten/60"
                    />
                  </label>
                )}
                {advanced.map((p) => (
                  <ParamField key={p.name} param={p} value={values[p.name]} onChange={(v) => setParam(studio, model.id, p.name, v)} />
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="space-y-3 border-t border-line-soft bg-panel/60 p-5">
        <div className="flex items-center justify-between gap-3">
          <span className="text-xs text-muted">Takes</span>
          <Segmented
            label="Number of takes"
            value={draft.takes}
            options={[1, 2, 3, 4]}
            onChange={(n) => setDraft(studio, { takes: n })}
          />
        </div>

        {/* when nothing can run it, the blocker below says why */}
        {!noRoute && <CostLine
          chosenUsd={estimate.data?.estimate_usd ?? null}
          isMock={chosen?.is_mock ?? false}
          isLocal={chosen?.provider_kind === "local"}
          etaSeconds={chosen?.eta_seconds ?? null}
          liveUsd={liveRef?.estimate_usd ?? null}
          liveProvider={liveRef?.provider_name ?? liveRef?.provider}
          takes={draft.takes}
          chosen={chosen}
          pending={estimate.isFetching}
        />}

        {blockers.length > 0 && (
          <ul className="space-y-1 text-xs text-tungsten" aria-live="polite">
            {blockers.map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
        )}

        <div className="lumen">
          <div aria-hidden className="lumen-glow ring-halo" />
          <Button
            type="submit"
            tone="ring"
            size="lg"
            className="w-full"
            data-busy={rendering || undefined}
            disabled={blockers.length > 0 || create.isPending}
          >
            {create.isPending ? "Starting…" : draft.takes > 1 ? `Generate ${draft.takes} takes` : "Generate"}
          </Button>
        </div>
        <button
          type="button"
          onClick={() => setComparing(true)}
          disabled={blockers.length > 0 || !body}
          className="w-full text-center text-xs text-muted hover:text-chalk disabled:cursor-not-allowed disabled:opacity-45"
        >
          Compare with other models
        </button>
      </div>
      {body && comparing && (
        <CompareDialog open={comparing} onClose={() => setComparing(false)} body={body} ops={mode.ops}
                       models={models.filter((m) => m.modes.some((x) => modeMatches(x, mode.ops)))} />
      )}
      {body && styling && <StylesDialog open={styling} onClose={() => setStyling(false)} body={body} ops={mode.ops} />}

      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title="Confirm this run"
        footer={
          <>
            <Button type="button" tone="ghost" onClick={() => setConfirm(null)}>
              Cancel
            </Button>
            <Button
              type="button"
              tone="primary"
              onClick={() => {
                const c = confirm;
                setConfirm(null);
                if (c) void submit(c);
              }}
            >
              Generate for {usd(confirm && confirm.each * confirm.takes)}
            </Button>
          </>
        }
      >
        This run is estimated at <strong className="text-chalk">{usd(confirm && confirm.each * confirm.takes)}</strong> on{" "}
        {confirm?.route}, which is above your confirmation threshold. You can change the threshold in
        Settings.
      </Dialog>
    </form>
  );
}

function useEstimate(body: CreateBody | null, routePolicy: string) {
  return useQuery({
    queryKey: ["estimate", body, routePolicy],
    queryFn: () => unwrap(api.POST("/registry/estimate", { body: { ...body!, route_policy: routePolicy } })),
    enabled: Boolean(body),
    // keep the last price while a new one loads, but not once an input it needs is gone
    placeholderData: (prev) => (body ? prev : undefined),
    retry: false,
  });
}

/** Auto (the cheapest provider that can run it, falling back to the next) or one pinned route, when there's a choice. */
function ProviderField({ routes, candidates, value, onChange }: {
  routes: Schemas["RouteSummary"][];
  candidates: Schemas["CandidateOut"][] | undefined;
  value: string;
  onChange: (routeId: string) => void;
}) {
  const id = useId();
  // in the estimate's order: the ones that can run first, cheapest first
  const rank = (routeId: string) => candidates?.findIndex((c) => c.route_id === routeId) ?? 0;
  const real = routes.filter((r) => !r.is_mock).sort((a, b) => rank(a.id) - rank(b.id));
  if (real.length < 2) return null;
  const pinned = real.find((r) => r.id === value);
  return (
    <Field
      label="Provider"
      htmlFor={id}
      hint={pinned
        ? `Runs only on ${pinned.provider_name}: if it fails there, it doesn't fall back to another provider.`
          + (pinned.pricing_verified ? ` Price checked ${pinned.pricing_verified}.` : "")
        : "The cheapest provider that can run it; if that one fails, the next one takes over."}
    >
      <Select
        id={id}
        value={value}
        onChange={onChange}
        options={[{ value: "", label: "Auto (cheapest)" }, ...real.map((r) => {
          const c = candidates?.find((x) => x.route_id === r.id);
          return {
            value: r.id,
            // a pinned provider's reason is said in full under the form; in the closed select it would be cut off
            label: [r.provider_name, c?.estimate_usd != null && usd(c.estimate_usd, { free: "free" }), r.id !== value && c?.reason]
              .filter(Boolean).join(" · "),
            disabled: c ? !c.eligible : false,
          };
        })]}
      />
    </Field>
  );
}

function hasDirection(d: Record<string, unknown> | undefined) {
  if (!d) return false;
  return Object.entries(d).some(([k, v]) => (k === "camera_moves" ? Array.isArray(v) && v.length > 0 : Boolean(v)));
}

export function duration(seconds: number) {
  if (seconds < 90) return `${Math.max(5, Math.round(seconds / 5) * 5)} s`;
  return `${Math.round(seconds / 60)} min`;
}

function CostLine({
  chosenUsd,
  isMock,
  isLocal,
  etaSeconds,
  liveUsd,
  liveProvider,
  takes,
  chosen,
  pending,
}: {
  chosen?: Schemas["CandidateOut"];
  pending: boolean;
  chosenUsd: number | null;
  isMock: boolean;
  isLocal: boolean;
  etaSeconds: number | null;
  liveUsd: number | null;
  liveProvider?: string;
  takes: number;
}) {
  const n = Math.max(1, takes);
  if (!chosen) {
    return (
      <p className="text-xs text-faint" aria-live="polite">
        {pending ? "Working out the cost…" : "The cost shows here once the required inputs are in."}
      </p>
    );
  }
  if (isLocal) {
    return (
      <p className="tabular text-xs text-muted">
        Free on this computer.
        {etaSeconds != null && (
          <span className="text-faint">
            {" "}
            About {duration(etaSeconds * n)}
            {n > 1 ? " for all takes, one at a time" : ""}.
          </span>
        )}
      </p>
    );
  }
  if (isMock) {
    return (
      <p className="tabular text-xs text-muted">
        Free mock run.
        {liveUsd != null && (
          <span className="text-faint">
            {" "}
            Live it would cost about {usd(liveUsd * n)}
            {liveProvider ? ` on ${liveProvider}` : ""}.
          </span>
        )}
      </p>
    );
  }
  return <CostPanel cost={chosenUsd} takes={n} chosen={chosen} />;
}
