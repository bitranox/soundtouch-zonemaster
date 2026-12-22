// A stroke across a phone's screen goes to the bottom bar's next tab (to the left) or the one before it
// (to the right), round from the last to the first. It is a second way only: the bar's tabs stay, a
// tablet (whose bar is hidden) never swipes, a mouse never does, and the settings, which are no tab, have none. Touch events, not pointer events,
// so that the browser keeps its own vertical scroll and its pinch zoom.
import { enterFrom, tabOf, TABS } from "./chrome.js";
import { go } from "./router.js";

const SWIPE_PX = 60; // a tap wobbles by a few px; a stroke across a phone's 360 px goes much further
const SLANT = 2; // at least twice as far across as down, so a scroll that drifts sideways stays a scroll
const SWIPE_MS = 700; // a stroke, not a finger that rested on the screen while its owner read
const EDGE_PX = 24; // the phone's own back and forward strokes start at the screen's edges
const QUIET_MS = 400; // a click a browser may still send at the stroke's end is the stroke's

// A finger on one of these moves the control under it, so the stroke is the control's. So does one on
// a volume bar, which takes the finger itself where it is dragged by its handle (volume.js).
const OWN_STROKES = new Set(["INPUT", "SELECT", "TEXTAREA"]);
const ownsStrokes = (node) => OWN_STROKES.has(node.tagName) || node.classList.contains("volume-track");

function strokeOwnedBy(node, area) {
  for (; node && node !== area; node = node.parentNode) if (ownsStrokes(node)) return true;
  return false;
}

// The bar is the stylesheet's to show or hide, so whether it is shown is asked of the page itself.
function barShown() {
  return getComputedStyle(document.getElementById("tabs")).display !== "none";
}

/** The tab ``step`` places after (1) or before (-1) the one the screen ``screen`` belongs to. */
export function tabAfter(screen, step) {
  const here = TABS.findIndex((one) => one.name === tabOf(screen));
  return TABS[(here + step + TABS.length) % TABS.length];
}

/** Lets a stroke across ``area`` change the tab. */
export function wireSwipe(area) {
  let stroke = null;
  let quietUntil = -Infinity;
  const begin = (event) => {
    if (event.touches.length !== 1 || !barShown() || tabOf(document.body.dataset.screen) === null || strokeOwnedBy(event.target, area)) return null;
    const { clientX: x, clientY: y } = event.touches[0];
    if (x < EDGE_PX || x > innerWidth - EDGE_PX) return null;
    return { x, y, at: event.timeStamp };
  };
  area.addEventListener("touchstart", (event) => (stroke = begin(event)), { passive: true }); // a second finger ends it
  area.addEventListener("touchcancel", () => (stroke = null), { passive: true });
  area.addEventListener(
    "touchend",
    (event) => {
      const from = stroke;
      stroke = null;
      if (!from) return;
      const { clientX, clientY } = event.changedTouches[0];
      const across = clientX - from.x;
      const down = clientY - from.y;
      if (Math.abs(across) < SWIPE_PX || Math.abs(across) < SLANT * Math.abs(down) || event.timeStamp - from.at > SWIPE_MS) return;
      quietUntil = event.timeStamp + QUIET_MS;
      const step = across < 0 ? 1 : -1;
      enterFrom(step === 1 ? "right" : "left");
      go(tabAfter(document.body.dataset.screen, step).href);
    },
    { passive: true },
  );
  area.addEventListener(
    "click",
    (event) => {
      if (event.timeStamp > quietUntil) return;
      event.preventDefault();
      event.stopPropagation();
    },
    { capture: true },
  );
}
