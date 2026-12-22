// What a person asked for and the house has not reported yet: the one place that holds it. The views
// read it through lastStatus() (house.js), which lays the open wishes over what the house said, so a
// tile, a card and the summary can never tell different stories. A wish ends when a status agrees
// with it, when its request fails, when a later press replaces it, or when its time runs out.
import { t } from "./i18n.js";
import { spinning } from "./pressmode.js";
import { say } from "./toast.js";

const wishes = new Map(); // key -> wish, in the order of the presses: a later one is laid over an earlier one
let moment = 0; // counts status reads begun and answers taken, to tell which of two came first
let house = { read: async () => {}, said: () => null, paint: () => {} }; // given once, by house.js
let due = new Set(); // the wishes whose time has run out and that wait for the read below
let lastRead = null; // that read, one for all of them

export function wireWishes(given) {
  house = given;
}

/** The place in time of something that happens now, for ``settle``. */
export const now = () => (moment += 1);

/**
 * Opens the wish ``key``, in place of an earlier one. ``show(status)`` is the status with it granted
 * and ``agrees(status)`` whether the house reports it so; ``near(status)`` whether what it reports
 * will do once the time is up. ``patience`` holds the waits (ms) counted from the house's answer:
 * after each the status is read once more. ``name`` is who it is about, for the notice when nothing
 * came of it; null for a wish that then simply ends. ``by`` names the button.
 */
export function wish(key, { show = (status) => status, agrees = () => true, near = () => false, patience = [], name = null, by = null, always = false, ...more }) {
  end(wishes.get(key));
  const made = { key, show, agrees, near, patience, name, by, always, answeredAt: null, timer: null, holds: 0, ...more };
  wishes.set(key, made);
  house.paint();
  return made;
}

export const openWish = (key) => wishes.get(key) ?? null;

const isOpen = (one) => one !== null && wishes.get(one.key) === one;

/** Whether a button ``by`` of the open wish ``key`` turns its spinner. */
export function spins(key, ...by) {
  const one = wishes.get(key);
  return spinning() && one !== undefined && (by.length === 0 || by.includes(one.by));
}

/** The wish is asked of the house once more, for a step more: what it reports meanwhile proves nothing. */
export function asking(one) {
  if (!isOpen(one)) return;
  one.answeredAt = null;
  clearTimeout(one.timer);
  house.paint();
}

/** The house has taken the wish: from here on its next status may end it, and its time runs. */
export function granted(one) {
  if (!isOpen(one)) return;
  one.answeredAt = now();
  runOut(one, 0);
  house.paint();
}

/** The wish is over; false when a later press had replaced it already, whose wish stands. */
export function drop(one) {
  if (!isOpen(one)) return false;
  end(one);
  house.paint();
  return true;
}

/** Every open wish whose key begins with ``kind`` is over. */
export function dropAll(kind) {
  for (const one of [...wishes.values()]) if (one.key.startsWith(kind)) end(one);
}

/** The wish does not run out until it is released: a press still to be answered may have ended it. */
export function hold(one) {
  if (isOpen(one)) one.holds += 1;
}

/** That press changed nothing, so the time of the wish runs again, from here. */
export function release(one) {
  if (!isOpen(one)) return;
  one.holds -= 1;
  if (one.holds === 0 && one.answeredAt !== null) runOut(one, 0);
}

function end(one) {
  if (!one) return;
  clearTimeout(one.timer);
  wishes.delete(one.key);
}

/** The status as the page shows it; in the spinner's mode only what a finger moved itself is laid over it. */
export function laidOver(status) {
  if (status === null) return null;
  const spinner = spinning();
  return [...wishes.values()].filter((one) => !spinner || one.always).reduce((shown, one) => one.show(shown), status);
}

/** Ends every wish that ``status``, read since ``begun``, agrees with. A read begun before the answer proves nothing. */
export function settle(status, begun) {
  for (const one of [...wishes.values()]) {
    if (one.answeredAt !== null && one.answeredAt < begun && one.agrees(status)) end(one);
  }
}

/** Whether the house has answered something its status does not show yet. */
export const stillWaiting = () => [...wishes.values()].some((one) => one.answeredAt !== null);

function runOut(one, wait) {
  clearTimeout(one.timer);
  if (one.patience.length > wait) one.timer = setTimeout(() => timeIsUp(one, wait), one.patience[wait]);
}

// The house may have done it since the last look, so it is asked once more before anything is taken
// back. Wishes that run out together (every speaker at once) share that read and one notice.
async function timeIsUp(one, wait) {
  due.add({ one, wait });
  lastRead ??= house.read().finally(() => (lastRead = null));
  await lastRead;
  if (due.size === 0) return;
  const failed = [];
  for (const { one, wait } of due) {
    if (!isOpen(one) || one.answeredAt === null || one.holds > 0) continue; // over, asked again meanwhile, or held
    const near = one.near(house.said());
    if (!near && one.patience.length > wait + 1) {
      runOut(one, wait + 1);
      continue;
    }
    end(one);
    if (!near && one.name !== null) failed.push(one.name);
  }
  due = new Set();
  house.paint();
  if (failed.length > 0) say(t("wish.undone", { name: failed.join(", ") }));
}

// ---- a speaker switched on or off, into multiroom, or alone ----

// WAKE_WINDOW_S (domain/membership.py): for so long the service still counts a speaker's switching on
// as the reason to take it into the zone. One that is not in by then is not coming.
const SPEAKER_WAIT_MS = 20000;

export const speakerKey = (id) => `speaker/${id}`;

const isIn = (one) => one.power === "on" && one.state === "in_multiroom";

// ``on`` is into multiroom too: that is where a speaker switched on goes.
const WANTS = {
  on: { fields: () => ({ power: "on", state: "in_multiroom" }), agrees: isIn },
  alone: { fields: () => ({ power: "on", state: "on_its_own" }), agrees: (one) => one.power === "on" && one.state === "on_its_own" },
  // A speaker taken out of multiroom stays on_its_own while it sleeps, so off asks only that it is out of the zone.
  off: {
    fields: (one) => ({ power: "standby", volume: null, state: one.state === "in_multiroom" ? "not_in_multiroom" : one.state }),
    agrees: (one) => one.power !== "on" && one.state !== "in_multiroom",
  },
};

/** The wish that ``speaker`` be ``want``: "on", "off" or "alone"; null while the same one is open. */
export function speakerWish(speaker, want, by) {
  const key = speakerKey(speaker.id);
  if (openWish(key)?.want === want) return null;
  const { fields, agrees } = WANTS[want];
  const show = (status) => {
    const speakers = status.speakers.map((one) => (one.id === speaker.id ? { ...one, ...fields(one) } : one));
    const nobody = !speakers.some((one) => one.state === "in_multiroom");
    // Switching a speaker on switches the house on as well.
    return { ...status, speakers, ...(want === "on" ? { house_on: true } : {}), ...(nobody ? { volume: null } : {}) };
  };
  return wish(key, {
    want,
    by,
    show,
    agrees: (status) => status.speakers.filter((one) => one.id === speaker.id).every(agrees),
    patience: [SPEAKER_WAIT_MS],
    name: speaker.name,
  });
}
