// How a volume bar may be moved, chosen on the settings page and kept by this browser alone, the way
// the language is: a phone in a pocket wants other controls than a tablet on the wall. A tap on a bar
// moves the volume to where it landed, which happened by accident while scrolling, so the bar is
// hidden unless somebody asks for it.
const STORE_KEY = "zonemaster.volumeSlider";

/** Only the - and + buttons; a bar moved only by dragging its handle; a bar a tap moves. */
export const SLIDER_MODES = ["buttons", "drag", "tap"];
export const DEFAULT_SLIDER_MODE = "buttons";

let chosen = null; // this visit's choice, while the browser could not keep it

export function sliderMode() {
  if (chosen) return chosen;
  let kept = null;
  try {
    kept = localStorage.getItem(STORE_KEY);
  } catch {
    // a browser that keeps no storage (private mode, storage off) starts at the default
  }
  return SLIDER_MODES.includes(kept) ? kept : DEFAULT_SLIDER_MODE;
}

export function useSliderMode(mode) {
  if (!SLIDER_MODES.includes(mode)) return;
  try {
    localStorage.setItem(STORE_KEY, mode);
    chosen = null; // read from the storage, where another tab may choose after this one
  } catch {
    chosen = mode; // kept for this visit only
  }
}
