// What the page knows about the house's settings, and the one way it changes them. A change shows at
// once and goes out one request at a time: while one is under way only the newest wish for each
// setting waits, so ten quick taps are two requests, and no answer overtakes a later change.
import { api } from "./api.js";
import { sayFailure } from "./toast.js";

export const CONSOLES = "membership.consoles_allowed";

// How far the page's buttons take each number. The house accepts more than some of these ends (an
// idle time up to a day), so a value set elsewhere can lie past them and is stepped from where it is.
export const STEPPERS = {
  "membership.idle_off_min": { least: 0, most: 240, step: 5 },
  "mpd.rewind_s": { least: 0, most: 60, step: 5 },
  "volume.fade_s": { least: 0, most: 5, step: 0.2 },
  "dialling.window_s": { least: 0.5, most: 2, step: 0.1 },
  "dialling.hold_threshold_s": { least: 1, most: 2, step: 0.1 },
};

const NEAR = 1e-6; // 0.7 / 0.1 is not 7 in floating point; a value this close to a step is on it
const BACK = Symbol("back to the configured value");

let said = null; // the settings as the house last said them
const wishes = new Map(); // by name: what is to be sent next
let sending = null; // {name, value}: what is under way
let sent = 0; // counts the changes, so that a read which began before one is not believed after it
let working = null; // the run that sends the wishes, while there is one
let paint = () => {}; // paints the settings screen that is open

/** ``painted`` paints the open screen now and after every change; the screen before it is let go. */
export function watchSettings(painted) {
  paint = painted;
  paint();
}

export async function loadSettings() {
  const before = working ? null : sent; // what is read beside a change may be from before it
  const answer = await api.settings();
  if (before === sent) said = answer;
  paint();
}

/** Whether the house has said its settings yet; until then no value is known and none can be set. */
export function settingsKnown() {
  return said !== null;
}

/** The release the service runs, as the house said it; null until it has. */
export function runningVersion() {
  return said?.version ?? null;
}

/** The consoles as [{id, name}], whether or not they may play with the house. */
export function consoles() {
  return said?.consoles ?? [];
}

/** What setting ``name`` shows: the newest wish, else what the house runs on, null while unknown. */
export function shownValue(name) {
  if (!said) return null;
  const one = said.settings[name];
  const wish = wishes.has(name) ? wishes.get(name) : sending?.name === name ? sending.value : one.value;
  return wish === BACK ? one.default : wish;
}

export function consolePlays(id) {
  return Boolean(shownValue(CONSOLES)?.includes(id));
}

export function letConsolePlay(id, plays) {
  const others = shownValue(CONSOLES).filter((one) => one !== id);
  return wish(CONSOLES, plays ? [...others, id] : others);
}

// The next step from ``value``, or null when it is at or past the end in that direction. A value
// between two steps goes to the nearer one that way: 0.62 up is 0.7 and down is 0.6.
export function stepped(name, value, direction) {
  const { least, most, step } = STEPPERS[name];
  if (direction > 0 ? value > most - NEAR : value < least + NEAR) return null;
  const at = (value - least) / step;
  const steps = direction > 0 ? Math.floor(at + NEAR) + 1 : Math.ceil(at - NEAR) - 1;
  const next = Number((least + steps * step).toFixed(1));
  return direction > 0 ? Math.min(next, most) : Math.max(next, least);
}

export function stepSetting(name, direction) {
  const value = shownValue(name);
  const next = value === null ? null : stepped(name, value, direction);
  if (next !== null) wish(name, next);
}

/** Puts back every setting somebody set. Answers "done", "nothing" when none was set, or "failed". */
export async function putAllBack() {
  const changed = Object.keys(said.settings).filter((name) => said.settings[name].set_by !== null || wishes.has(name) || sending?.name === name);
  if (changed.length === 0) return "nothing";
  const runs = changed.map((name) => wish(name, BACK));
  return (await runs[0]) ? "done" : "failed";
}

// Resolves to whether everything that was waiting reached the house.
function wish(name, value) {
  wishes.set(name, value);
  working ??= sendAll().finally(() => (working = null));
  paint();
  return working;
}

async function sendAll() {
  let arrived = true;
  while (wishes.size > 0) {
    const [[name, value]] = wishes;
    wishes.delete(name);
    sending = { name, value };
    sent += 1;
    try {
      said = await (value === BACK ? api.resetSetting(name) : api.setSetting(name, value));
      sending = null;
    } catch (error) {
      await giveUp(error);
      arrived = false;
    }
    paint();
  }
  return arrived;
}

// A change the house did not take is not kept on the screen, and neither is what waited behind it.
// Whether an unanswered one arrived is not known, so the house is asked what it runs on.
async function giveUp(error) {
  wishes.clear();
  sending = null;
  paint();
  sayFailure(error);
  try {
    said = await api.settings();
  } catch {
    // what the house said last is all the page has
  }
}
