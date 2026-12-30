import { useState } from "react";
import { api, type Charge, type ChargePart } from "../api";
import { formatMoney } from "../format";
import { ZoomImage } from "./ZoomImage";

/** The bill's parts whose invoice has arrived. */
export const readyParts = (row: Charge): ChargePart[] => row.parts.filter((p) => p.has_invoice);

export const invoiceFileName = (row: Charge, part: ChargePart) => `invoice-${row.month}-${part.id}.png`;

/** Which invoice of a bill is showing. `tabs` is null for a bill with a single charge. */
export function useInvoiceTabs(row: Charge | null) {
  const [chosen, setChosen] = useState<number | null>(null);
  const ready = row ? readyParts(row) : [];
  const part = ready.find((p) => p.id === chosen) ?? ready[0];
  const tabs = row && part && row.parts.length > 1 && (
    <div className="seg invoice-tabs" role="group" aria-label="חשבוניות">
      {row.parts.map((p, i) => (
        <button
          key={p.id}
          type="button"
          className={p.id === part.id ? "seg-on" : undefined}
          aria-pressed={p.id === part.id}
          disabled={!p.has_invoice}
          onClick={() => setChosen(p.id)}
        >
          <span className="invoice-tab-no">חשבונית {i + 1}</span>
          <strong>{p.amount != null && formatMoney(p.amount)}</strong>
        </button>
      ))}
    </div>
  );
  return { ready, part, tabs };
}

/** The invoice image, zoomable; switching to another part starts it unzoomed. */
export function InvoiceImage({ row, part }: { row: Charge; part: ChargePart }) {
  const which = row.parts.length > 1 ? `חשבונית ${row.parts.indexOf(part) + 1} מתוך ${row.parts.length}` : "חשבונית";
  return <ZoomImage key={part.id} src={api.invoiceUrl(part.id, part.invoice_key)} alt={`${which} ${row.client.name}`} />;
}
