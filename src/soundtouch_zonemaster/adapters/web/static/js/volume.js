// A volume bar that a finger can also drag: the house's, or one speaker's. Dragging shows the level
// it will set; letting go asks for it. Quieter is asked at once; louder climbs in steps of at most
// MAX_STEP a moment apart, so a slip to the top is no shock and can still be caught: a new release,
// or a press of - or +, ends a climb. Whether the bar is there at all, and whether a tap on it or
// only a drag of its handle moves it, is the person's choice (slidermode.js), read as it is used.
import { el } from "./dom.js";
import { lookAgain } from "./house.js";
import { sliderMode } from "./slidermode.js";
import { sayFailure } from "./toast.js";

export const MAX_STEP = 10; // the most the service takes in one request, either way (MAX_PAGE_STEP)
export const CLIMB_MS = 300; // between two steps up
const REPORTED_BY_MS = [600, 2500]; // the speakers say their new level, the slowest one a little later
// The round handle is 26 px wide: a finger that lands on it, or just beside it, has grabbed it.
const HANDLE_REACH_PX = 24;
const WOBBLE_PX = 4; // a finger that only presses wanders by a pixel or two; that is no drag

// key -> the climb under way there. Outside the slider that started it, which is built anew with its
// screen: a press on the new one ends the climb as well.
const climbs = new Map();

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

/**
 * ``value`` shows the number and ``level`` the bar; ``send(step)`` asks for one step and answers
 * once the house has taken it. ``key`` names whose volume it is. Gives {track, paint(volume), stop()}: ``track`` holds the bar and the
 * slider, ``paint`` follows the status (null for no level), ``stop`` ends a climb.
 */
export function volumeSlider({ key, value, level, label, send }) {
  const slider = el("input", { type: "range", class: "volume-slider", min: "0", max: "100", step: "1", value: "0", "aria-label": label });
  const track = el("div", { class: "volume-track" }, level, slider);
  let known = null; // the level the next request starts from
  let drawn = 0; // where the handle is drawn: the level shown, which during a climb is where it goes
  let editing = false; // a finger or a key is on the browser's slider: the status does not move it
  let climb = null; // the last climb this slider started; a new one, or stop(), ends it
  let grab = null; // the finger dragging the handle: {pointer, x, level, to}, from where it took hold

  const climbing = () => climb !== null && climbs.get(key) === climb;
  const show = (volume) => {
    drawn = volume ?? 0;
    value.textContent = volume === null ? "-" : String(volume);
    level.style.setProperty("--level", `${volume ?? 0}%`);
  };
  const paint = (volume) => {
    if (sliderMode() === "buttons") track.setAttribute("hidden", "");
    else track.removeAttribute("hidden");
    // Dragged by its handle, the bar takes the finger itself (app.css hides the browser's slider from
    // it): that slider would jump to a finger the moment it lands, a scroll's or a tap's included.
    track.classList.toggle("is-drag", sliderMode() === "drag");
    if (editing || climbing() || grab) return;
    known = volume;
    show(volume);
    slider.value = String(volume ?? 0);
    slider.disabled = volume === null;
    track.classList.toggle("is-off", volume === null);
  };
  const stop = () => climbs.delete(key);
  const goTo = async (target) => {
    if (known === null) return;
    stop(); // a release at the level just sent as well: the climb must not go on past it
    if (target === known) return;
    const mine = {};
    climb = mine;
    climbs.set(key, mine);
    const goesOn = () => climbs.get(key) === mine;
    let up = false; // a step up has been sent: the next one waits
    try {
      while (goesOn() && known !== target) {
        const step = Math.max(-MAX_STEP, Math.min(MAX_STEP, target - known));
        if (step > 0 && up) await wait(CLIMB_MS);
        if (!goesOn()) break;
        await send(step);
        known += step;
        up = step > 0;
      }
    } catch (error) {
      sayFailure(error);
    } finally {
      if (goesOn()) stop();
      lookAgain(...REPORTED_BY_MS);
    }
  };

  // Where the handle is drawn, in the page's x: the drawn level's share of the bar, from its start.
  // Not the level sent: during a climb the handle already stands where the climb goes.
  const rightToLeft = () => document.documentElement.dir === "rtl";
  const onTheHandle = (event) => {
    const box = track.getBoundingClientRect();
    const share = (drawn * box.width) / 100;
    const at = rightToLeft() ? box.right - share : box.left + share;
    return Math.abs(event.clientX - at) <= HANDLE_REACH_PX;
  };
  // The level moves as far as the finger has moved since it took hold, so a press alone moves nothing.
  const levelAt = (event) => {
    const moved = event.clientX - grab.x;
    if (grab.to === grab.level && Math.abs(moved) < WOBBLE_PX) return grab.level;
    const share = ((rightToLeft() ? -moved : moved) * 100) / track.getBoundingClientRect().width;
    return Math.round(Math.max(0, Math.min(100, grab.level + share)));
  };
  const showDragged = (volume) => {
    show(volume);
    slider.value = String(volume ?? 0);
  };
  track.addEventListener("pointerdown", (event) => {
    if (!track.classList.contains("is-drag") || known === null) return;
    if (grab || event.button !== 0 || !onTheHandle(event)) return; // a second finger leaves the first its drag
    grab = { pointer: event.pointerId, x: event.clientX, level: drawn, to: drawn };
    track.setPointerCapture(event.pointerId); // its moves and its end come here wherever it goes
  });
  // A mouse must not select text on its way, and the arrow keys go on from where it let go.
  track.addEventListener("mousedown", (event) => {
    if (!grab) return;
    event.preventDefault();
    slider.focus({ preventScroll: true });
  });
  // Only the finger that took hold moves the handle or ends the drag.
  const whileGrabbed = (then) => (event) => {
    if (grab?.pointer === event.pointerId) then(event);
  };
  track.addEventListener(
    "pointermove",
    whileGrabbed((event) => {
      grab.to = levelAt(event);
      showDragged(grab.to);
    }),
  );
  track.addEventListener(
    "pointerup",
    whileGrabbed(() => {
      const { level, to } = grab;
      grab = null;
      if (to === level) putBack(level);
      else goTo(to);
    }),
  );
  const giveUp = whileGrabbed(() => {
    const { level } = grab;
    grab = null;
    putBack(level);
  });
  track.addEventListener("pointercancel", giveUp); // the browser took the gesture for a scroll
  track.addEventListener("lostpointercapture", giveUp);
  // Nothing was asked: the bar shows the known level again, or where a climb still under way goes.
  const putBack = (level) => showDragged(climbing() ? level : known);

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
