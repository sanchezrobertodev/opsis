import type { Research as Found } from "@/lib/faceless";
import type { Step } from "@/lib/runs";

/** The facts Claude wrote an episode from, and where each comes from. Open while its script waits for approval. */
export function Research({ step, open }: { step: Step; open: boolean }) {
  const { facts, sources, unread } = step.output as Found;
  return (
    <div className="mt-2 pl-6 text-xs">
      {unread.length > 0 && (
        <p className="mb-2 leading-relaxed text-tungsten [overflow-wrap:anywhere]">
          Couldn&rsquo;t open {unread.join(", ")}. The script doesn&rsquo;t use {unread.length === 1 ? "it" : "them"}.
        </p>
      )}
      <details open={open}>
        <summary className="cursor-pointer text-muted hover:text-chalk">
          What it&rsquo;s written from: {sources.length} {sources.length === 1 ? "source" : "sources"}
        </summary>
        <p className="mt-2 text-sm leading-relaxed whitespace-pre-line">{facts}</p>
        <ol className="mt-3 flex flex-col gap-2">
          {sources.map((s, i) => (
            <li key={s.url} className="grid grid-cols-[2rem_1fr] gap-x-2">
              <span className="tabular text-faint">[{i + 1}]</span>
              <span className="min-w-0 [overflow-wrap:anywhere]">
                <a href={s.url} target="_blank" rel="noreferrer" className="text-chalk underline">{s.title}</a>
                <span className="text-faint"> {URL.parse(s.url)?.hostname}</span>
                {s.quote && <q className="block text-faint">{s.quote}</q>}
              </span>
            </li>
          ))}
        </ol>
      </details>
    </div>
  );
}
