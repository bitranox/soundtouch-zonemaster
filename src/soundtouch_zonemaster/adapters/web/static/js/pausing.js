// A pause the house was asked for, and the presses that end one: power off, a sleeping speaker switched
// on, a play and a step. Such a press ends the pause for the whole house, but only once the house has
// taken it: refused, the pause stands. A pause pressed after it is the later wish and is left alone.
import { houseSaid } from "./house.js";
import { t } from "./i18n.js";
import { drop, dropAll, granted, hold, openWish, release, wish } from "./wishes.js";

export const HOUSE_WAIT_MS = [5000]; // the house's own state follows its answer a moment later

const PAUSE = "pause";
const GOES_ON = "goes on/";

let presses = 0; // gives every press that goes on a wish of its own: one refused takes back no other's

/** The pause asked for and not reported yet, or null. */
export const openPause = () => openWish(PAUSE);

/** Whether the page knows of a pause: the house reports it, or it is asked for. */
export const isPaused = () => Boolean(houseSaid()?.paused) || openPause() !== null;

/** Whether a pause is asked for and nothing pressed since may end it. */
export const isPausing = () => openPause()?.holds === 0;

export function wishPaused() {
  dropAll(GOES_ON);
  return wish(PAUSE, {
    show: (status) => ({ ...status, paused: true }),
    agrees: (status) => Boolean(status.paused),
    patience: HOUSE_WAIT_MS,
    name: t("main.title"),
  });
}

/**
 * Sends ``request``, a press that ends a pause if ``ends(answer)``. Until it is answered the pause
 * before it is not said to have failed: the press may be why no status shows it.
 */
export async function endingPause(request, ends) {
  const before = openPause();
  hold(before);
  let over = false;
  try {
    const answer = await request();
    over = ends(answer);
    return answer;
  } finally {
    if (over) drop(before);
    else release(before);
  }
}

/**
 * The same for a press whose answer says no more than that: a paused house shows as going on from the
 * press on. No notice when it does not: a pause from elsewhere may have come meanwhile. ``behind`` is
 * the key of the wish the house carries out before it ends the pause, if there is one.
 */
export async function goingOn(request, ends, behind = null) {
  if (!isPaused()) return request();
  presses += 1;
  const on = wish(`${GOES_ON}${presses}`, {
    show: (status) => ({ ...status, paused: false }),
    agrees: (status) => !status.paused,
    patience: HOUSE_WAIT_MS,
    behind,
  });
  let over = false;
  try {
    return await endingPause(request, (answer) => (over = ends(answer)));
  } finally {
    (over ? granted : drop)(on);
  }
}
