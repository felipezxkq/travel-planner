import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { fetchAssistantStatus, streamChat } from "../api/assistant";
import type { TripView } from "../api/client";
import { keys } from "../api/queries";
import { ErrorNotice } from "../components/ErrorNotice";
import {
  applyStreamEvent,
  emptyAnswer,
  failAnswer,
  finishStream,
  toWireMessages,
  toolLineText,
} from "../lib/assistant";
import type { AssistantTurn, Turn } from "../lib/assistant";
import { describeError } from "../lib/errors";
import { richTokens } from "../lib/richText";

const ANSWER_NOTE: Record<AssistantTurn["state"], string | null> = {
  streaming: "Writing…",
  done: null,
  error: null,
  stopped: "You stopped this answer. It is incomplete.",
  interrupted: "The connection ended before the answer was complete. It may be cut short.",
};

/** US-11: a read-only chat. The conversation exists only in this component's state. */
export function AssistantPanel({ trip }: { trip: TripView }) {
  const status = useQuery({
    queryKey: keys.assistantStatus,
    queryFn: ({ signal }) => fetchAssistantStatus(signal),
    staleTime: 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);

  const log = useRef<HTMLDivElement | null>(null);

  // Leaving the trip (or the page) aborts an answer in progress.
  useEffect(() => () => controller.current?.abort(), []);

  // Keep the newest text in view while an answer is being written.
  useEffect(() => {
    const element = log.current;
    if (element) {
      element.scrollTop = element.scrollHeight;
    }
  }, [turns]);

  const ready = status.data?.model_configured === true;

  function updateAnswer(change: (answer: AssistantTurn) => AssistantTurn): void {
    setTurns((current) => {
      const last = current[current.length - 1];
      if (!last || last.role !== "assistant") {
        return current;
      }
      return [...current.slice(0, -1), change(last)];
    });
  }

  async function ask(question: string): Promise<void> {
    const history: Turn[] = [...turns, { role: "user", content: question }];
    setTurns([...history, emptyAnswer()]);
    setBusy(true);
    const current = new AbortController();
    controller.current = current;
    try {
      await streamChat({
        tripId: trip.id,
        messages: toWireMessages(history),
        signal: current.signal,
        onEvent: (event) => updateAnswer((answer) => applyStreamEvent(answer, event)),
      });
      // No `done` event by the end of the stream means the answer is incomplete.
      updateAnswer((answer) => finishStream(answer, "ended"));
    } catch (error) {
      if (current.signal.aborted) {
        updateAnswer((answer) => finishStream(answer, "stopped"));
      } else {
        const info = describeError(error);
        const suffix = info.requestId ? ` (request id ${info.requestId})` : "";
        updateAnswer((answer) => failAnswer(answer, info.code ?? "NO_RESPONSE", `${info.message}${suffix}`));
      }
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(event: FormEvent): void {
    event.preventDefault();
    const question = draft.trim();
    if (question === "" || busy || !ready) {
      return;
    }
    setDraft("");
    void ask(question);
  }

  return (
    <section id="assistant" tabIndex={-1} aria-labelledby="assistant-title" className="panel">
      <h2 id="assistant-title">Assistant</h2>
      <p className="notice notice-info">
        The assistant can only <strong>read</strong> this trip, search options and <strong>recommend</strong>. It cannot
        change the itinerary or book anything, for any role. To act on its advice, use the sections above yourself. Its
        figures come from the same data you see here; check them before booking.
      </p>

      {status.isPending && <p role="status">Checking whether the assistant is available…</p>}
      {status.isError && (
        <>
          <ErrorNotice error={status.error} context="Checking the assistant" />
          <button type="button" onClick={() => void status.refetch()}>
            Check again
          </button>
        </>
      )}
      {status.data && !status.data.model_configured && (
        <p className="notice notice-warning" role="status">
          The assistant needs a model API key; see README. Until one is configured, questions cannot be sent. The rest
          of the application works without it.
        </p>
      )}
      {status.data?.model_configured && status.data.model && <p className="muted">Model: {status.data.model}</p>}

      <div ref={log} className="chat" role="log" aria-live="polite" aria-label="Conversation with the assistant">
        {turns.length === 0 && (
          <p className="muted">
            No conversation yet. Example: “Find an activity in {trip.destinations[0] ?? "the destination"} that fits the
            remaining budget and does not overlap the plan.”
          </p>
        )}
        {turns.map((turn, index) =>
          turn.role === "user" ? (
            <div key={index} className="chat-turn chat-user">
              <p className="chat-who">You</p>
              <p className="pre-wrap">{turn.content}</p>
            </div>
          ) : (
            <div key={index} className="chat-turn chat-assistant">
              <p className="chat-who">Assistant</p>
              {turn.tools.length > 0 && (
                <ul className="tool-lines">
                  {turn.tools.map((tool) => (
                    <li key={tool.id} className={`tool-line tool-${tool.status}`}>
                      {toolLineText(tool)}
                    </li>
                  ))}
                </ul>
              )}
              {turn.content !== "" && (
                <p className="pre-wrap">
                  {richTokens(turn.content).map((token, position) =>
                    token.kind === "strong" ? (
                      <strong key={position}>{token.text}</strong>
                    ) : token.kind === "code" ? (
                      <span key={position} className="code">
                        {token.text}
                      </span>
                    ) : (
                      token.text
                    ),
                  )}
                </p>
              )}
              {ANSWER_NOTE[turn.state] && <p className="muted">{ANSWER_NOTE[turn.state]}</p>}
              {turn.state === "error" && turn.error && (
                <p className="notice notice-error" role="alert">
                  The assistant could not {turn.content === "" ? "answer" : "finish this answer"}: {turn.error.message}{" "}
                  <span className="request-id">Error code {turn.error.code}</span>
                </p>
              )}
            </div>
          ),
        )}
      </div>

      <form onSubmit={onSubmit} className="chat-form">
        <label htmlFor="assistant-question">Your question</label>
        <textarea
          id="assistant-question"
          rows={3}
          value={draft}
          disabled={!ready}
          maxLength={4000}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
              event.currentTarget.form?.requestSubmit();
            }
          }}
        />
        <div className="row">
          <button type="submit" className="primary" disabled={!ready || busy || draft.trim() === ""}>
            {busy ? "Answering…" : "Ask"}
          </button>
          {busy && (
            <button type="button" onClick={() => controller.current?.abort()}>
              Stop
            </button>
          )}
          {!busy && turns.length > 0 && (
            <button type="button" className="quiet" onClick={() => setTurns([])}>
              Clear conversation
            </button>
          )}
          <small className="muted">Ctrl+Enter sends. The conversation is not saved.</small>
        </div>
      </form>
    </section>
  );
}
