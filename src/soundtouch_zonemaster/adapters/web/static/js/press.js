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
