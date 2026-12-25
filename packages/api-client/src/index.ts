import createClient from "openapi-fetch";
import type { components, paths } from "./schema";

export type { components, paths };
export type Schemas = components["schemas"];

export function createApiClient(baseUrl: string) {
  // when you go back or a tab is reopened, a browser otherwise shows its old copies without asking
  return createClient<paths>({ baseUrl, cache: "no-cache" });
}
