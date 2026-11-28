import type { Finding, TripView } from "../api/client";
import { SEVERITY_LABEL } from "./labels";

const ORDER: Finding["severity"][] = ["problem", "warning", "info"];

/** "Things to check": missing information, expired prices and schedule conflicts found by the backend. */
export function FindingsPanel({ trip }: { trip: TripView }) {
  const titles = new Map(trip.items.map((item) => [item.id, item.title]));
  return (
    <section id="findings" tabIndex={-1} aria-labelledby="findings-title" className="panel">
      <h2 id="findings-title">Things to check</h2>
      {trip.findings.length === 0 ? (
        <p>Nothing to check right now.</p>
      ) : (
        ORDER.map((severity) => {
          const findings = trip.findings.filter((finding) => finding.severity === severity);
          if (findings.length === 0) {
            return null;
          }
          return (
            <div key={severity} className={`findings findings-${severity}`}>
              <h3>
                {SEVERITY_LABEL[severity]} ({findings.length})
              </h3>
              <ul>
                {findings.map((finding, index) => {
                  const names = finding.item_ids
                    .map((id) => titles.get(id))
                    .filter((title): title is string => Boolean(title));
                  return (
                    <li key={`${finding.code}-${index}`}>
                      {finding.message}
                      {names.length > 0 && <span className="muted"> Concerns: {names.join("; ")}.</span>}{" "}
                      <span className="code">{finding.code}</span>
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })
      )}
    </section>
  );
}
