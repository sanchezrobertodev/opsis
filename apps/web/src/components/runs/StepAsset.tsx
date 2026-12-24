import { type Asset, ASSET_KIND, mediaUrl, pictureOf } from "@/lib/api";
import { cn } from "@/lib/cn";
import { OpensFullSize } from "@/components/ui/PictureViewer";

export const plays = (asset: Asset) => asset.kind === "video" || asset.kind === "mask_video";

export function Media({ asset, className }: { asset: Asset; className?: string }) {
  return plays(asset) ? (
    <video
      src={mediaUrl(asset.proxy_url ?? asset.url)}
      poster={mediaUrl(asset.poster_url)}
      aria-label={asset.title ?? undefined}
      controls
      playsInline
      preload={asset.poster_url ? "none" : undefined} // a run can list dozens of clips
      className={cn("bg-black", className)}
    />
  ) : asset.kind === "audio" ? (
    <audio src={mediaUrl(asset.url)} controls className={cn("w-full", className)} />
  ) : (
    <OpensFullSize src={mediaUrl(asset.url)!} title={asset.title ?? "Picture"} className="w-full">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={mediaUrl(asset.url)} alt="" className={className} />
    </OpensFullSize>
  );
}

/** A step's result, small: a player for a clip or sound, a picture where there is one, else its name. */
export function StepAsset({ asset }: { asset: Asset }) {
  if (plays(asset)) return <Media asset={asset} className="h-36 min-w-44 max-w-full rounded-[var(--radius-frame)]" />;
  const picture = pictureOf(asset);
  if (picture) {
    const still = asset.kind === "image" || asset.kind === "mask";
    const img = (
      // eslint-disable-next-line @next/next/no-img-element
      <img src={picture} alt={still ? "" : asset.title ?? ""} className="size-full object-cover" />
    );
    return (
      <span className="h-16 w-28 overflow-hidden rounded-[var(--radius-frame)] bg-bay">
        {still ? <OpensFullSize src={mediaUrl(asset.url)!} title={asset.title ?? "Picture"} className="size-full">{img}</OpensFullSize> : img}
      </span>
    );
  }
  if (asset.kind === "audio") {
    return <audio src={mediaUrl(asset.url)} controls aria-label={asset.title ?? "Sound"} className="h-10 w-64" />;
  }
  return (
    <span className="flex h-16 w-28 items-center justify-center rounded-[var(--radius-frame)] bg-bay px-2 text-center text-2xs text-muted">
      {asset.title ?? ASSET_KIND[asset.kind] ?? asset.kind}
    </span>
  );
}
