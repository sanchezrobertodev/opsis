"use client";

import { useEffect } from "react";
import { Button } from "@/components/ui/controls";

/** A page that broke: the side bar and top bar stay, so another page is one click away. */
export default function PageError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <div className="p-6" role="alert">
      <h1 className="type-title text-xl">This page ran into a problem</h1>
      <p className="mt-2 max-w-md text-sm leading-relaxed text-muted">
        {error instanceof Error && error.message ? `${error.message}. ` : ""}Your takes and saved work are safe on the server.
      </p>
      <div className="mt-4 flex gap-2">
        <Button size="sm" onClick={() => retry()}>Try again</Button>
        <Button size="sm" tone="ghost" onClick={() => window.location.reload()}>Reload the page</Button>
      </div>
    </div>
  );
}
