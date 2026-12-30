import { useEffect, useRef, type RefObject } from "react";

/**
 * Swipe-to-dismiss for sheets and cards, the way a phone does it: while the finger is down the
 * element follows it 1:1 (no easing, no delay), and when it lifts a spring seeded with the
 * release velocity either throws the element off-screen or snaps it back.
 */
export interface SwipeOptions {
  /** 1: dismissed by dragging down (a bottom sheet). -1: by dragging up (a card at the top). */
  direction: 1 | -1;
  /** Decides per touch whether to track it, e.g. only on phones, only from the top of a scroller. */
  canStart: (target: Element) => boolean;
  /** 0 at rest, 1 when fully off-screen. Called every frame while the element moves. */
  onProgress: (progress: number) => void;
  /** The element has left the screen; unmount it. */
  onDismiss: () => void;
}

/** Phones: the breakpoint where dialogs become bottom sheets (styles.css). */
export const isPhone = () => window.matchMedia("(max-width: 720px)").matches;

const SLOP = 4; // px before a touch counts as a drag rather than a tap
const DISMISS_AT = 0.35; // of the element's height
const FLICK = 0.6; // px/ms: a fast short flick dismisses too
const STIFFNESS = 380;
const DAMPING = 34; // a touch under critical (2·√380 ≈ 39), so a hard fling settles with a hint of give

/** Past the resting edge the element gives a little, not the whole distance: there is nothing further. */
const rubber = (d: number) => 60 * (1 - 1 / (d / 60 + 1));

export function attachSwipe(el: HTMLElement, opts: SwipeOptions): () => void {
  let state: "idle" | "pending" | "dragging" | "animating" = "idle";
  let pointerId = -1;
  let startX = 0;
  let startY = 0;
  let lastY = 0;
  let lastT = 0;
  let velocity = 0; // px/ms, screen direction
  let offset = 0; // px toward dismissal
  let frame = 0;

  const size = () => el.offsetHeight || 1;

  const place = (y: number) => {
    el.style.transform = y === 0 ? "" : `translate3d(0, ${y}px, 0)`;
    opts.onProgress(Math.max(0, Math.min(1, (y * opts.direction) / size())));
  };

  const onDown = (e: PointerEvent) => {
    // A second finger: a pinch, not a swipe. Let go of the element.
    if (!e.isPrimary && (state === "pending" || state === "dragging")) {
      velocity = 0;
      if (state === "dragging") settle(false);
      else state = "idle";
      return;
    }
    if (state !== "idle" || !e.isPrimary || e.button !== 0) return;
    const target = e.target as Element;
    if (target.closest("input, textarea, select, button, a, [data-no-swipe]")) return;
    if (!opts.canStart(target)) return;
    state = "pending";
    pointerId = e.pointerId;
    startX = e.clientX;
    startY = lastY = e.clientY;
    lastT = e.timeStamp;
    velocity = 0;
    offset = 0;
  };

  const onMove = (e: PointerEvent) => {
    if (e.pointerId !== pointerId || (state !== "pending" && state !== "dragging")) return;
    const dx = e.clientX - startX;
    const dy = e.clientY - startY;
    if (state === "pending") {
      if (Math.abs(dx) < SLOP && Math.abs(dy) < SLOP) return;
      // Sideways, or away from the dismissal direction: not ours (a scroll, a selection).
      if (Math.abs(dx) > Math.abs(dy) || dy * opts.direction <= 0) {
        state = "idle";
        return;
      }
      state = "dragging";
      try {
        el.setPointerCapture(pointerId);
      } catch {
        /* a pointer the browser no longer tracks; the move still works while it stays over us */
      }
      el.classList.add("is-dragging");
      el.style.willChange = "transform";
    }
    const dt = e.timeStamp - lastT;
    if (dt > 0) velocity = velocity * 0.4 + ((e.clientY - lastY) / dt) * 0.6;
    lastY = e.clientY;
    lastT = e.timeStamp;
    const along = dy * opts.direction;
    offset = along >= 0 ? along : -rubber(-along);
    place(offset * opts.direction);
  };

  const onUp = (e: PointerEvent) => {
    if (e.pointerId !== pointerId) return;
    if (state !== "dragging") {
      state = "idle";
      return;
    }
    if (e.timeStamp - lastT > 80) velocity = 0; // held still before letting go
    const v = velocity * opts.direction; // toward dismissal
    const flungBack = v < -FLICK;
    const dismiss = !flungBack && (offset > size() * DISMISS_AT || (v > FLICK && offset > 12));
    settle(dismiss);
  };

  // Our drags must not also scroll: once a touch is ours (or is heading our way), the browser
  // keeps its hands off. Touches going the other way scroll as usual.
  const onTouchMove = (e: TouchEvent) => {
    if (state === "dragging") e.preventDefault();
    else if (state === "pending" && e.cancelable) {
      const dy = e.touches[0].clientY - startY;
      if (dy * opts.direction > 0 && Math.abs(dy) >= Math.abs(e.touches[0].clientX - startX)) e.preventDefault();
    }
  };

  const settle = (dismiss: boolean) => {
    state = "animating";
    try {
      el.releasePointerCapture(pointerId);
    } catch {
      /* already released */
    }
    const from = offset * opts.direction;
    const to = dismiss ? opts.direction * (size() + 40) : 0;
    const finish = () => {
      el.classList.remove("is-dragging");
      el.style.willChange = "";
      state = "idle";
      if (dismiss) opts.onDismiss();
      else place(0);
    };
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      place(to);
      finish();
      return;
    }
    // Spring from where the finger let go, at the speed it was moving.
    let x = from;
    let v = velocity * 1000; // px/s
    let last = performance.now();
    const step = (now: number) => {
      // Real elapsed time in small fixed steps: a dropped frame skips ahead instead of slowing down.
      let elapsed = Math.min((now - last) / 1000, 0.25);
      last = now;
      let done = false;
      while (elapsed > 0 && !done) {
        const h = Math.min(elapsed, 1 / 120);
        elapsed -= h;
        v += (-STIFFNESS * (x - to) - DAMPING * v) * h;
        x += v * h;
        const passed = (to - x) * Math.sign(to - from || 1) <= 0;
        done = dismiss ? passed : Math.abs(x - to) < 0.3 && Math.abs(v) < 20;
      }
      if (done) {
        place(to);
        finish();
        return;
      }
      place(x);
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
  };

  el.addEventListener("pointerdown", onDown);
  el.addEventListener("pointermove", onMove);
  el.addEventListener("pointerup", onUp);
  el.addEventListener("pointercancel", onUp);
  el.addEventListener("touchmove", onTouchMove, { passive: false });
  return () => {
    cancelAnimationFrame(frame);
    el.removeEventListener("pointerdown", onDown);
    el.removeEventListener("pointermove", onMove);
    el.removeEventListener("pointerup", onUp);
    el.removeEventListener("pointercancel", onUp);
    el.removeEventListener("touchmove", onTouchMove);
  };
}

/** attachSwipe for a React element; the options may change between renders. */
export function useSwipe(ref: RefObject<HTMLElement | null>, opts: SwipeOptions) {
  const live = useRef(opts);
  live.current = opts;
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    return attachSwipe(el, {
      direction: opts.direction,
      canStart: (t) => live.current.canStart(t),
      onProgress: (p) => live.current.onProgress(p),
      onDismiss: () => live.current.onDismiss(),
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ref, opts.direction]);
}
