import type { ChargeStatus } from "../api";
import { STATUS_LABEL } from "../format";

export function StatusBadge({ status, label }: { status: ChargeStatus; label?: string }) {
  return (
    <span className={`badge badge-${status}`}>
      {status === "processing" ? <span className="spinner" aria-hidden /> : <span className="badge-dot" aria-hidden />}
      {label ?? STATUS_LABEL[status]}
    </span>
  );
}
