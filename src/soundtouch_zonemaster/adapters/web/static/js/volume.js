// A volume bar that a finger can also drag: the house's, or one speaker's. Dragging shows the level
// it will set; letting go asks for it. Quieter is asked at once; louder climbs in steps of at most
// MAX_STEP a moment apart, so a slip to the top is no shock and can still be caught: a new release,
// or a press of - or +, ends a climb.
import { el } from "./dom.js";
import { lookAgain } from "./house.js";
import { sayFailure } from "./toast.js";

export const MAX_STEP = 10; // the most the service takes in one request, either way (MAX_PAGE_STEP)
export const CLIMB_MS = 300; // between two steps up
const REPORTED_BY_MS = [600, 2500]; // the speakers say their new level, the slowest one a little later

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

/**
 * ``value`` shows the number and ``level`` the bar; ``send(step)`` asks for one step and answers
 * once the house has taken it. Gives {track, paint(volume), stop()}: ``track`` holds the bar and the
 * slider, ``paint`` follows the status (null for no level), ``stop`` ends a climb.
 */
export function volumeSlider({ value, level, label, send }) {
  const slider = el("input", { type: "range", class: "volume-slider", min: "0", max: "100", step: "1", value: "0", "aria-label": label });
  const track = el("div", { class: "volume-track" }, level, slider);
  let known = null; // the level the next request starts from
  let editing = false; // a finger or a key is on the slider: the status does not move it
  let climb = 0; // which climb is running; a new one, or stop(), ends the one before
  let climbing = false;

  const show = (volume) => {
    value.textContent = volume === null ? "-" : String(volume);
    level.style.setProperty("--level", `${volume ?? 0}%`);
  };
  const paint = (volume) => {
    if (editing || climbing) return;
    known = volume;
    show(volume);
    slider.value = String(volume ?? 0);
    slider.disabled = volume === null;
    track.classList.toggle("is-off", volume === null);
  };
  const stop = () => {
    climb += 1;
    climbing = false;
  };
  const goTo = async (target) => {
    if (known === null || target === known) return;
    stop();
    const mine = climb;
    climbing = true;
    let up = false; // a step up has been sent: the next one waits
    try {
      while (mine === climb && known !== target) {
        const step = Math.max(-MAX_STEP, Math.min(MAX_STEP, target - known));
        if (step > 0 && up) await wait(CLIMB_MS);
        if (mine !== climb) break;
        await send(step);
        known += step;
        up = step > 0;
      }
    } catch (error) {
      sayFailure(error);
    } finally {
      if (mine === climb) climbing = false;
      lookAgain(...REPORTED_BY_MS);
    }
  };

  slider.addEventListener("input", () => {
    editing = true;
    show(Number(slider.value));
  });
  slider.addEventListener("change", () => {
    editing = false;
    goTo(Number(slider.value));
  });
  // A drag let go where it started sends no change, so the status must take the slider back; one let
  // go elsewhere waits for its change, which a status read in between would otherwise undo.
  const letGo = () => {
    if (Number(slider.value) === known) editing = false;
  };
  slider.addEventListener("pointerup", letGo);
  slider.addEventListener("pointercancel", letGo);
  slider.addEventListener("blur", () => (editing = false));
  return { track, paint, stop };
}
