import { readFileSync } from "node:fs";
import { isRendererPath } from "./security";
import { GenerationEventParser } from "./generation-stream";
import type { GenerationEvent } from "../shared/contracts";

interface GatewayClientOptions { baseUrl: string; token: string; allowTestPort?: boolean }

export function redactGatewayError(value: string): string {
  return value
    .replace(/Bearer[ \t]+[^\s"'<>]+/gi, "Bearer [redacted]")
    .replace(/(?:[A-Za-z]:[\\/]|\/)[^\r\n"'<>|]*gateway\.token/gi, "[credential path]");
}

export class GatewayClient {
  readonly #baseUrl: URL;
  readonly #token: string;

  constructor(options: GatewayClientOptions) {
    const base = new URL(options.baseUrl);
    if (base.protocol !== "http:" || base.hostname !== "127.0.0.1" ||
        (!options.allowTestPort && base.port !== "8077") || !base.port) {
      throw new Error("Gateway base URL must be the fixed loopback endpoint");
    }
    if (!options.token.trim()) throw new Error("Gateway credential is unavailable");
    this.#baseUrl = base;
    this.#token = options.token.trim();
  }

  static fromTokenFile(tokenPath: string): GatewayClient {
    return new GatewayClient({
      baseUrl: "http://127.0.0.1:8077",
      token: readFileSync(tokenPath, "utf8").trim()
    });
  }

  toJSON(): object { return { kind: "GatewayClient" }; }

  async request<T>(rendererPath: string, init: RequestInit = {}): Promise<T> {
    if (!isRendererPath(rendererPath)) throw new Error("Refused non-local gateway path");
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    headers.set("Authorization", `Bearer ${this.#token}`);
    const response = await fetch(new URL(rendererPath, this.#baseUrl), {
      ...init,
      headers
    });
    const text = await response.text();
    if (!response.ok) {
      let detail = `Gateway request failed (${response.status})`;
      try {
        const payload = JSON.parse(text) as { detail?: unknown };
        if (typeof payload.detail === "string") detail = payload.detail;
      } catch { /* retain status-only diagnostic */ }
      throw new Error(redactGatewayError(detail));
    }
    if (!text) return {} as T;
    return JSON.parse(text) as T;
  }

  async streamEvents(rendererPath: string, signal: AbortSignal,
    onEvent: (event: GenerationEvent) => void): Promise<void> {
    if (!isRendererPath(rendererPath)) throw new Error("Refused non-local gateway path");
    const response = await fetch(new URL(rendererPath, this.#baseUrl), {
      headers: { "Accept": "text/event-stream", "Authorization": `Bearer ${this.#token}` }, signal
    });
    if (!response.ok || !response.body) throw new Error(`Gateway stream failed (${response.status})`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    const parser = new GenerationEventParser();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      for (const event of parser.push(decoder.decode(value, { stream: true }))) onEvent(event);
    }
    for (const event of parser.push(decoder.decode())) onEvent(event);
  }
}
