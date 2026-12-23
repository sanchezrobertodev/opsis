# Optional Pika route for Seedance 2.6

Rates and fields verified 2026-12-23 against Pika's live catalog; the quote behavior on 2026-10-25, with Seedance 2.5.
No paid generation was run.

Paste the key in **Settings > Providers**, or set `PIKA_API_KEY` in `.env`. No extra SDK is needed.
Select Seedance 2.6 or 2.6 Flash and pin the Pika provider (`seedance-2.6@pika`, `seedance-2.6-flash@pika`). Without a
key the live route is unavailable. Existing Mock/Mixed/Live controls still apply; for a restricted trial, use Mixed
with `LIVE_ROUTE_ALLOWLIST=seedance-2.6@pika`. Cheapest-healthy routing may still prefer Replicate for text/image
generation. For references, editing and extension Pika bills about half of fal's price on 2.6 and 20% less on Flash, but
a job with a clip shows, and holds, more than fal's until it settles (see Cost).

Supported: text, first/optional last frame, multi-shot, multi-shot from a frame, omni references, edit and
extension at 720p, 1080p and 4K (Flash: 720p and 1080p) and 4–30s lengths, with a seed. Edit/extend explicitly
select the task and adaptive shape instead of asking Pika to infer it. Draft-to-final is not exposed. Image/audio/video
uploads go directly to Pika; no fal key or storage bucket is required. Local audio references must be WAV/MP3, videos
MP4/MOV. Video/audio refs must each be 2–30s and total at most 30s per kind. Upload caps are 20 MB for images, 15 MB
audio, 50 MB video.

## Cost

Pika API Club charges $10/month membership plus generation usage, with $10 of credit every month, on its
[pricing page](https://dev.pika.art/pricing). Membership is not included in the Studio per-job budget.
The [Seedance rates](https://dev.pika.art/models/bytedance/seedance-2.6/reference-to-video/pricing), per million
tokens (width x height x 24 / 1024 a second):

| | 720p | 1080p | 4K |
| --- | --- | --- | --- |
| Seedance 2.6 | $11.30 | $12.40 | $5.00 |
| Seedance 2.6 with a video input | $6.80 | $7.40 | $3.10 |
| Seedance 2.6 Flash | $7.40 | $8.20 | |
| Seedance 2.6 Flash with a video input | $4.50 | $5.00 | |

Video-input jobs bill input plus output duration; editing uses input length for output. Audio on/off has the same rate.
For text and frames at 720p, Replicate costs about the same on 2.6 ($0.25/s) and less on Flash ($0.10/s against $0.16).

The registry reserves nominal tokens with 12% headroom. The free quote endpoint reserves about 10% above nominal cost:
with Seedance 2.5 a 5s 720p text job quoted $1.334729, versus about $1.21338 nominal usage. It also counts any input
clip as 30s, and an edit as 60s, so an edit of a 5s clip at 720p is held at about $9.87 and settles at about $1.47.
These are estimates, not hard provider spending caps. Actual billing depends on reported tokens and account pricing.
The adapter checks the free live quote against the Studio reservation and checks prepaid balance or remaining
invoice-cycle allowance before submitting. A higher quote blocks submission so pricing can be reviewed; it never
silently increases the budget.

The Settings balance card reads actual Pika spending capacity. Completed jobs reconcile to the provider's
settled `charge_micro_usd`, including an explicit zero. Tokens alone do not substitute for a receipt.
If terminal billing remains unavailable after short bounded retries, the job is parked as unknown for
reconciliation instead of inventing a charge or submitting another generation.

## Saving and failures

The adapter submits once with an attempt-specific idempotency key and polls the returned job ID. Dropped
submit responses remain unknown and are never automatically resubmitted. Documented rejected-job envelopes
are polled even when their HTTP status is 403/429/503, so their final billing and error codes are retained.
Completed output is downloaded through normal Studio ingest and saved to the local media library as MP4.
API credentials are sent only to Pika's API origin, never to upload storage or a redirected CDN.

Pika has no generation cancellation endpoint. Canceling in Studio may leave the paid job running remotely.
Its DELETE operation erases stored inputs/outputs; the adapter deliberately does not call it for cancellation.
Only successful generations are billed under Pika's documented policy. Missing/deleted outputs after a
completed generation park the job for investigation rather than trigger another paid render.

Sources: [API index](https://dev.pika.art/llms.txt), [OpenAPI](https://dev.pika.art/openapi.json),
[live catalog](https://api.dev.pika.art/catalog/apis/bytedance/seedance-2.6/reference-to-video?expand=inputs),
[operation specification](https://dev.pika.art/llms/bytedance/seedance-2.6/reference-to-video).
