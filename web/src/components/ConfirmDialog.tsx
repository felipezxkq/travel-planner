import { useEffect, useRef } from "react";
import type { ReactNode } from "react";

interface Props {
  title: string;
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
  children: ReactNode;
}

/**
 * An in-page confirmation for actions that remove something. Unlike `window.confirm` it does not
 * freeze the tab while it is open, and it looks and reads like the rest of the application.
 * Escape and the backdrop's close event cancel; focus starts on Cancel, the safe choice.
 */
export function ConfirmDialog({ title, confirmLabel, onConfirm, onCancel, children }: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) {
      dialog.showModal();
      // showModal focuses the first control, which is the destructive one; move to the safe one.
      cancelRef.current?.focus();
    }
  }, []);

  return (
    <dialog ref={dialogRef} className="dialog" aria-labelledby="confirm-dialog-title" onClose={onCancel}>
      <h2 id="confirm-dialog-title">{title}</h2>
      {children}
      <div className="row">
        <button type="button" className="danger" onClick={onConfirm}>
          {confirmLabel}
        </button>
        <button ref={cancelRef} type="button" className="quiet" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </dialog>
  );
}
