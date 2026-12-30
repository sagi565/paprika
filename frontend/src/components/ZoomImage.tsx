import { useEffect, useRef } from "react";

const MAX = 5;
const DOUBLE_TAP_SCALE = 2.5;
const SNAP_BELOW = 1.05; // a pinch that ends about where it began goes back to the whole image
const TAP_MS = 300; // between the two taps of a double tap
const TAP_SLOP = 10; // px a finger may wander and still be a tap
const TAP_NEAR = 40; // px between the two taps

const clamp = (n: number, min: number, max: number) => Math.min(max, Math.max(min, n));

/** The middle of the fingers, and how far apart they are (0 for a single finger). */
function grip(touches: Touch[]) {
  const [a, b = a] = touches;
  return {
    x: (a.clientX + b.clientX) / 2,
    y: (a.clientY + b.clientY) / 2,
    gap: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY),
  };
}

/**
 * Pinch to zoom, one finger to move around while zoomed, double tap to zoom in and out. The page
 * itself can't be pinched (index.html locks its scale), so the image zooms inside its own frame.
 */
function attachZoom(frame: HTMLElement, img: HTMLElement): () => void {
  let scale = 1;
  let x = 0;
  let y = 0;
  let last = { x: 0, y: 0, gap: 0 };
  let down: { x: number; y: number } | null = null; // a touch that may still turn out to be a tap
  let lastTap: { x: number; y: number; t: number } | null = null;

  const place = (animate: boolean) => {
    img.style.transition = animate ? "transform 0.25s cubic-bezier(0.32, 0.72, 0, 1)" : "none";
    img.style.transform = scale === 1 ? "" : `translate(${x}px, ${y}px) scale(${scale})`;
    frame.classList.toggle("is-zoomed", scale > 1);
    // While zoomed a finger moves the image, not the sheet around it (swipe.ts).
    frame.toggleAttribute("data-no-swipe", scale > 1);
  };

  /** Scales around a point of the screen, then moves; the image always keeps covering its frame. */
  const zoom = (to: number, atX: number, atY: number, dx = 0, dy = 0) => {
    const box = frame.getBoundingClientRect();
    const next = clamp(to, 1, MAX);
    const k = next / scale;
    const px = atX - box.left;
    const py = atY - box.top;
    const wantY = py - (py - y) * k + dy;
    x = clamp(px - (px - x) * k + dx, box.width * (1 - next), 0);
    y = clamp(wantY, box.height * (1 - next), 0);
    scale = next;
    return wantY - y; // what the image couldn't move, being at its edge
  };

  const fingers = (e: TouchEvent) =>
    Array.from(e.touches)
      .filter((t) => frame.contains(t.target as Node))
      .slice(0, 2);

  const onStart = (e: TouchEvent) => {
    const touches = fingers(e);
    last = grip(touches);
    down = touches.length === 1 ? { x: last.x, y: last.y } : null;
    if (touches.length > 1) {
      lastTap = null;
      if (e.cancelable) e.preventDefault();
    }
  };

  const onMove = (e: TouchEvent) => {
    const touches = fingers(e);
    if (touches.length === 0) return;
    const now = grip(touches);
    if (down && Math.hypot(now.x - down.x, now.y - down.y) > TAP_SLOP) down = null;
    if (touches.length === 1 && scale === 1) return; // scrolls the page or drags the sheet, as usual
    if (e.cancelable) e.preventDefault();
    const pinching = touches.length === 2 && last.gap > 0;
    const to = pinching ? (scale * now.gap) / last.gap : scale;
    const left = zoom(to, last.x, last.y, now.x - last.x, now.y - last.y);
    // At the image's top or bottom edge the finger goes on to scroll what is around it.
    if (!pinching && left) (frame.closest(".modal-body") ?? document.scrollingElement)?.scrollBy(0, -left);
    last = now;
    place(false);
  };

  const onEnd = (e: TouchEvent) => {
    const touches = fingers(e);
    if (touches.length > 0) {
      last = grip(touches); // carry on with the finger that stayed
      return;
    }
    if (scale !== 1 && scale < SNAP_BELOW) {
      scale = 1;
      x = y = 0;
      place(true);
    }
    const tap = e.type === "touchend" ? down : null;
    down = null;
    if (!tap) {
      lastTap = null;
      return;
    }
    if (lastTap && e.timeStamp - lastTap.t < TAP_MS && Math.hypot(tap.x - lastTap.x, tap.y - lastTap.y) < TAP_NEAR) {
      lastTap = null;
      if (e.cancelable) e.preventDefault();
      zoom(scale > 1 ? 1 : DOUBLE_TAP_SCALE, tap.x, tap.y);
      place(true);
    } else {
      lastTap = { ...tap, t: e.timeStamp };
    }
  };

  // Inside a link (Send.tsx): a tap opens it only while the whole image is showing.
  const onClick = (e: MouseEvent) => {
    if (scale > 1) e.preventDefault();
  };

  // Turning the phone resizes the frame, and the position is in its pixels.
  const onResize = () => {
    if (scale === 1) return;
    scale = 1;
    x = y = 0;
    place(false);
  };

  frame.addEventListener("touchstart", onStart, { passive: false });
  frame.addEventListener("touchmove", onMove, { passive: false });
  frame.addEventListener("touchend", onEnd);
  frame.addEventListener("touchcancel", onEnd);
  frame.addEventListener("click", onClick);
  window.addEventListener("orientationchange", onResize);
  return () => {
    frame.removeEventListener("touchstart", onStart);
    frame.removeEventListener("touchmove", onMove);
    frame.removeEventListener("touchend", onEnd);
    frame.removeEventListener("touchcancel", onEnd);
    frame.removeEventListener("click", onClick);
    window.removeEventListener("orientationchange", onResize);
  };
}

/** An image that zooms under two fingers, inside the space it takes up. */
export function ZoomImage({ src, alt }: { src: string; alt: string }) {
  const frameRef = useRef<HTMLSpanElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (frameRef.current && imgRef.current) return attachZoom(frameRef.current, imgRef.current);
  }, []);
  return (
    <span ref={frameRef} className="zoom-frame">
      <img ref={imgRef} src={src} alt={alt} />
    </span>
  );
}
