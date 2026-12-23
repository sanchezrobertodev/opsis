"use client";

import { toast } from "sonner";
import { useCheckAgain } from "@/lib/queries";
import { Button } from "@/components/ui/controls";

/** Asks the provider about a take whose outcome is unknown, so one it finished (and billed) isn't thrown away. */
export function CheckAgain({ id }: { id: string }) {
  const check = useCheckAgain();
  return (
    <Button type="button" size="sm" disabled={check.isPending}
            title="Ask the provider about this take again: a finished result is saved."
            onClick={() => check.mutate(id, {
              onError: (e) => toast.error(e instanceof Error ? e.message : "Couldn't ask the provider"),
            })}>
      Check again
    </Button>
  );
}
