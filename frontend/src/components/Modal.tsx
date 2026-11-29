import { useEffect, useRef, useState, type ReactNode } from "react";
import { CloseIcon } from "./icons";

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
function dimmedTopColor(backdrop: HTMLElement): string | null {
  const over = parseColor(getComputedStyle(backdrop).backgroundColor);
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

interface Props {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
}

export function Modal({ title, onClose, children, footer, wide = false }: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    // The page behind stays put while the dialog is open.
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
    };
  }, [onClose]);

  // Dim the status-bar area too: an opaque strip in the dimmed colour at the top edge
  // (looks identical to the dimmed bar beneath it), and the same colour as theme-color.
  const backdropRef = useRef<HTMLDivElement>(null);
  const [tint, setTint] = useState<string | null>(null);
  useEffect(() => {
    const color = backdropRef.current && dimmedTopColor(backdropRef.current);
    if (!color) return;
    setTint(color);
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    const before = meta?.content;
    if (meta) meta.content = color;
    return () => {
      if (meta && before !== undefined) meta.content = before;
    };
  }, []);

  return (
    <div
      ref={backdropRef}
      className="modal-backdrop"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      {tint && <div className="modal-tint" style={{ background: tint }} aria-hidden />}
      <div className={wide ? "modal modal-wide" : "modal"} role="dialog" aria-modal="true" aria-label={title}>
        <header className="modal-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="סגירה">
            <CloseIcon />
          </button>
        </header>
        <div className="modal-body">{children}</div>
        {footer && <footer className="modal-foot">{footer}</footer>}
      </div>
    </div>
  );
}
