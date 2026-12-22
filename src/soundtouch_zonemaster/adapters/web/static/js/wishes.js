// What a person asked for and the house has not reported yet: the one place that holds it. The views
// read it through lastStatus() (house.js), which lays the open wishes over what the house said, so a
// tile, a card and the summary can never tell different stories. A wish ends when a status agrees
// with it, when its request fails, when a later press replaces it, or when its time runs out.
import { t } from "./i18n.js";
import { spinning } from "./pressmode.js";
import { say, sayFailure } from "./toast.js";

const wishes = new Map(); // key -> wish, in the order of the presses: a later one is laid over an earlier one
let moment = 0; // counts status reads begun and answers taken, to tell which of two came first
let house = { read: async () => null, paint: () => {} }; // given once, by house.js; ``read`` gives why it failed, or null
let looking = false; // whether the house is being asked for wishes whose time has run out

export function wireWishes(given) {
  house = given;
}

/** The place in time of something that happens now, for ``settle``. */
export const now = () => (moment += 1);

/**
 * Opens the wish ``key``, in place of an earlier one. ``show(status)`` is the status with it granted
 * and ``agrees(status)`` whether the house reports it so; ``near(status)`` whether what it reports
 * will do once the time is up. ``earlier`` is an answered wish this one has replaced and falls back to;
 * a status that agrees with it ends that too. ``patience`` holds the waits (ms) counted from the house's answer:
 * after each the status is read once more. ``name`` is who it is about, for the notice when nothing
 * came of it; null for a wish that then simply ends. ``by`` names the button. While the wish with the
 * key ``behind`` is open the time does not run: the house does that one first.
 */
export function wish(key, { show = (status) => status, agrees = () => true, near = () => false, coming = () => false, patience = [], name = null, by = null, behind = null, always = false, earlier = null, ...more }) {
  end(wishes.get(key));
  const made = { key, show, agrees, near, coming, patience, name, by, behind, always, earlier, unchanged: false, answeredAt: null, dueSince: null, waited: 0, timer: null, holds: 0, ...more };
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
  stopTheClock(one);
  house.paint();
}

/** The house has taken the wish: from here on its next status may end it, and its time runs. */
export function granted(one) {
  if (!isOpen(one)) return;
  one.answeredAt = now();
  runOut(one, 0);
  house.paint();
}

/**
 * The house has answered that it changed nothing. Its next status decides: the wish ends there, met or
 * not, unless what that reports is the way to it (``coming``): then a press before this one, on another
 * page or at the speaker, is still being carried out, and the control does not go back and forth.
 */
export function leftAsItIs(one) {
  if (!isOpen(one)) return;
  one.unchanged = true;
  one.patience = [ON_ITS_WAY_MS];
  granted(one);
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
  stopTheClock(one);
  wishes.delete(one.key);
  for (const other of wishes.values()) if (other.behind === one.key && other.answeredAt !== null && other.holds === 0) runOut(other, 0);
}

/** The status as the page shows it; in the spinner's mode only what a finger moved itself is laid over it. */
export function laidOver(status) {
  if (status === null) return null;
  const spinner = spinning();
  return [...wishes.values()].filter((one) => !spinner || one.always).reduce((shown, one) => one.show(shown), status);
}

/**
 * Ends every wish that ``status``, read since ``begun``, agrees with, and judges those whose time is
 * up: one it does not agree with is taken back and said, all of them in one notice. A read begun
 * before the answer proves nothing, and one begun before the time was up judges nothing.
 */
export function settle(status, begun) {
  const failed = [];
  for (const one of [...wishes.values()]) {
    if (one.earlier && one.earlier.answeredAt < begun && one.earlier.agrees(status)) one.earlier = null;
    if (one.answeredAt === null || one.answeredAt >= begun) continue;
    if (one.agrees(status)) end(one);
    else if (one.unchanged && !one.coming(status)) {
      end(one);
      failed.push(one);
    } else if (one.dueSince !== null && one.dueSince < begun && one.holds === 0 && !waitsOn(one, status)) failed.push(one);
  }
  const names = (unchanged) => failed.filter((one) => one.unchanged === unchanged && one.name !== null).map((one) => one.name).join(", ");
  // Nothing went wrong when the house had nothing to do, so that is what the page says then.
  const notices = [["wish.unchanged", names(true)], ["wish.undone", names(false)]].filter(([, name]) => name !== "");
  if (notices.length > 0) say(notices.map(([key, name]) => t(key, { name })).join(" "));
}

// A wish whose time is up and that ``status`` does not agree with: false when it has failed. One that
// came near enough ends without a word, and one with a wait left has that before it is judged again.
function waitsOn(one, status) {
  const near = one.near(status);
  if (!near && one.patience.length > one.waited + 1) {
    runOut(one, one.waited + 1);
    return true;
  }
  end(one);
  return near;
}

/** Whether the house has answered something its status does not show yet. */
export const stillWaiting = () => [...wishes.values()].some((one) => one.answeredAt !== null);

function stopTheClock(one) {
  clearTimeout(one.timer);
  one.dueSince = null;
}

function runOut(one, wait) {
  stopTheClock(one);
  one.waited = wait;
  if (wishes.has(one.behind)) return; // its end starts the clock
  if (one.patience.length > wait) one.timer = setTimeout(() => timeIsUp(one), one.patience[wait]);
}

// The house may have done it since the last look, so it is asked once more before anything is taken
// back: ``settle`` judges by what that read says. Wishes that run out together (every speaker at
// once) share it, and one whose time is up while it is out gets the next. When the house cannot be
// asked nobody knows what came of the wish: it stands, the page says why it can tell no more, and
// the first read that succeeds judges it.
async function timeIsUp(one) {
  one.dueSince = now();
  if (looking) return;
  looking = true;
  try {
    await new Promise((resolve) => setTimeout(resolve, 0)); // the timers of the same moment fire first
    let since = 0;
    while (someDue((dueSince) => dueSince > since)) {
      since = now();
      const failure = await house.read();
      if (failure && someDue((dueSince) => dueSince < since)) sayFailure(failure);
    }
  } finally {
    looking = false;
  }
}

const someDue = (when) => [...wishes.values()].some((one) => one.dueSince !== null && one.holds === 0 && when(one.dueSince));

// ---- a speaker switched on or off, into multiroom, or alone ----

// WAKE_WINDOW_S (domain/membership.py): for so long the service still counts a speaker's switching on
// as the reason to take it into the zone. One that is not in by then is not coming.
const SPEAKER_WAIT_MS = 20000;
/**
 * A speaker on its way in or out when the house was asked shows as there within about this time. One
 * that plays its own source looks the same in the status, so it is taken for that no longer.
 */
export const ON_ITS_WAY_MS = 3000;

export const speakerKey = (id) => `speaker/${id}`;

const isIn = (one) => one.power === "on" && one.state === "in_multiroom";

// ``on`` is into multiroom too: that is where a speaker switched on goes.
// ``coming`` is what a speaker reports that the house is still taking there.
const WANTS = {
  on: { fields: () => ({ power: "on", state: "in_multiroom" }), agrees: isIn, coming: (one) => one.power === "on" && one.state === "not_in_multiroom" },
  alone: { fields: () => ({ power: "on", state: "on_its_own" }), agrees: (one) => one.power === "on" && one.state === "on_its_own", coming: isIn },
  // A speaker taken out of multiroom stays on_its_own while it sleeps, so off asks only that it is out of the zone.
  off: {
    fields: (one) => ({ power: "standby", volume: null, state: one.state === "in_multiroom" ? "not_in_multiroom" : one.state }),
    agrees: (one) => one.power !== "on" && one.state !== "in_multiroom",
    coming: (one) => one.power !== "on",
  },
};

/** The wish that ``speaker`` be ``want``: "on", "off" or "alone"; null while the same one is open. */
export function speakerWish(speaker, want, by) {
  const key = speakerKey(speaker.id);
  if (openWish(key)?.want === want) return null;
  const { fields, agrees, coming } = WANTS[want];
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
    coming: (status) => status.speakers.some((one) => one.id === speaker.id && coming(one)),
    patience: [SPEAKER_WAIT_MS],
    name: speaker.name,
  });
}
