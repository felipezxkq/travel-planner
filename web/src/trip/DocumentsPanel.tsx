import { api, documentDownloadUrl, send, unwrap } from "../api/client";
import type { TripDocument, TripView } from "../api/client";
import { ActionStatus } from "../components/ActionStatus";
import { formatInstant } from "../lib/time";
import { DOCUMENT_STATUS_HELP, DOCUMENT_STATUS_LABEL } from "./labels";
import { useTripAction } from "./useTripAction";

function shortHash(sha256: string | null): string {
  return sha256 ? `${sha256.slice(0, 12)}…` : "none";
}

/**
 * US-09 / US-10: documents are generated in the background. Their status arrives with the trip
 * (refetched on every hint, on reconnect and on a timer), so reloading or reconnecting shows the
 * current state. A download link exists only for a document the backend reports as ready.
 */
export function DocumentsPanel({ trip, canEdit }: { trip: TripView; canEdit: boolean }) {
  const action = useTripAction(trip.id);

  function generate(): void {
    void action.run(
      "Requesting a document",
      () => send(api.POST("/api/trips/{trip_id}/documents", { params: { path: { trip_id: trip.id } } })),
      ({ data, status }) =>
        status === 200
          ? `No new document was started: an identical one already exists for trip version ${data.trip_seq} ` +
            `(${DOCUMENT_STATUS_LABEL[data.status].toLowerCase()}, snapshot ${formatInstant(data.snapshot_at)}). It is listed below.`
          : `Document requested for trip version ${data.trip_seq} (snapshot ${formatInstant(data.snapshot_at)}). ` +
            "It is waiting to be generated; you can keep working and its status updates below.",
    );
  }

  function retry(document: TripDocument): void {
    void action.run(
      document.status === "missing" ? "Requesting regeneration" : "Requesting a retry",
      () => unwrap(api.POST("/api/documents/{document_id}/retry", { params: { path: { document_id: document.id } } })),
      (result) =>
        `Queued again: the document for trip version ${result.trip_seq} will be regenerated from the same snapshot ` +
        `(${formatInstant(result.snapshot_at)}).`,
    );
  }

  return (
    <section id="documents" tabIndex={-1} aria-labelledby="documents-title" className="panel">
      <h2 id="documents-title">Documents</h2>
      <p className="muted">
        A document is a downloadable trip summary (itinerary, costs and booking statuses) of the trip as it was at one
        point in time. Later edits never change an existing document.
      </p>
      {canEdit ? (
        <button type="button" className="primary" onClick={generate} disabled={action.busy}>
          Generate document
        </button>
      ) : (
        <p className="muted">View only: an editor can generate documents. You can download the ready ones.</p>
      )}
      <ActionStatus action={action} />
      {trip.documents.length === 0 ? (
        <p>No documents yet.</p>
      ) : (
        <ul className="cards">
          {trip.documents.map((document) => (
            <li key={document.id} className={`card document document-${document.status}`}>
              <div className="row row-spread">
                <h3>{document.headline}</h3>
                <p className={`outcome doc-status doc-status-${document.status}`}>{DOCUMENT_STATUS_LABEL[document.status]}</p>
              </div>
              <p className="muted">{DOCUMENT_STATUS_HELP[document.status]}</p>
              {document.error && (
                <p>
                  <strong>Reason:</strong> {document.error}
                </p>
              )}
              <dl className="facts">
                <div>
                  <dt>Represents</dt>
                  <dd>
                    Trip version {document.trip_seq}, as of {formatInstant(document.snapshot_at)}
                  </dd>
                </div>
                <div>
                  <dt>Compared with the trip now</dt>
                  <dd>
                    {document.is_current ? (
                      "Current: the trip has not changed since this document's snapshot."
                    ) : (
                      <strong>The trip changed since this document (it is now version {trip.seq}).</strong>
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Requested</dt>
                  <dd>
                    {formatInstant(document.created_at)} by {document.requested_by.display_name}
                  </dd>
                </div>
                <div>
                  <dt>File</dt>
                  <dd>
                    {document.ready_at ? `Ready ${formatInstant(document.ready_at)}` : "Not ready"}
                    {document.size_bytes !== null ? `, ${document.size_bytes} bytes` : ""}, SHA-256{" "}
                    <span className="code" title={document.sha256 ?? undefined}>
                      {shortHash(document.sha256)}
                    </span>
                    , {document.attempts} attempt{document.attempts === 1 ? "" : "s"}
                  </dd>
                </div>
              </dl>
              <div className="row">
                {document.status === "ready" && (
                  <a href={documentDownloadUrl(document.id)} download className="button">
                    Download (trip version {document.trip_seq})
                  </a>
                )}
                {(document.status === "failed" || document.status === "missing") && canEdit && (
                  <button type="button" onClick={() => retry(document)} disabled={action.busy}>
                    {document.status === "missing" ? "Regenerate" : "Retry"}
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
