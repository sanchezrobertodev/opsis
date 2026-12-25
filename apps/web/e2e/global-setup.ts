// e2e never spends: before any spec, the studio must run generation and Claude in mock mode. Playwright starts the
// dev stack (webServer) before this runs.
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8400";
const token = process.env.E2E_ACCESS_TOKEN; // without it, a studio that asks for one says only that it's up

export default async function globalSetup() {
  // Playwright waits for the web app only; the API (uv, migrations checked) can take a little longer to answer
  let res: Response | undefined;
  for (let tries = 0; !res; tries++) {
    res = await fetch(`${API}/health`, { headers: token ? { Authorization: `Bearer ${token}` } : {} }).catch((e: Error) => {
      if (tries >= 90) throw new Error(`e2e needs the API at ${API}: ${e.message}`);
      return undefined;
    });
    if (!res) await new Promise((r) => setTimeout(r, 1000));
  }
  const health = (await res.json()) as { provider_mode?: string; llm_mode?: string };
  if (health.provider_mode !== "mock" || health.llm_mode !== "mock") {
    throw new Error(
      `e2e runs only in mock mode; ${API} has generation "${health.provider_mode}" and Claude "${health.llm_mode}". ` +
        "Set PROVIDER_MODE=mock and LLM_MODE=mock (or the Settings switch) first.",
    );
  }
}
