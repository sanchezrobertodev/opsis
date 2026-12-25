"use client";

import { LoaderCircle } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn, usd } from "@/lib/cn";
import { useBudget, useGenerations, useRegistry } from "@/lib/queries";
import { isActive } from "@/lib/api";
import { useConnection } from "@/lib/realtime";
import { STUDIOS } from "@/lib/studios";

export function TopBar() {
  const pathname = usePathname();
  const studio = STUDIOS.find((s) => pathname === s.href || pathname.startsWith(`${s.href}/`));
  const { data: registry } = useRegistry();
  const { data: budget } = useBudget();
  const { data: gens } = useGenerations();
  const connection = useConnection();
  const running = gens?.items.filter((g) => isActive(g.status)).length ?? 0;
  const mode = registry?.provider_mode;
  const claudeBilled = mode === "mock" && budget?.llm_mode === "live"; // it has its own switch
  // [before, what a narrow window shows, after]
  const label = claudeBilled ? ["Mock generations, ", "Claude billed"] : mode === "mock" ? ["", "Mock", " mode, nothing is billed"]
    : mode === "mixed" ? ["", "Mixed", " mode"] : ["", "Live"];

  return (
    <header className="flex h-14 shrink-0 items-center gap-4 border-b border-line-soft px-5 max-sm:gap-2 max-sm:px-4">
      <h1 className="type-title min-w-0 text-lg max-sm:line-clamp-2 max-sm:text-base max-sm:leading-5 sm:truncate">{studio?.name ?? "Studio"}</h1>

      <div className="ml-auto flex shrink-0 items-center gap-2 whitespace-nowrap text-xs text-muted max-sm:gap-1.5">
        {running > 0 && (
          <span role="status" title="Generations rendering now"
                className="render-chip tabular inline-flex items-center gap-1.5 rounded-full border border-tungsten/40 px-3 py-1 text-chalk max-sm:px-2">
            <LoaderCircle className="size-3.5 animate-spin text-tungsten" aria-hidden />
            <span>{running}<span className="max-md:sr-only"> rendering</span></span>
          </span>
        )}
        {mode && (
          <Link
            href="/settings"
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 transition-colors max-sm:px-2",
              mode === "mock" && !claudeBilled
                ? "border-line-soft hover:bg-chalk/5 hover:text-chalk"
                : "border-tungsten/30 bg-tungsten/10 text-tungsten hover:bg-tungsten/20",
            )}
            title={
              claudeBilled
                ? "Generations use the local mock provider, but Claude's writing is live and billed."
                : mode === "mock"
                ? "Generations use the local mock provider. Nothing is billed."
                : "Generations call real providers and are billed."
            }
          >
            {mode === "mock" && <span className="size-1.5 rounded-full bg-steel" aria-hidden />}
            <span>
              <span className="max-md:sr-only">{label[0]}</span>{label[1]}<span className="max-md:sr-only">{label[2]}</span>
            </span>
          </Link>
        )}
        {budget && (
          <Link href="/settings/spending" className="readout rounded-full border border-line-soft px-3 py-1 transition-colors hover:bg-chalk/5 hover:text-chalk max-sm:px-2">
            {usd(budget.today_usd)}<span className="max-md:sr-only"> today</span>
          </Link>
        )}
        <span
          className={cn(
            "size-2 shrink-0 rounded-full",
            connection === "live" ? "bg-done" : connection === "connecting" ? "bg-tungsten-dim" : "bg-fault",
          )}
          role="status"
          aria-label={
            connection === "live" ? "Live updates connected" : connection === "connecting" ? "Connecting" : "API offline"
          }
          title={
            connection === "live"
              ? "Live updates connected"
              : connection === "connecting"
                ? "Connecting to the API"
                : "API offline. Start it with pnpm dev."
          }
        />
      </div>
    </header>
  );
}
