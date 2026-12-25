"use client";

import { Search, X } from "lucide-react";
import { createContext, forwardRef, useContext, useEffect, useId, useLayoutEffect, useRef } from "react";
import { cn } from "@/lib/cn";

// ---------------------------------------------------------------- Button

const BUTTON =
  "inline-flex items-center justify-center gap-2 rounded-[var(--radius-control)] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45";
const TONE = {
  primary: "bg-tungsten text-bay hover:bg-[#f5b955]",
  // the studio's main action (Generate): the icon's ring as its border, see globals.css
  ring: "ring-button text-chalk",
  quiet: "bg-raised text-chalk hover:bg-line",
  ghost: "text-muted hover:bg-raised hover:text-chalk",
  danger: "bg-fault/15 text-fault hover:bg-fault/20",
};
const SIZE = { sm: "h-8 px-3 text-xs", md: "h-10 px-4 text-sm", lg: "h-12 px-5 text-[15px]" };

export type ButtonProps = React.ButtonHTMLAttributes<HTMLButtonElement> & {
  tone?: keyof typeof TONE | null;
  size?: keyof typeof SIZE | null;
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(({ className, tone, size, ...props }, ref) => (
  <button ref={ref} className={cn(BUTTON, TONE[tone ?? "quiet"], SIZE[size ?? "md"], className)} {...props} />
));
Button.displayName = "Button";

// ---------------------------------------------------------------- Field label

/** The id a `Field` gives the slider or menu inside it, so its label names it. */
const FieldId = createContext<string | undefined>(undefined);

export function Field({
  label,
  hint,
  htmlFor,
  children,
  aside,
}: {
  label: string;
  hint?: string;
  htmlFor?: string;
  children: React.ReactNode;
  aside?: React.ReactNode;
}) {
  const own = useId();
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={htmlFor ?? own} className="text-xs text-muted">
          {label}
        </label>
        {aside}
      </div>
      <FieldId value={htmlFor ? undefined : own}>{children}</FieldId>
      {hint && <p className="text-2xs text-faint">{hint}</p>}
    </div>
  );
}

// ---------------------------------------------------------------- Option rows

const STEPS: Record<string, number> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };

/** A row of options (the `role="radio"` ones in it): one Tab stop, where the arrow keys pick the next one. */
export function OptionRow({ label, manual, children, ...rest }: {
  label: string; className?: string; style?: React.CSSProperties; children: React.ReactNode;
  /** The arrows only move along; Space or Enter picks. For a choice that costs money the moment it's made. */
  manual?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const options = () => [...ref.current!.querySelectorAll<HTMLElement>("[role=radio]:not(:disabled)")];
  // the option the arrows have come to while the focus is here, so Shift+Tab leaves the row; else the picked one
  const setStop = () => {
    const all = options();
    const stop = all.find((o) => o === document.activeElement) ?? all.find((o) => o.ariaChecked === "true") ?? all[0];
    for (const o of all) o.tabIndex = o === stop ? 0 : -1;
  };
  useLayoutEffect(setStop);
  return (
    <div {...rest} ref={ref} role="radiogroup" aria-label={label} onFocus={setStop} onBlur={setStop} onKeyDown={(e) => {
      const all = options();
      const at = all.indexOf(e.target as HTMLElement);
      const to = e.key === "Home" ? 0 : e.key === "End" ? all.length - 1
        : STEPS[e.key] ? (at + STEPS[e.key] + all.length) % all.length : -1;
      if (at < 0 || to < 0 || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault(); // the page would scroll
      if (to === at) return;
      all[to].focus();
      if (!manual) all[to].dispatchEvent(new MouseEvent("click", { bubbles: true })); // an SVG option has no click()
    }}>
      {children}
    </div>
  );
}

// ---------------------------------------------------------------- Segmented

export function Segmented<T extends string | number>({
  value,
  options,
  onChange,
  label,
  render,
  columns,
  manual,
}: {
  value: T | undefined;
  options: readonly T[];
  onChange: (v: T) => void;
  label: string;
  render?: (v: T) => React.ReactNode;
  /** Even rows of this many, for more options than one row holds. */
  columns?: number;
  manual?: boolean;
}) {
  return (
    <OptionRow label={label} manual={manual} style={columns ? { gridTemplateColumns: `repeat(${columns}, 1fr)` } : undefined}
               className={cn("gap-1 rounded-[var(--radius-control)] bg-bay p-1", columns ? "grid" : "flex flex-wrap")}>
      {options.map((opt) => {
        const selected = opt === value;
        return (
          <button
            key={String(opt)}
            type="button"
            role="radio"
            aria-checked={selected}
            onClick={() => onChange(opt)}
            className={cn(
              "tabular flex-1 rounded-[4px] px-2.5 py-1.5 text-xs transition-colors",
              selected ? "lumen-selected bg-select text-chalk" : "text-muted hover:text-chalk",
            )}
          >
            {/* the option is never narrower than its longest word (or a 40px target), however many share the row */}
            <span className="inline-block min-w-5">{render ? render(opt) : String(opt)}</span>
          </button>
        );
      })}
    </OptionRow>
  );
}

/** Aspect ratio picker: each option drawn at its own proportions. */
export function AspectPicker({
  value,
  options,
  onChange,
}: {
  value: string | undefined;
  options: readonly string[];
  onChange: (v: string) => void;
}) {
  return (
    <OptionRow label="Aspect ratio" className="flex flex-wrap gap-1.5">
      {options.map((opt) => {
        const [w, h] = opt.split(":").map(Number);
        const scale = 18 / Math.max(w, h);
        const selected = opt === value;
        return (
          <button
            key={opt}
            type="button"
            role="radio"
            aria-checked={selected}
            onClick={() => onChange(opt)}
            className={cn(
              "flex h-12 min-w-12 flex-col items-center justify-center gap-1 rounded-[var(--radius-control)] border px-2 transition-colors",
              selected ? "lumen-selected border-transparent bg-select text-chalk" : "border-line-soft text-muted hover:border-line hover:text-chalk",
            )}
          >
            <span
              aria-hidden
              className={cn("rounded-[2px] border", selected ? "border-tungsten" : "border-current")}
              style={{ width: w * scale, height: h * scale }}
            />
            <span className="tabular text-2xs">{opt}</span>
          </button>
        );
      })}
    </OptionRow>
  );
}

// ---------------------------------------------------------------- Switch

export function Switch({
  checked,
  onChange,
  label,
  id,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  id?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative h-6 w-10 shrink-0 rounded-full transition-colors",
        checked ? "bg-tungsten" : "bg-line",
      )}
    >
      <span
        aria-hidden
        className={cn(
          "absolute top-1 size-4 rounded-full bg-chalk transition-[left]",
          checked ? "left-5 bg-bay" : "left-1",
        )}
      />
    </button>
  );
}

/** A switch with its name and what it does beside it. */
export function Toggle({ label, hint, checked, onChange }: { label: string; hint: string; checked: boolean;
                                                     onChange: (v: boolean) => void }) {
  return (
    <label className="flex items-center justify-between gap-4 text-sm">
      <span>
        {label}
        <span className="block text-2xs text-faint">{hint}</span>
      </span>
      <Switch label={label} checked={checked} onChange={onChange} />
    </label>
  );
}

// ---------------------------------------------------------------- Slider

export function Slider({
  value,
  min,
  max,
  step = 1,
  onChange,
  id,
  label,
  format,
}: {
  value: number;
  min: number;
  max: number;
  step?: number;
  onChange: (v: number) => void;
  id?: string;
  /** Its name when the `Field` around it holds more than this. */
  label?: string;
  format?: (v: number) => string;
}) {
  const field = useContext(FieldId);
  const pct = ((value - min) / (max - min || 1)) * 100;
  return (
    <div className="flex items-center gap-3">
      <input
        id={id ?? (label ? undefined : field)}
        type="range"
        aria-label={label}
        aria-valuetext={format?.(value)}
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="h-1.5 flex-1 cursor-pointer appearance-none rounded-full accent-tungsten"
        style={{
          background: `linear-gradient(to right, var(--color-tungsten) ${pct}%, var(--color-line) ${pct}%)`,
        }}
      />
      <span className="tabular w-12 text-right text-sm text-chalk">{format ? format(value) : value}</span>
    </div>
  );
}

// ---------------------------------------------------------------- Select

export function Select({
  value,
  options,
  onChange,
  id,
}: {
  value: string;
  options: { value: string; label: string; disabled?: boolean }[];
  onChange: (v: string) => void;
  id?: string;
}) {
  const field = useContext(FieldId);
  return (
    <select
      id={id ?? field}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="h-10 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 text-sm text-chalk outline-none focus:border-tungsten/60"
    >
      {options.map((o) => (
        <option key={o.value} value={o.value} disabled={o.disabled}>
          {o.label}
        </option>
      ))}
    </select>
  );
}

// ---------------------------------------------------------------- Search

/** What to look for on the server, told a moment after the last key. It shows `value` again when that changes elsewhere
 * (a link that clears the search), never over what's being typed. */
export function SearchBox({ value, onSearch, label, placeholder, className }: {
  value: string; onSearch: (q: string) => void; label: string; placeholder: string; className?: string;
}) {
  const box = useRef<HTMLInputElement>(null);
  const wait = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(wait.current), []);
  useEffect(() => {
    if (box.current && box.current !== document.activeElement) box.current.value = value;
  }, [value]);
  return (
    <label className={cn("flex h-9 items-center gap-2 rounded-[var(--radius-control)] border border-line-soft bg-bay px-3 focus-within:border-tungsten/60",
                         className)}>
      <Search className="size-4 shrink-0 text-faint" aria-hidden />
      <input
        ref={box}
        type="search"
        defaultValue={value}
        maxLength={200}
        onChange={(e) => {
          const q = e.target.value.trim();
          clearTimeout(wait.current);
          wait.current = setTimeout(() => onSearch(q), 250);
        }}
        placeholder={placeholder}
        aria-label={label}
        className="min-w-0 flex-1 bg-transparent text-sm text-chalk outline-none placeholder:text-faint"
      />
    </label>
  );
}

// ---------------------------------------------------------------- Paged lists and load failures

/** "Load more" under a paged list (useGenerations, useAssets, useRuns), shown while older items remain. */
export function LoadMore({ query }: {
  query: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown };
}) {
  if (!query.hasNextPage) return null;
  return (
    <div className="mt-4 flex justify-center">
      <Button type="button" size="sm" tone="ghost" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
        {query.isFetchingNextPage ? "Loading…" : "Load more"}
      </Button>
    </div>
  );
}

/** A list or page that couldn't load, said as such: never "nothing here", which during a deploy reads as lost work. */
export function LoadFailed({ what, error, retry, className }: {
  what: string; error: unknown; retry: () => unknown; className?: string;
}) {
  return (
    <div className={cn("mt-20 max-w-md", className)} role="alert">
      <p className="type-title text-xl">Couldn&rsquo;t load {what}</p>
      <p className="mt-2 text-sm leading-relaxed text-muted">
        {error instanceof Error ? `${error.message}. ` : ""}Nothing was deleted; the studio may be restarting.
      </p>
      <Button type="button" size="sm" className="mt-4" onClick={() => void retry()}>Try again</Button>
    </div>
  );
}

// ---------------------------------------------------------------- Dialog

export function Dialog({
  open,
  onClose,
  title,
  children,
  footer,
  wide,
  keepOpen,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  wide?: boolean | "full";
  /** Asked before Escape or the backdrop closes it: true keeps it open (unsaved edits the person chose to keep). */
  keepOpen?: () => boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  const pressed = useRef(false); // the last press began on the backdrop
  const titleId = useId();
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (open && !el.open) {
      // showModal focuses the first control: the dialog's own, not Close; or the one marked (e.g. the current choice)
      if (bar.current) bar.current.inert = true;
      el.showModal();
      if (bar.current) bar.current.inert = false;
      el.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    }
    if (!open && el.open) el.close();
  }, [open]);
  // Taken off the page while open (its parent stopped drawing it): close it first, so focus goes back to what opened
  // it instead of the page's start. A layout cleanup runs while it's still on the page.
  useLayoutEffect(() => {
    const el = ref.current;
    return () => el?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      // React re-dispatches a nested <dialog>'s close to every ancestor dialog; only react to our own, and not to one
      // shown again since (React's development double mount closes and reopens it)
      onClose={(e) => e.target === e.currentTarget && !e.currentTarget.open && onClose()}
      onCancel={(e) => { if (e.target === e.currentTarget && keepOpen?.()) e.preventDefault(); }}
      onPointerDown={(e) => { pressed.current = e.target === ref.current; }}
      // a click on the backdrop closes it, but not the end of a drag that began inside (selecting text past its edge)
      onClick={(e) => e.target === ref.current && pressed.current && !keepOpen?.() && onClose()}
      // A dialog drawn inside a form (the Create form's pickers) belongs to it: Enter in its search box would submit
      // that form and start takes. A form inside the dialog still submits on Enter.
      onKeyDown={(e) => {
        const t = e.target;
        if (e.key === "Enter" && t instanceof HTMLInputElement && t.form && !e.currentTarget.contains(t.form)) e.preventDefault();
        // Chrome lets `cancel` hold only the first Escape; stopping the key itself holds them all
        if (e.key === "Escape" && keepOpen && !e.defaultPrevented && (t as Element).closest("dialog") === e.currentTarget) {
          e.preventDefault();
          if (!keepOpen()) onClose();
        }
      }}
      className={cn(
        "m-auto w-[calc(100%-2rem)] scroll-pt-20 rounded-[var(--radius-panel)] border border-line bg-sheet p-0 text-chalk backdrop:bg-black/60",
        wide === "full" ? "max-w-none" : wide ? "max-w-3xl" : "max-w-md",
      )}
    >
      {open && (
        <div className="flex flex-col gap-4 px-6 pb-6">
          <div ref={bar} className="sticky top-0 z-30 -mx-6 -mb-4 flex items-start justify-between gap-4 bg-sheet px-6 pt-5 pb-4">
            <h2 id={titleId} className="type-title min-w-0 pt-0.5 text-lg">
              {title}
            </h2>
            <button type="button" aria-label="Close" onClick={() => { if (!keepOpen?.()) onClose(); }}
                    className="-mr-2 grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-raised hover:text-chalk">
              <X className="size-4" aria-hidden />
            </button>
          </div>
          <div className="text-sm text-muted">{children}</div>
          {footer && <div className="flex justify-end gap-2 pt-2">{footer}</div>}
        </div>
      )}
    </dialog>
  );
}
