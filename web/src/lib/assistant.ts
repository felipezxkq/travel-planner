/**
 * Pure logic of the assistant conversation: how stream events change the answer being written,
 * and which turns are sent back as history. The conversation lives in component state only.
 */

import type { SseEvent } from "./sse";

export interface ToolLine {
  id: string;
  name: string;
  status: "started" | "ok" | "error";
  summary: string | null;
}

export type AnswerState = "streaming" | "done" | "error" | "stopped" | "interrupted";

export interface UserTurn {
  role: "user";
  content: string;
}

export interface AssistantTurn {
  role: "assistant";
  content: string;
  tools: ToolLine[];
  state: AnswerState;
  error: { code: string; message: string } | null;
}

export type Turn = UserTurn | AssistantTurn;

export function emptyAnswer(): AssistantTurn {
  return { role: "assistant", content: "", tools: [], state: "streaming", error: null };
}

function parseData(data: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(data);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

function toolStatus(value: unknown): ToolLine["status"] {
  return value === "ok" || value === "error" ? value : "started";
}

/** Apply one event of the `/assistant/chat` stream to the answer in progress. */
export function applyStreamEvent(answer: AssistantTurn, event: SseEvent): AssistantTurn {
  if (answer.state !== "streaming") {
    return answer; // nothing changes an answer after done, error or stop
  }
  const data = parseData(event.data);
  switch (event.event) {
    case "text": {
      const delta = typeof data.delta === "string" ? data.delta : "";
      return delta ? { ...answer, content: answer.content + delta } : answer;
    }
    case "tool": {
      const id = typeof data.id === "string" ? data.id : `tool-${answer.tools.length}`;
      const line: ToolLine = {
        id,
        name: typeof data.name === "string" ? data.name : "unknown tool",
        status: toolStatus(data.status),
        summary: typeof data.summary === "string" && data.summary ? data.summary : null,
      };
      const index = answer.tools.findIndex((tool) => tool.id === id);
      if (index === -1) {
        return { ...answer, tools: [...answer.tools, line] };
      }
      const tools = answer.tools.slice();
      // A later event for the same call (started -> ok/error) replaces the line; keep an earlier summary.
      tools[index] = { ...line, summary: line.summary ?? tools[index]?.summary ?? null };
      return { ...answer, tools };
    }
    case "done":
      return { ...answer, state: "done" };
    case "error":
      return {
        ...answer,
        state: "error",
        error: {
          code: typeof data.code === "string" ? data.code : "ASSISTANT_ERROR",
          message: typeof data.message === "string" && data.message ? data.message : "The assistant could not answer.",
        },
      };
    default:
      return answer;
  }
}

/** The stream ended. Without a `done` or `error` event the answer is incomplete, and is marked so. */
export function finishStream(answer: AssistantTurn, reason: "ended" | "stopped"): AssistantTurn {
  if (answer.state !== "streaming") {
    return answer;
  }
  return { ...answer, state: reason === "stopped" ? "stopped" : "interrupted" };
}

export function failAnswer(answer: AssistantTurn, code: string, message: string): AssistantTurn {
  if (answer.state !== "streaming") {
    return answer;
  }
  return { ...answer, state: "error", error: { code, message } };
}

export interface WireMessage {
  role: "user" | "assistant";
  content: string;
}

/** Limits of `POST /assistant/chat`: at most 40 messages of at most 8000 characters each. */
export const MAX_WIRE_MESSAGES = 40;
export const MAX_WIRE_CONTENT = 8000;

/**
 * History sent with the next question. An exchange whose answer has no text (it failed before
 * writing anything) is left out entirely, so the history keeps alternating user/assistant.
 * Long conversations keep their most recent messages, starting from a user message.
 */
export function toWireMessages(turns: Turn[]): WireMessage[] {
  const all = allWireMessages(turns);
  let recent = all.slice(-MAX_WIRE_MESSAGES);
  while (recent.length > 0 && recent[0]?.role !== "user") {
    recent = recent.slice(1);
  }
  return recent.map((message) => ({ ...message, content: message.content.slice(0, MAX_WIRE_CONTENT) }));
}

function allWireMessages(turns: Turn[]): WireMessage[] {
  const messages: WireMessage[] = [];
  for (let i = 0; i < turns.length; i += 1) {
    const turn = turns[i];
    if (!turn) {
      continue;
    }
    if (turn.role === "user") {
      const next = turns[i + 1];
      if (next && next.role === "assistant" && next.content.trim() === "") {
        i += 1;
        continue;
      }
      messages.push({ role: "user", content: turn.content });
    } else if (turn.content.trim() !== "") {
      messages.push({ role: "assistant", content: turn.content });
    }
  }
  return messages;
}

export function toolLineText(tool: ToolLine): string {
  const summary = tool.summary ? `: ${tool.summary}` : "";
  switch (tool.status) {
    case "started":
      return `Using tool: ${tool.name}…`;
    case "ok":
      return `Used tool: ${tool.name}${summary}`;
    case "error":
      return `Tool failed: ${tool.name}${summary}`;
  }
}
