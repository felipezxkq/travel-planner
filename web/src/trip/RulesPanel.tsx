import type { TripView } from "../api/client";

/** The backend's simplified travel and calculation rules, shown word for word. */
export function RulesPanel({ trip }: { trip: TripView }) {
  return (
    <section id="rules" tabIndex={-1} className="panel">
      <details>
        <summary>
          <h2 className="inline">How this is calculated</h2>
        </summary>
        <p className="muted">These are the simplified rules the application applies to schedules, prices and totals.</p>
        {trip.rules.length === 0 ? (
          <p>No rules were provided.</p>
        ) : (
          <ul>
            {trip.rules.map((rule, index) => (
              <li key={index}>{rule}</li>
            ))}
          </ul>
        )}
      </details>
    </section>
  );
}
