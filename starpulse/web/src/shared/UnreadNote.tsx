/** A read that failed (the task's record unless `what` names another), with the button that reads it again. */
export function UnreadNote({
  retry,
  what = "The full record could not be read.",
}: {
  retry: () => void;
  what?: string;
}) {
  return (
    <div className="editrefusal" role="alert">
      <b>{what}</b>{" "}
      <button className="hidebtn" onClick={retry}>
        Retry
      </button>
    </div>
  );
}
