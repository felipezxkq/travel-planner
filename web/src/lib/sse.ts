/**
 * Incremental parser for a `text/event-stream` body read through `fetch` (the assistant chat is
 * a POST, so `EventSource` cannot be used). Network chunks can split an event anywhere, even
 * inside a multi-byte character or between "\r" and "\n", so the parser keeps the unfinished
 * tail and only emits complete events.
 */

export interface SseEvent {
  event: string;
  data: string;
}

export class SseParser {
  private buffer = "";

  /** Feed decoded text; returns the events completed by this chunk. */
  feed(chunk: string): SseEvent[] {
    this.buffer += chunk;
    const events: SseEvent[] = [];
    for (;;) {
      const boundary = /\r\n\r\n|\n\n|\r\r/.exec(this.buffer);
      if (!boundary) {
        break;
      }
      // "\r\n\r" followed later by "\n" must not be cut in the middle of a line ending.
      if (boundary[0] === "\r\r" && boundary.index + 2 === this.buffer.length) {
        break;
      }
      const block = this.buffer.slice(0, boundary.index);
      this.buffer = this.buffer.slice(boundary.index + boundary[0].length);
      const parsed = parseBlock(block);
      if (parsed) {
        events.push(parsed);
      }
    }
    return events;
  }
}

function parseBlock(block: string): SseEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split(/\r\n|\n|\r/)) {
    if (line === "" || line.startsWith(":")) {
      continue; // comment or keep-alive
    }
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }
    if (field === "event") {
      event = value;
    } else if (field === "data") {
      data.push(value);
    }
  }
  if (data.length === 0) {
    return null;
  }
  return { event, data: data.join("\n") };
}
