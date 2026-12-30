import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, type ChargeDetail } from "../api";
import { Brand } from "../components/Brand";
import { Chevron } from "../components/Chevron";
import { CheckIcon, WhatsAppIcon } from "../components/icons";
import { StatusBadge } from "../components/StatusBadge";
import { toast, toastError } from "../components/toast";
import { ZoomImage } from "../components/ZoomImage";
import { formatMoney, formatPhone, formatShortDateTime, monthLabel, whatsappNumber } from "../format";
import { localPhone, refreshWhatsApp, useWhatsApp } from "../whatsapp";

function shareMessage(row: ChargeDetail): string {
  const hello = row.client.contact_name ? `שלום ${row.client.contact_name},` : "שלום,";
  return `${hello} מצורפת החשבונית של פפריקה לחודש ${monthLabel(row.month)}. תודה!`;
}

export function Send() {
  const chargeId = Number(useParams().id);
  const navigate = useNavigate();
  const [row, setRow] = useState<ChargeDetail | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const wa = useWhatsApp();

  useEffect(() => {
    setRow(null);
    setFile(null);
    api
      .charge(chargeId)
      .then((r) => {
        setRow(r);
        if (!r.has_invoice) return;
        // Load the image up front: share() must run straight from the tap, with no await before it.
        return fetch(api.invoiceUrl(chargeId), { credentials: "same-origin" })
          .then((res) => (res.ok ? res.blob() : Promise.reject(new Error("לא הצלחנו לטעון את החשבונית"))))
          .then((blob) => setFile(new File([blob], `invoice-${r.month}-${r.id}.png`, { type: "image/png" })));
      })
      .catch(toastError);
  }, [chargeId]);

  // Follow a direct WhatsApp send until it is done.
  const waBusy = row?.wa_state === "queued" || row?.wa_state === "sending";
  useEffect(() => {
    if (!waBusy) return;
    const t = setTimeout(() => api.charge(chargeId).then(setRow, () => undefined), 2000);
    return () => clearTimeout(t);
  }, [row, waBusy, chargeId]);
  // A failed send may mean WhatsApp was unlinked: re-read its status.
  const waFailed = row?.wa_state === "failed";
  useEffect(() => {
    if (waFailed) refreshWhatsApp().catch(() => undefined);
  }, [waFailed]);

  if (!row) {
    return (
      <div className="send">
        <div className="send-bar" />
        <div className="send-body" aria-busy="true" aria-label="טוען">
          <div className="sk sk-title" />
          <div className="sk sk-invoice" />
        </div>
      </div>
    );
  }

  const sent = row.status === "sent";
  const canShareFile = !!file && typeof navigator.canShare === "function" && navigator.canShare({ files: [file] });
  const chatUrl = `https://wa.me/${whatsappNumber(row.client.phone)}?text=${encodeURIComponent(shareMessage(row))}`;
  const backTo = `/billing?m=${row.month}`;

  const markSent = async () => {
    try {
      const updated = await api.markSent(row.id, true);
      setRow({ ...row, ...updated });
      toast("סומן כנשלח");
    } catch (err) {
      toastError(err);
    }
  };

  const confirmMarkSent = () => {
    if (window.confirm("לסמן שהחשבונית נשלחה? אחרי הסימון לא יהיה אפשר לשלוח אותה שוב.")) markSent();
  };

  const sendDirect = async () => {
    try {
      const updated = await api.sendWhatsApp(row.id);
      setRow({ ...row, ...updated });
    } catch (err) {
      toastError(err);
    }
  };

  const share = async () => {
    if (!file) return;
    try {
      await navigator.share({ files: [file], text: shareMessage(row) });
      await markSent();
    } catch (err) {
      if ((err as DOMException).name !== "AbortError") toastError(err);
    }
  };

  return (
    <div className="send">
      <header className="send-bar">
        <div className="send-bar-inner">
          <Link to={backTo} className="back-link">
            <Chevron direction="right" />
            חזרה לחיובים
          </Link>
          <Brand tone="reversed" size="sm" />
        </div>
      </header>

      <div className="send-body">
      <div className="send-head">
        <h1>{row.client.name}</h1>
        <p className="send-meta">
          <span>{monthLabel(row.month)}</span>
          {row.client.contact_name && <span>{row.client.contact_name}</span>}
          <span className="mono">{formatPhone(row.client.phone)}</span>
          {row.amount != null && <span className="strong">{formatMoney(row.amount)}</span>}
          <StatusBadge status={row.status} />
        </p>
      </div>

      {row.has_invoice ? (
        <a className="invoice-frame" href={api.invoiceUrl(row.id)} target="_blank" rel="noreferrer">
          <ZoomImage src={api.invoiceUrl(row.id)} alt={`חשבונית ${row.client.name}`} />
        </a>
      ) : (
        <p className="empty panel">{row.invoice_error ?? "אין עדיין תמונת חשבונית"}</p>
      )}

      {row.has_invoice && (
        <div className="send-actions">
          {!sent && row.wa_state === "failed" && row.wa_error && <p className="note note-bad block">{row.wa_error}</p>}
          {sent ? (
            <div className="sent-banner">
              <CheckIcon size={20} />
              <div>
                <strong>תמונת החשבונית נשלחה</strong>
                {row.sent_at && <span className="sub mono">{formatShortDateTime(row.sent_at)}</span>}
              </div>
            </div>
          ) : wa?.linked ? (
            <>
              <button className="btn btn-whatsapp btn-block btn-lg" onClick={sendDirect} disabled={waBusy}>
                {waBusy ? (
                  <>
                    <span className="spinner" aria-hidden /> שולח…
                  </>
                ) : (
                  <>
                    <WhatsAppIcon size={22} /> {row.wa_state === "failed" ? "שליחה חוזרת" : "שליחה בוואטסאפ"}
                  </>
                )}
              </button>
              <p className="hint">
                נשלח מהמספר <bdi className="mono">{localPhone(wa.phone)}</bdi> ישר ל{row.client.contact_name ?? row.client.name},
                לטלפון <bdi className="mono">{formatPhone(row.client.phone)}</bdi>.
              </p>
            </>
          ) : canShareFile ? (
            <>
              <button className="btn btn-whatsapp btn-block btn-lg" onClick={share}>
                <WhatsAppIcon size={22} /> שליחה בוואטסאפ
              </button>
              <p className="hint">
                בחלון שנפתח בוחרים וואטסאפ ואז את {row.client.contact_name ?? row.client.name}.
              </p>
            </>
          ) : (
            <>
              <div className="split">
                <a className="btn btn-block" href={api.invoiceUrl(row.id)} download={`invoice-${row.month}-${row.id}.png`}>
                  הורדת התמונה
                </a>
                <a className="btn btn-whatsapp btn-block" href={chatUrl} target="_blank" rel="noreferrer">
                  <WhatsAppIcon /> פתיחת הצ׳אט
                </a>
              </div>
              <p className="hint">מורידים את התמונה, פותחים את הצ׳אט עם הגננת ומצרפים אותה.</p>
            </>
          )}

          <div className="send-foot">
            {!sent ? (
              <button className="link-btn" onClick={confirmMarkSent}>
                כבר שלחתי · סימון כנשלח
              </button>
            ) : (
              <span />
            )}
            {row.next_unsent_id && (
              <button className="btn" onClick={() => navigate(`/send/${row.next_unsent_id}`)}>
                לגן הבא
                <Chevron direction="left" />
              </button>
            )}
          </div>
                </div>
      )}
      </div>
    </div>
  );
}
