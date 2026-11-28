import { describeError, unmatchedProblems } from "../lib/errors";
import { formatInstant } from "../lib/time";

interface Props {
  error: unknown;
  /** What the user was doing, for example "Removing the option". */
  context?: string;
  /** Offered for edit conflicts: load the latest version so the change can be applied again. */
  onReload?: () => void;
  onDismiss?: () => void;
  /** Form fields whose problems are already shown next to their inputs. */
  shownFields?: string[];
}

/**
 * The one place errors are rendered. It always shows the server's message and the request id.
 * An edit conflict gets a panel that says the change was not saved, who changed what, and a
 * button to load the latest version. Nothing is ever retried from here without a click.
 */
export function ErrorNotice({ error, context, onReload, onDismiss, shownFields = [] }: Props) {
  const info = describeError(error);
  const conflict = info.kind === "conflict";
  const fields = unmatchedProblems(info.fields, shownFields);
  return (
    <div className={conflict ? "notice notice-conflict" : "notice notice-error"} role="alert">
      <p className="notice-title">{conflict ? "Your change was not saved" : info.title}</p>
      {context && <p className="muted">While: {context}</p>}
      <p>{info.message}</p>
      {conflict && info.changes.length > 0 && (
        <>
          <p>Changes made since the version you were looking at:</p>
          <ul>
            {info.changes.map((change, index) => (
              <li key={`${change.seq ?? "x"}-${index}`}>
                <strong>{change.by}</strong>: {change.summary || change.kind}{" "}
                <span className="muted">
                  ({change.kind}
                  {change.seq !== null ? `, version ${change.seq}` : ""}
                  {change.at ? `, ${formatInstant(change.at)}` : ""})
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
      {conflict && (
        <p>
          Nothing was overwritten and nothing was retried. Load the latest version, check it, and apply your change
          again if it is still needed.
        </p>
      )}
      {fields.length > 0 && (
        <ul>
          {fields.map((field, index) => (
            <li key={`${field.field}-${index}`}>
              <strong>{field.field}</strong>: {field.problem}
            </li>
          ))}
        </ul>
      )}
      {(onReload || onDismiss) && (
        <div className="row">
          {onReload && (conflict || info.kind === "network") && (
            <button type="button" onClick={onReload}>
              Load the latest version
            </button>
          )}
          {onDismiss && (
            <button type="button" className="quiet" onClick={onDismiss}>
              Dismiss
            </button>
          )}
        </div>
      )}
      <p className="request-id">
        {info.code ? `Error code ${info.code}` : "No response from the server"}
        {info.status ? ` · HTTP ${info.status}` : ""}
        {info.requestId ? ` · request id ${info.requestId}` : ""}
      </p>
    </div>
  );
}
