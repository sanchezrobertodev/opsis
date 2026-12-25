"use client";

import { useId, useState } from "react";
import { toast } from "sonner";
import { type Asset, pictureOf } from "@/lib/api";
import { type Entry, shotName } from "@/lib/cut";
import { AS_FILMED, type Grade, GRADES, matchGrade } from "@/lib/grade";
import { Button, Field, Select, Slider } from "@/components/ui/controls";

/** Colour sliders, for one shot's take or for the whole film; `children` go above them. */
export function GradeEditor({ label, value, onChange, children }: {
  label: string; value: Grade | null | undefined; onChange: (g: Grade | null) => void; children?: React.ReactNode;
}) {
  const id = useId();
  const grade = value ?? AS_FILMED;
  const changed = GRADES.some((g) => grade[g.id]);
  return (
    <details className="text-sm">
      <summary className="cursor-pointer text-xs text-muted hover:text-chalk">{label}{changed && " (changed)"}</summary>
      <div className="mt-3 flex flex-col gap-3">
        {children}
        {GRADES.map((g) => (
          <Field key={g.id} label={g.label} htmlFor={id + g.id}>
            <Slider id={id + g.id} value={grade[g.id]} min={-1} max={1} step={0.01}
                    format={(v) => `${v > 0 ? "+" : ""}${Math.round(v * 100)}`} onChange={(v) => onChange({ ...grade, [g.id]: v })} />
          </Field>
        ))}
        {changed && <Button size="sm" className="self-start" onClick={() => onChange(null)}>Back to how it was filmed</Button>}
      </div>
    </details>
  );
}

/** The pixels of a clip's still, made small. shortcut: the still ingest took, not the part the shot plays; take one from
 * the used part if a match misses on clips whose light changes. */
async function stillOf(asset: Asset): Promise<Uint8ClampedArray> {
  const r = await fetch(pictureOf(asset) ?? "", { credentials: "include" });
  if (!r.ok) throw new Error(`The picture of that shot didn’t come (${r.status}).`);
  const [w, h] = [64, 36];
  const canvas = Object.assign(document.createElement("canvas"), { width: w, height: h });
  const ctx = canvas.getContext("2d", { willReadFrequently: true })!;
  ctx.drawImage(await createImageBitmap(await r.blob()), 0, 0, w, h);
  return ctx.getImageData(0, 0, w, h).data;
}

/** A shot's colour, set by hand or to match another shot as it looks in the cut. */
export function ShotColour({ entry, entries, onChange }: { entry: Entry; entries: Entry[]; onChange: (g: Grade | null) => void }) {
  const id = useId();
  const [busy, setBusy] = useState(false);
  const others = entries.filter((e) => e.asset && e.item.id !== entry.item.id);

  async function match(other: Entry) {
    setBusy(true);
    try {
      const [mine, theirs] = await Promise.all([stillOf(entry.asset!), stillOf(other.asset!)]);
      onChange(matchGrade(mine, theirs, other.shot?.grade));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn’t read the shots’ pictures");
    } finally {
      setBusy(false);
    }
  }
  return (
    <GradeEditor label="Colour" value={entry.shot?.grade} onChange={onChange}>
      {others.length > 0 && (
        <Field label="Match to another shot" htmlFor={id}>
          <Select id={id} value="" onChange={(v) => { const other = others.find((e) => e.item.id === v); if (other) void match(other); }}
                  options={[{ value: "", label: busy ? "Matching…" : "Pick the shot to match" },
                            ...others.map((e) => ({ value: e.item.id, label: `${shotName(e)}: ${e.shot?.action ?? ""}`.slice(0, 60) }))]} />
        </Field>
      )}
    </GradeEditor>
  );
}
