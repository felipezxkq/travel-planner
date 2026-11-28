import { describe, expect, it } from "vitest";

import { SseParser } from "./sse";

describe("SseParser", () => {
  it("parses complete events", () => {
    const parser = new SseParser();
    expect(parser.feed('event: text\ndata: {"delta":"Hi"}\n\nevent: done\ndata: {}\n\n')).toEqual([
      { event: "text", data: '{"delta":"Hi"}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("waits for the rest of an event split across chunks, at any position", () => {
    const stream = 'event: tool\ndata: {"id":"t1","name":"search_offers","status":"started"}\n\nevent: text\ndata: {"delta":"ok"}\n\n';
    for (let cut = 1; cut < stream.length; cut += 1) {
      const parser = new SseParser();
      const events = [...parser.feed(stream.slice(0, cut)), ...parser.feed(stream.slice(cut))];
      expect(events).toEqual([
        { event: "tool", data: '{"id":"t1","name":"search_offers","status":"started"}' },
        { event: "text", data: '{"delta":"ok"}' },
      ]);
    }
  });

  it("handles CRLF line endings, also when split between CR and LF", () => {
    const stream = "event: text\r\ndata: {}\r\n\r\nevent: done\r\ndata: {}\r\n\r\n";
    for (let cut = 1; cut < stream.length; cut += 1) {
      const parser = new SseParser();
      const events = [...parser.feed(stream.slice(0, cut)), ...parser.feed(stream.slice(cut))];
      expect(events).toEqual([
        { event: "text", data: "{}" },
        { event: "done", data: "{}" },
      ]);
    }
  });

  it("ignores comments and keep-alives, and joins multi-line data", () => {
    const parser = new SseParser();
    expect(parser.feed(": keep-alive\n\nevent: text\ndata: a\ndata: b\n\n")).toEqual([{ event: "text", data: "a\nb" }]);
  });

  it("defaults the event name to message and strips only one leading space", () => {
    const parser = new SseParser();
    expect(parser.feed("data:  two spaces\n\n")).toEqual([{ event: "message", data: " two spaces" }]);
  });

  it("does not emit an unterminated event", () => {
    const parser = new SseParser();
    expect(parser.feed('event: text\ndata: {"delta":"cut')).toEqual([]);
  });
});
