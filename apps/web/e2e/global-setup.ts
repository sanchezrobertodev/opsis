// e2e never spends: before any spec, the studio must run generation and Claude in mock mode. Playwright starts the
// dev stack (webServer) before this runs.
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";

export default async function globalSetup() {
  const res = await fetch(`${API}/health`).catch((e: Error) => {
    throw new Error(`e2e needs the API at ${API}: ${e.message}`);
  });
  const health = (await res.json()) as { provider_mode?: string; llm_mode?: string };
  if (health.provider_mode !== "mock" || health.llm_mode !== "mock") {
    throw new Error(
      `e2e runs only in mock mode; ${API} has generation "${health.provider_mode}" and Claude "${health.llm_mode}". ` +
        "Set PROVIDER_MODE=mock and LLM_MODE=mock (or the Settings switch) first.",
    );
  }
}
