import type { Metadata } from "next";
import { Suspense } from "react";
import { YouTube } from "@/components/youtube/YouTube";

export const metadata: Metadata = { title: "YouTube" };

/** Google sends the browser back here after the sign-in, with `code` and `state` in the address. */
export default function YouTubePage() {
  return (
    <Suspense>
      <YouTube />
    </Suspense>
  );
}
