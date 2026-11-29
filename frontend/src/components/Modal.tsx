import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { CloseIcon } from "./icons";
import { isPhone, useSwipe } from "./swipe";

/** Reads a computed "rgb(r, g, b)" or "rgba(r, g, b, a)". */
function parseColor(css: string): [number, number, number, number] | null {
  const m = /rgba?\(([^)]+)\)/.exec(css);
  if (!m) return null;
  const [r, g, b, a = 1] = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
  return [r, g, b, a];
}

/**
 * The colour the top of the screen turns under the backdrop. Phones paint the status-bar
 * area themselves (theme-color, or iOS 26 Safari sampling an opaque fixed element at the
 * top), so the translucent backdrop never dims it. We hand them this colour instead.
 */
function dimmedTopColor(backdrop: HTMLElement, dim: HTMLElement): string | null {
  const over = parseColor(getComputedStyle(dim).backgroundColor);
  if (!over) return null;
  const hit = document.elementsFromPoint(window.innerWidth / 2, 1).find((el) => !backdrop.contains(el));
  // The first ancestor with a background is what shows through the backdrop there.
  let el: Element | null = hit ?? null;
  while (el) {
    const under = parseColor(getComputedStyle(el).backgroundColor);
    if (under && under[3] > 0) {
      if (under[3] < 1) return null;
      const mix = (i: number) => Math.round(over[i] * over[3] + under[i] * (1 - over[3]));
      return `rgb(${mix(0)}, ${mix(1)}, ${mix(2)})`;
    }
    el = el.parentElement;
  }
  return null;
}

// The page behind stays put while a dialog is open; nested dialogs share one lock.
let locks = 0;
function lockPage() {
  if (locks++ === 0) document.documentElement.classList.add("has-modal");
  return () => {
    if (--locks === 0) document.documentElement.classList.remove("has-modal");
  };
}

const CLOSE_MS = 600; // longer than the longest close transition (styles.css)

interface Props {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
}

/**
 * A dialog on desktop, a bottom sheet on phones. It is rendered on <body>, sized to the part
 * of the screen that is actually visible (so the keyboard doesn't push it off), slides in and
 * out, and on phones can be dragged shut with a finger.
 */
export function Modal({ title, onClose, children, footer, wide = false }: Props) {
  const backdropRef = useRef<HTMLDivElement>(null);
  const dimRef = useRef<HTMLDivElement>(null);
  const sheetRef = useRef<HTMLDivElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  // "closed" on the first frame and while leaving; the transition in between is CSS.
  const [state, setState] = useState<"closed" | "open">("closed");
  const closing = useRef(false);
  const mounted = useRef(true);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    mounted.current = true;
    // Make the browser take in the closed position before we leave it, so the move animates.
    void sheetRef.current?.getBoundingClientRect();
    setState("open");
    const unlock = lockPage();
    return () => {
      mounted.current = false;
      unlock();
    };
  }, []);

  /** Plays the exit, then tells the owner to unmount. */
  const requestClose = useCallback(() => {
    if (closing.current) return;
    closing.current = true;
    const sheet = sheetRef.current;
    if (!sheet || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      onCloseRef.current();
      return;
    }
    setState("closed");
    let done = false;
    const onEnd = (e: TransitionEvent) => e.target === sheet && finish();
    const finish = () => {
      if (done) return;
      done = true;
      sheet.removeEventListener("transitionend", onEnd);
      if (mounted.current) onCloseRef.current();
    };
    sheet.addEventListener("transitionend", onEnd);
    window.setTimeout(finish, CLOSE_MS);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && requestClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [requestClose]);

  // Phones: the keyboard shrinks the visible part of the screen and may pan it; the dialog
  // follows that part, so the backdrop stays edge to edge and the sheet stays above the keys.
  useEffect(() => {
    const vv = window.visualViewport;
    const el = backdropRef.current;
    if (!vv || !el) return;
    const fit = () => {
      el.style.top = `${vv.offsetTop}px`;
      el.style.left = `${vv.offsetLeft}px`;
      el.style.width = `${vv.width}px`;
      el.style.height = `${vv.height}px`;
    };
    fit();
    vv.addEventListener("resize", fit);
    vv.addEventListener("scroll", fit);
    return () => {
      vv.removeEventListener("resize", fit);
      vv.removeEventListener("scroll", fit);
    };
  }, []);

  // Drag the sheet down to close it (phones). The dim fades with the drag.
  useSwipe(sheetRef, {
    direction: 1,
    canStart: (target) => {
      if (!isPhone() || closing.current) return false;
      const body = bodyRef.current;
      return !(body && body.contains(target) && body.scrollTop > 0); // scrolled content scrolls first
    },
    onProgress: (p) => {
      const dim = dimRef.current;
      if (!dim) return;
      dim.style.transition = p > 0 ? "none" : "";
      dim.style.opacity = p > 0 ? String(1 - p) : "";
    },
    onDismiss: () => {
      closing.current = true;
      onCloseRef.current();
    },
  });

  // Dim the status-bar area too: an opaque strip in the dimmed colour at the top edge
  // (looks identical to the dimmed bar beneath it), and the same colour as theme-color.
  const [tint, setTint] = useState<string | null>(null);
  useEffect(() => {
    const color = backdropRef.current && dimRef.current && dimmedTopColor(backdropRef.current, dimRef.current);
    if (!color) return;
    setTint(color);
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    const before = meta?.content;
    if (meta) meta.content = color;
    return () => {
      if (meta && before !== undefined) meta.content = before;
    };
  }, []);

  return createPortal(
    <div ref={backdropRef} className="modal-backdrop" data-state={state}>
      <div ref={dimRef} className="modal-dim" onClick={requestClose}>
        {tint && <div className="modal-tint" style={{ background: tint }} aria-hidden />}
      </div>
      <div ref={sheetRef} className={wide ? "modal modal-wide" : "modal"} role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-grabber" aria-hidden />
        <header className="modal-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={requestClose} aria-label="סגירה">
            <CloseIcon />
          </button>
        </header>
        <div ref={bodyRef} className="modal-body">
          {children}
        </div>
        {footer && <footer className="modal-foot">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}
