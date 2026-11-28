import { formatClock } from "../lib/time";
import type { TripAction } from "../trip/useTripAction";
import { ErrorNotice } from "./ErrorNotice";

interface Props {
  action: TripAction;
  shownFields?: string[];
}

/** Says, in words, whether the last action in this section is in progress, was saved, or failed. */
export function ActionStatus({ action, shownFields }: Props) {
  const { feedback } = action;
  switch (feedback.state) {
    case "idle":
      return null;
    case "working":
      return (
        <p className="status status-working" role="status">
          {feedback.label}… not saved yet.
        </p>
      );
    case "done":
      return (
        <p className="status status-saved" role="status">
          <span aria-hidden="true">✓ </span>
          {feedback.message} <span className="muted">({formatClock(new Date(feedback.at).toISOString())})</span>{" "}
          <button type="button" className="link" onClick={action.clear}>
            Dismiss
          </button>
        </p>
      );
    case "error":
      return (
        <ErrorNotice
          error={feedback.error}
          context={feedback.label}
          onReload={action.reload}
          onDismiss={action.clear}
          shownFields={shownFields}
        />
      );
  }
}
