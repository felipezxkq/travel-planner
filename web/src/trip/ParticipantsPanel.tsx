import { useState } from "react";
import type { FormEvent } from "react";

import { api, unwrap } from "../api/client";
import type { Member, Role, TripView, User } from "../api/client";
import { useUsers } from "../api/queries";
import { ActionStatus } from "../components/ActionStatus";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorNotice } from "../components/ErrorNotice";
import { ROLE_LABEL } from "../screens/TripsScreen";
import { savedMessage, useTripAction } from "./useTripAction";

const ROLES: Role[] = ["viewer", "editor", "organizer"];

interface Props {
  trip: TripView;
  canManage: boolean;
  currentUser: User;
}

export function ParticipantsPanel({ trip, canManage, currentUser }: Props) {
  const action = useTripAction(trip.id);
  const users = useUsers(canManage);
  const [newUserId, setNewUserId] = useState("");
  const [newRole, setNewRole] = useState<Role>("viewer");
  const [removingId, setRemovingId] = useState<string | null>(null);

  const memberIds = new Set(trip.members.map((member) => member.user.id));
  const candidates = (users.data ?? []).filter((user) => !memberIds.has(user.id));

  function setRole(user: User, role: Role, verb: string): Promise<unknown> {
    return action.run(
      `${verb} ${user.display_name}`,
      () =>
        unwrap(
          api.PUT("/api/trips/{trip_id}/members/{member_id}", {
            params: { path: { trip_id: trip.id, member_id: user.id } },
            body: { role, base_seq: trip.seq },
          }),
        ),
      (result) => savedMessage(`${user.display_name} is now ${ROLE_LABEL[role].toLowerCase()}`, result.seq),
    );
  }

  const removing = trip.members.find((member) => member.user.id === removingId) ?? null;

  function remove(member: Member): void {
    setRemovingId(null);
    void action.run(
      `Removing ${member.user.display_name}`,
      () =>
        unwrap(
          api.DELETE("/api/trips/{trip_id}/members/{member_id}", {
            params: { path: { trip_id: trip.id, member_id: member.user.id }, query: { base_seq: trip.seq } },
          }),
        ),
      (result) => savedMessage(`${member.user.display_name} was removed`, result.seq),
    );
  }

  async function onAdd(event: FormEvent): Promise<void> {
    event.preventDefault();
    const user = candidates.find((candidate) => candidate.id === newUserId);
    if (!user) {
      return;
    }
    const saved = await setRole(user, newRole, "Adding");
    if (saved) {
      setNewUserId("");
    }
  }

  return (
    <section id="participants" tabIndex={-1} aria-labelledby="participants-title" className="panel">
      <h2 id="participants-title">Participants</h2>
      <p className="muted">
        Viewers can see the trip and download documents. Editors can also change the plan, request bookings and generate
        documents. Organizers can also manage participants.
      </p>
      <ActionStatus action={action} />
      <div className="table-scroll">
        <table>
          <caption className="visually-hidden">Participants and their roles</caption>
          <thead>
            <tr>
              <th scope="col">Person</th>
              <th scope="col">Role</th>
              {canManage && <th scope="col">Manage</th>}
            </tr>
          </thead>
          <tbody>
            {trip.members.map((member) => (
              <tr key={member.user.id}>
                <th scope="row">
                  {member.user.display_name} <span className="muted">({member.user.handle})</span>
                  {member.user.id === currentUser.id ? " (you)" : ""}
                </th>
                <td>
                  {canManage ? (
                    <select
                      aria-label={`Role of ${member.user.display_name}`}
                      value={member.role}
                      disabled={action.busy}
                      onChange={(event) =>
                        void setRole(member.user, event.target.value as Role, "Changing the role of")
                      }
                    >
                      {ROLES.map((role) => (
                        <option key={role} value={role}>
                          {ROLE_LABEL[role]}
                        </option>
                      ))}
                    </select>
                  ) : (
                    ROLE_LABEL[member.role]
                  )}
                </td>
                {canManage && (
                  <td>
                    <button
                      type="button"
                      className="danger"
                      onClick={() => setRemovingId(member.user.id)}
                      disabled={action.busy}
                      aria-label={`Remove ${member.user.display_name}`}
                    >
                      Remove
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {canManage && (
        <form onSubmit={(event) => void onAdd(event)} className="row row-end">
          <div className="field">
            <label htmlFor="add-member-user">Add a person</label>
            <select
              id="add-member-user"
              value={newUserId}
              onChange={(event) => setNewUserId(event.target.value)}
              disabled={action.busy || users.isPending}
              required
            >
              <option value="">{users.isPending ? "Loading people…" : "Choose a person"}</option>
              {candidates.map((user) => (
                <option key={user.id} value={user.id}>
                  {user.display_name} ({user.handle})
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="add-member-role">Role</label>
            <select
              id="add-member-role"
              value={newRole}
              onChange={(event) => setNewRole(event.target.value as Role)}
              disabled={action.busy}
            >
              {ROLES.map((role) => (
                <option key={role} value={role}>
                  {ROLE_LABEL[role]}
                </option>
              ))}
            </select>
          </div>
          <button type="submit" disabled={action.busy || newUserId === ""}>
            Add participant
          </button>
        </form>
      )}
      {canManage && users.isError && <ErrorNotice error={users.error} context="Loading the list of people" />}
      {canManage && users.data && candidates.length === 0 && (
        <p className="muted">Every test identity is already a participant.</p>
      )}
      {removing && canManage && (
        <ConfirmDialog
          title={
            removing.user.id === currentUser.id
              ? "Remove yourself from this trip?"
              : `Remove ${removing.user.display_name}?`
          }
          confirmLabel={removing.user.id === currentUser.id ? "Leave the trip" : "Remove from the trip"}
          onConfirm={() => remove(removing)}
          onCancel={() => setRemovingId(null)}
        >
          <p>
            {removing.user.id === currentUser.id
              ? "You will lose access to it and its documents."
              : "They will lose access to the trip and its documents at once. You can add them again later."}
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}
