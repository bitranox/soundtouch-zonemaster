// The one rule for a button whose press means something else once the house has answered: Play that
// becomes Stop, the power button, the heart. The house answers in some 10 ms, so the second half of a
// double tap would find the button reversed and undo what the first half did.
const DOUBLE_TAP_MS = 500; // what a browser and the usual desktops take two taps apart for one double tap

// ``act`` for a button's click: run by the first press of a double tap and not by the second. The
// time is the press's own, not the moment it is handled, and counted from the last press that was
// acted on. One per button, so a press on another one is always a wish of its own. The keyboard's
// presses are clicks too.
export function oncePerDoubleTap(act) {
  let actedAt = -Infinity;
  return ({ timeStamp }) => {
    if (timeStamp - actedAt <= DOUBLE_TAP_MS) return;
    actedAt = timeStamp;
    act();
  };
}

// How long a press is held before it is a hold: past a tap's 0.1 to 0.3 s, and short of the 0.8 s
// after which a phone shows its own long-press menu.
export const HOLD_MS = 600;

// How far a finger may slide before its press is a stroke and not a hold.
const SLIDE_PX = 10;

// ``tap`` for a tap or the keyboard's press, once per double tap; ``hold`` once a press has been held
// for HOLD_MS, at that moment, while the finger is still down and has not slid away (a swipe that
// starts on the button is no hold). The click a browser still sends when a held finger lifts is the
// hold's and is swallowed.
export function tapOrHold(node, { tap, hold }) {
  let timer = null;
  let held = false;
  let start = null;
  const release = () => {
    clearTimeout(timer);
    timer = null;
  };
  node.addEventListener("pointermove", ({ clientX, clientY }) => {
    if (timer !== null && Math.hypot(clientX - start.x, clientY - start.y) > SLIDE_PX) release();
  });
  node.addEventListener("pointerdown", ({ clientX, clientY }) => {
    release();
    held = false;
    start = { x: clientX, y: clientY };
    timer = setTimeout(() => {
      timer = null;
      held = true;
      hold();
    }, HOLD_MS);
  });
  for (const type of ["pointerup", "pointerleave", "pointercancel"]) node.addEventListener(type, release);
  node.addEventListener("contextmenu", (event) => event.preventDefault());
  const tapped = oncePerDoubleTap(tap);
  node.addEventListener("click", (event) => {
    if (held) {
      held = false;
      return;
    }
    tapped(event);
  });
}
