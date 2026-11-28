/**
 * Client for the read-only assistant service (`/assistant/*`, same origin behind the proxy).
 * It is not part of the core OpenAPI document, so its small contract is written out here.
 */

import { ApiError, NetworkError, apiErrorFrom } from "../lib/errors";
import type { WireMessage } from "../lib/assistant";
import { SseParser } from "../lib/sse";
import type { SseEvent } from "../lib/sse";
import { api, unwrap } from "./client";

export interface AssistantStatus {
  model_configured: boolean;
  model: string | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function errorFrom(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = JSON.parse(await response.text());
  } catch {
    body = null;
  }
  const requestId = response.headers.get("X-Request-Id");
  // Accept the platform's envelope, and a bare `{detail}` in case the service answers with a framework default.
  if (isRecord(body) && typeof body.code !== "string" && typeof body.detail === "string") {
    return new ApiError(response.status, { code: `HTTP_${response.status}`, message: body.detail, request_id: requestId });
  }
  return apiErrorFrom(response.status, body, requestId);
}

export async function fetchAssistantStatus(signal?: AbortSignal): Promise<AssistantStatus> {
  let response: Response;
  try {
    response = await fetch("/assistant/status", { credentials: "same-origin", headers: { Accept: "application/json" }, signal });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") {
      throw cause;
    }
    throw new NetworkError("The assistant service could not be reached.");
  }
  if (!response.ok) {
    throw await errorFrom(response);
  }
  const body: unknown = await response.json().catch(() => null);
  if (!isRecord(body) || typeof body.model_configured !== "boolean") {
    throw new ApiError(response.status, {
      code: "ASSISTANT_STATUS_INVALID",
      message: "The assistant service answered in an unexpected format.",
      request_id: response.headers.get("X-Request-Id"),
    });
  }
  return { model_configured: body.model_configured, model: typeof body.model === "string" ? body.model : null };
}

interface ChatOptions {
  tripId: string;
  messages: WireMessage[];
  signal: AbortSignal;
  onEvent: (event: SseEvent) => void;
}

/**
 * Ask one question. A fresh short-lived, read-only token is fetched for every message; the
 * assistant uses it to read the trip through MCP as this user. The answer is a server-sent
 * event stream read with `fetch` (it is a POST, so `EventSource` cannot be used). Resolves when
 * the stream ends; aborting the signal stops reading and closes the connection.
 */
export async function streamChat({ tripId, messages, signal, onEvent }: ChatOptions): Promise<void> {
  // A 401 here is the application session ending (handled centrally by the API client). A 401
  // from the assistant service below is only about this token and does not sign the user out.
  const { token } = await unwrap(api.POST("/api/assistant-token", { signal }));

  let response: Response;
  try {
    response = await fetch("/assistant/chat", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({ trip_id: tripId, messages }),
      signal,
    });
  } catch (cause) {
    if (signal.aborted) {
      throw cause;
    }
    throw new NetworkError("The assistant service could not be reached. Nothing in your trip changed.");
  }
  if (!response.ok) {
    throw await errorFrom(response);
  }
  if (!response.body) {
    throw new NetworkError("The assistant's answer could not be read as a stream in this browser.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        return;
      }
      for (const event of parser.feed(decoder.decode(value, { stream: true }))) {
        onEvent(event);
        if (event.event === "done" || event.event === "error") {
          return; // the answer is over; do not wait for the server to close the connection
        }
      }
    }
  } catch (cause) {
    if (signal.aborted) {
      throw cause;
    }
    throw new NetworkError("The connection to the assistant was lost before the answer was complete.");
  } finally {
    void reader.cancel().catch(() => undefined);
  }
}
