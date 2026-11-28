import { describe, expect, it } from "vitest";

import {
  MAX_WIRE_CONTENT,
  MAX_WIRE_MESSAGES,
  applyStreamEvent,
  emptyAnswer,
  failAnswer,
  finishStream,
  toWireMessages,
  toolLineText,
} from "./assistant";
import type { AssistantTurn, Turn } from "./assistant";
import type { SseEvent } from "./sse";

const ev = (event: string, data: unknown): SseEvent => ({ event, data: JSON.stringify(data) });

function play(events: SseEvent[]): AssistantTurn {
  return events.reduce(applyStreamEvent, emptyAnswer());
}

describe("applyStreamEvent", () => {
  it("appends text deltas in order", () => {
    const answer = play([ev("text", { delta: "The " }), ev("text", { delta: "museum" }), ev("done", {})]);
    expect(answer.content).toBe("The museum");
    expect(answer.state).toBe("done");
  });

  it("shows a tool call and updates the same line when it finishes", () => {
    const answer = play([
      ev("tool", { id: "t1", name: "search_offers", status: "started" }),
      ev("tool", { id: "t1", name: "search_offers", status: "ok", summary: "3 offers" }),
    ]);
    expect(answer.tools).toEqual([{ id: "t1", name: "search_offers", status: "ok", summary: "3 offers" }]);
    expect(toolLineText(answer.tools[0]!)).toBe("Used tool: search_offers: 3 offers");
  });

  it("keeps tool failures visible instead of presenting them as success", () => {
    const answer = play([
      ev("tool", { id: "t1", name: "get_trip", status: "started" }),
      ev("tool", { id: "t1", name: "get_trip", status: "error", summary: "not a participant" }),
      ev("tool", { id: "t2", name: "search_offers", status: "started" }),
    ]);
    expect(answer.tools.map((tool) => tool.status)).toEqual(["error", "started"]);
    expect(toolLineText(answer.tools[0]!)).toBe("Tool failed: get_trip: not a participant");
    expect(toolLineText(answer.tools[1]!)).toBe("Using tool: search_offers…");
  });

  it("records an error event and keeps the text written so far", () => {
    const answer = play([ev("text", { delta: "Partial" }), ev("error", { code: "MODEL_ERROR", message: "The model failed." })]);
    expect(answer.state).toBe("error");
    expect(answer.error).toEqual({ code: "MODEL_ERROR", message: "The model failed." });
    expect(answer.content).toBe("Partial");
  });

  it("ignores events after the answer ended, unknown events and malformed data", () => {
    const done = play([ev("text", { delta: "A" }), ev("done", {})]);
    expect(applyStreamEvent(done, ev("text", { delta: "B" }))).toBe(done);
    const open = emptyAnswer();
    expect(applyStreamEvent(open, ev("ping", {}))).toBe(open);
    expect(applyStreamEvent(open, { event: "text", data: "not json" })).toBe(open);
  });
});

describe("finishStream / failAnswer", () => {
  it("marks a stream that ended without `done` as interrupted, not as complete", () => {
    const answer = finishStream(play([ev("text", { delta: "Half an ans" })]), "ended");
    expect(answer.state).toBe("interrupted");
  });

  it("marks a stopped answer as stopped", () => {
    expect(finishStream(emptyAnswer(), "stopped").state).toBe("stopped");
  });

  it("does not change an answer that already finished", () => {
    const done = play([ev("done", {})]);
    expect(finishStream(done, "ended")).toBe(done);
    expect(failAnswer(done, "X", "y")).toBe(done);
  });
});

describe("toWireMessages", () => {
  it("sends user and assistant text only, in order", () => {
    const turns: Turn[] = [
      { role: "user", content: "Find a hotel" },
      { ...emptyAnswer(), content: "Here are two.", state: "done", tools: [{ id: "t", name: "search_offers", status: "ok", summary: null }] },
      { role: "user", content: "Cheaper?" },
    ];
    expect(toWireMessages(turns)).toEqual([
      { role: "user", content: "Find a hotel" },
      { role: "assistant", content: "Here are two." },
      { role: "user", content: "Cheaper?" },
    ]);
  });

  it("drops an exchange whose answer failed before writing anything, keeping roles alternating", () => {
    const turns: Turn[] = [
      { role: "user", content: "First" },
      { ...emptyAnswer(), state: "error", error: { code: "X", message: "failed" } },
      { role: "user", content: "Second" },
    ];
    expect(toWireMessages(turns)).toEqual([{ role: "user", content: "Second" }]);
  });

  it("respects the service limits: recent messages only, starting with the user, bounded length", () => {
    const turns: Turn[] = [];
    for (let i = 0; i < 30; i += 1) {
      turns.push({ role: "user", content: `question ${i}` });
      turns.push({ ...emptyAnswer(), content: "a".repeat(MAX_WIRE_CONTENT + 50), state: "done" });
    }
    turns.push({ role: "user", content: "latest" });
    const wire = toWireMessages(turns);
    expect(wire.length).toBeLessThanOrEqual(MAX_WIRE_MESSAGES);
    expect(wire[0]?.role).toBe("user");
    expect(wire[wire.length - 1]).toEqual({ role: "user", content: "latest" });
    expect(Math.max(...wire.map((message) => message.content.length))).toBe(MAX_WIRE_CONTENT);
  });
});
