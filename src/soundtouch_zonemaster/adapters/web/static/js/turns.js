// A volume turned by - and + or by the slider, the house's or one speaker's: the number a person
// sees while the steps are on their way. Quick presses add up in it, and it ends at what the house
// reports, which may be less: each speaker stops at its own end of the scale.
import { api } from "./api.js";
import { houseSaid, lastStatus, lookAgain } from "./house.js";
import { t } from "./i18n.js";
import { spinning } from "./pressmode.js";
import { sayFailure } from "./toast.js";
import { asking, drop, granted, openWish, wish } from "./wishes.js";

// The speakers report a new level within some 2.5 s. One that has not moved at all by then may still
// be waiting for its box: the service gives that 8 s (SPEAKER_HTTP_TIMEOUT_S).
const LEVEL_WAIT_MS = [3000, 5000];
const REPORTED_BY_MS = [600, 2500]; // the status reads after a press: the slowest speaker says it a little later

export const HOUSE_VOLUME = "volume";
export const volumeKey = (id) => `volume/${id}`;

const within = (level) => Math.max(0, Math.min(100, level));

const levelsIn = (status) => new Map(status.speakers.filter((one) => one.state === "in_multiroom").map((one) => [one.id, one.volume ?? null]));

// The speakers a step of the house's moves now: those the house has in multiroom. One the page shows
// there that is still on its way takes the step when it joins, and one being switched off shows no level.
function roomsOf(status) {
  const there = levelsIn(houseSaid());
  return [...levelsIn(status)].filter(([id, level]) => level !== null && there.has(id)).map(([id]) => speakerLevel({ id, name: null }));
}

/**
 * The house's volume as ``turn`` takes it. ``parts`` are the levels it is the rounded mean of, and
 * ``rooms`` the speakers that move with it, each from its own level.
 */
export const houseLevel = () => ({
  key: HOUSE_VOLUME,
  parts: levelsIn,
  rooms: roomsOf,
  name: t("main.houseVolume"),
  of: (status) => status.volume ?? null,
  shown: (status, volume) => ({ ...status, volume }),
  send: (step) => api.volume(step),
});

/** One speaker's volume as ``turn`` takes it. */
export const speakerLevel = ({ id, name }) => ({
  key: volumeKey(id),
  name,
  of: (status) => status.speakers.find((one) => one.id === id)?.volume ?? null,
  shown: (status, volume) => ({ ...status, speakers: status.speakers.map((one) => (one.id === id ? { ...one, volume } : one)) }),
  send: (step) => api.speakerVolume(id, step),
});

/** Whether the button ``by`` is busy: in the spinner's mode, or while there is no number that could move. */
export function turning(key, by) {
  const one = openWish(key);
  return one !== null && one.by === by && (spinning() || one.from === null);
}

/** One press of - (-1) or + (1) at ``level``, by the step the house is set to. */
export async function pressVolume(level, direction) {
  const status = lastStatus();
  if (!status) return sayFailure(null); // no answer from the house yet, so its step is not known
  try {
    await turn(level, status, direction * status.volume_step, { by: direction });
  } catch (error) {
    sayFailure(error);
  }
  lookAgain(...REPORTED_BY_MS);
}

/** One step of the slider's; it stays where the finger left it in the spinner's mode too. */
export const slideVolume = (level, step) => turn(level, lastStatus(), step, { slid: true });

// Asks for one step from the level ``status`` shows and throws when the house refuses it; that step is
// then taken off the number again. ``by`` is the button pressed. The house's step is one of each
// speaker's too, so it adds up with the presses on that speaker; the spinner's mode shows none of it.
async function turn(level, status, step, { by = null, slid = false }) {
  const levelOf = (one) => openWish(one.key) ?? levelWish(one, one.of(status));
  const rooms = spinning() ? [] : (level.rooms?.(status) ?? []).map(levelOf);
  const pressed = levelOf(level);
  pressed.name = level.name; // a step of the house's opened it without one
  pressed.by = by;
  pressed.always ||= slid;
  const moved = [pressed, ...rooms];
  for (const one of moved) {
    one.pressed();
    one.steps.push(step);
    one.waiting += 1;
    asking(one);
  }
  try {
    await level.send(step);
  } catch (error) {
    for (const one of moved) one.steps.splice(one.steps.indexOf(step), 1);
    throw error;
  } finally {
    for (const one of moved) answered(one);
  }
}

function answered(one) {
  one.waiting -= 1;
  if (one.steps.length === 0) drop(one);
  else if (one.waiting === 0) granted(one);
  else asking(one);
}

function levelWish({ key, name, of, shown, parts = () => new Map() }, from) {
  const steps = [];
  const before = new Map();
  const aimedAt = (start) => steps.reduce((level, step) => within(level + step), start);
  const target = () => aimedAt(from);
  // One quiet room of several hardly moves their mean, and rounded it may not move at all, while one
  // that joins or leaves does move it. So a press is proved at the speakers that were in multiroom
  // when it was made and still are: [level then, level now] of each. One that joined between two
  // presses counts from the later one.
  const pressedNow = () => {
    for (const [id, level] of parts(houseSaid())) if ((before.get(id) ?? null) === null) before.set(id, level);
  };
  const rooms = (status) => [...parts(status)].filter(([id, level]) => level !== null && (before.get(id) ?? null) !== null).map(([id, level]) => [before.get(id), level]);
  // Also when none of them can go further, and when there is none to prove it.
  const proved = (status) => rooms(status).some(([then, level]) => level !== then) || rooms(status).every(([then]) => aimedAt(then) === then);
  return wish(key, {
    from,
    steps,
    waiting: 0,
    pressed: pressedNow,
    name,
    patience: LEVEL_WAIT_MS,
    // A speaker switched off meanwhile has no level to show.
    show: (status) => (from === null || of(status) === null ? status : shown(status, target())),
    agrees: (status) => of(status) === null || (of(status) === target() && proved(status)),
    near: (status) => (rooms(status).length === 0 ? of(status) !== from : proved(status)),
  });
}
