// What a pressed button shows until the house has done what it asks, chosen on the settings page and
// kept by this browser alone, as slidermode.js keeps its choice.
const STORE_KEY = "zonemaster.pressFeedback";

/** The state asked for, at once; or the state as it is, with a spinner in the button. */
export const PRESS_MODES = ["immediate", "spinner"];
export const DEFAULT_PRESS_MODE = "immediate";

let chosen = null; // this visit's choice, for a browser that keeps no storage

export function pressMode() {
  if (chosen) return chosen;
  let kept = null;
  try {
    kept = localStorage.getItem(STORE_KEY);
  } catch {
    // a browser that keeps no storage (private mode, storage off) starts at the default
  }
  return PRESS_MODES.includes(kept) ? kept : DEFAULT_PRESS_MODE;
}

export function usePressMode(mode) {
  if (!PRESS_MODES.includes(mode)) return;
  chosen = mode;
  try {
    localStorage.setItem(STORE_KEY, mode);
  } catch {
    // kept for this visit only
  }
}

export const spinning = () => pressMode() === "spinner";
