import { useEffect, useState } from "react";
import { Brand } from "../components/Brand";
import { CheckIcon, CloseIcon } from "../components/icons";
import { forgetCardFill, peekCardFill } from "../cardFill";

const APP_URL = "/clients";

/** Closes the tab the app opened for Grow; inside the installed app on a phone (one window,
 *  nothing to close) it navigates back to the kindergartens page instead. */
function returnToApp() {
  window.close();
  setTimeout(() => window.location.replace(APP_URL), 300);
}

/** Public page (no login): Grow sends the browser here after the card-save page.
 *  When the app on this device opened Grow's page, it comes back to the app by itself. */
export function CardSaved() {
  const cancelled = new URLSearchParams(window.location.search).has("cancelled");
  const [fromApp] = useState(() => peekCardFill() !== null);

  useEffect(() => {
    if (!fromApp) return;
    if (cancelled) {
      forgetCardFill(); // nothing to wait for
      return;
    }
    const t = setTimeout(returnToApp, 1800);
    return () => clearTimeout(t);
  }, [fromApp, cancelled]);

  return (
    <div className="solo">
      <div className="solo-card">
        <Brand size="md" tagline />
        {cancelled ? (
          <>
            <span className="solo-icon solo-icon-muted">
              <CloseIcon size={26} />
            </span>
            <h1>שמירת הכרטיס בוטלה</h1>
            <p>לא נשמר כרטיס. אפשר לפתוח שוב את הקישור שקיבלתם ולנסות שוב.</p>
          </>
        ) : (
          <>
            <span className="solo-icon">
              <CheckIcon size={28} />
            </span>
            <h1>הכרטיס נשמר בהצלחה</h1>
            <p>
              החיוב החודשי יתבצע מעכשיו בלחיצה, בלי להקליד את הכרטיס שוב.{" "}
              {fromApp ? "חוזרים לאפליקציה…" : "אפשר לסגור את הלשונית."}
            </p>
          </>
        )}
        {fromApp && (
          <button type="button" className="btn btn-primary btn-lg solo-action" onClick={returnToApp}>
            חזרה לאפליקציה
          </button>
        )}
      </div>
    </div>
  );
}
