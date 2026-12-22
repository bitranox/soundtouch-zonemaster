// The one Play button of every station and channel the page shows, what a step, a pause and the
// power button do beside it, and the words for what came of each. The house asks a library station for
// audio before it plays it, so an answer may take some seconds: a press shows as taken at once, but
// the page says "Asking ..." until it has the real result, and names nothing as playing before.
import { api } from "../api.js";
import { el, paintBusy, replace } from "../dom.js";
import { follow, houseSaid, lastStatus, loadStatus, lookAgain, zonePlays } from "../house.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";
import { endingPause, goingOn, HOUSE_WAIT_MS, isPaused, isPausing, openPause, wishPaused } from "../pausing.js";
import { spinning } from "../pressmode.js";
import { oncePerDoubleTap } from "../press.js";
import { say, sayFailure } from "../toast.js";
import { drop, granted, hold, leftAsItIs, now, ON_ITS_WAY_MS, openWish, release, speakerKey, speakerWish, spins, wish } from "../wishes.js";

const FOLLOWED_BY_MS = [1500, 4000]; // the speakers have taken a pause or a power off, then reported it

// What a press asks of the whole house: to go on, with a number or without (pausing.js holds the pause).
// A play is laid over a pause the house has answered already, so one that comes to nothing leaves it.
const PLAY = "play";

// The newest tap that asks the house for something: only its answer is said. ``asking``, which a play and
// a step have, takes their "Asking ..." down.
let newest = null;
let stepped = 0; // counts every step: what number the house is on after one is the step's answer to say
let speakerPresses = 0; // counts the presses on single speakers: after one, that the house is off is old news
let playCount = 0; // counts every play: a later one is what the house is asked for
let stopCount = 0; // counts every pause and power off: an older answer changes nothing after one

/** Whether the house is being asked for ``number``: until it answers, or with a spinner until its status says so. */
function beingAsked(number) {
  const open = openWish(PLAY);
  return Boolean(number) && open?.asking === number && (open.answeredAt === null || spinning());
}

/** Whether the buttons that pause the house turn their spinner. */
export const pausing = () => spinning() && openPause() !== null;

// The outcomes that end a pause: the house is on a number again, or a step moved inside its channel.
const ENDS_A_PAUSE = new Set(["playing", "waiting", "stepped"]);
// Those of a step that put the house on another number.
const MOVES_ON = new Set(["playing", "waiting"]);

// Those that say the house was stopped since: what an answer before them said of it is over.
const STOPS_THE_HOUSE = new Set(["stopped", "switched_off"]);

// The house on and going on, with ``asking`` the number it is asked for, if a play names one.
function goingOnWith(asking, fields) {
  const before = houseSaid()?.now.number ?? null;
  return {
    asking,
    fields,
    show: (status) => ({ ...status, ...fields, ...(asking ? { asking } : {}) }),
    // A status that does not name a field says it is false: an older house sends no ``paused``. Another
    // number than before counts as well: somebody has dialled since, and that is what plays.
    agrees: (status) => Object.entries(fields).every(([name, value]) => Boolean(status[name]) === value) && (!asking || status.now.number === asking || status.now.number !== before),
    patience: HOUSE_WAIT_MS,
    name: t("main.title"),
  };
}

const goesOn = (asking, fields) => wish(PLAY, goingOnWith(asking, fields));

// What the house has answered of itself and no status has shown yet: the open play once it is
// answered, else the one answered before it.
const answeredBefore = (open) => (open?.answeredAt === null ? open.earlier : open);

export function play(number, name) {
  if (beingAsked(number)) return;
  playCount += 1;
  const earlier = answeredBefore(openWish(PLAY));
  const wanted = wish(PLAY, { ...goingOnWith(number, { house_on: true, paused: false }), earlier });
  dial({ name, asking: t("play.asking", { name }), ask: (boundS) => api.play(number, boundS), wanted });
}

// A play that came to nothing changed nothing: what the answer before it said of the house holds
// again, unless a status has shown it meanwhile (``settle``).
function takeBack(wanted) {
  if (openWish(PLAY) !== wanted) return; // a later press has replaced it
  const { earlier } = wanted;
  if (earlier) granted(goesOn(earlier.asking, earlier.fields));
  else drop(wanted);
}

const stepKey = (steps) => `step/${steps}`;

/** Whether a step that way is still to be answered. */
export const stepping = (steps) => openWish(stepKey(steps)) !== null;

// Next (1) or previous (-1). A second tap is a second step, so its button is busy but takes presses.
// A play still being asked is overtaken by it in the house. One answered already is not said to have
// failed before the step is answered: the step may be why no status names its number.
export async function step(steps) {
  const asked = openWish(PLAY);
  if (asked?.asking && asked.answeredAt === null) takeBack(asked);
  const open = openWish(PLAY);
  hold(open);
  stepped += 1;
  const taken = wish(stepKey(steps), {});
  await dial({ name: null, asking: t("step.asking"), ask: (boundS) => api.step(steps, boundS), wanted: null });
  release(open);
  drop(taken);
}

async function dial({ name, asking, ask, wanted }) {
  const mine = { asking: say(asking, { stay: true }) };
  const playsSoFar = playCount;
  const stopsSoFar = stopCount;
  const steppedSoFar = stepped;
  newest = mine;
  let tell;
  try {
    // Only the house knows how long it may ask stations; a page that has not heard from it yet asks.
    const { play_bound_s: boundS } = lastStatus() ?? (await loadStatus());
    let paused = false;
    const answer = await endingPause(() => ask(boundS), ({ outcome }) => {
      paused = isPaused();
      return ENDS_A_PAUSE.has(outcome);
    });
    // Also for a play that a step or another play has overtaken: it did change the house.
    if (stopsSoFar === stopCount) houseAnswered(answer, wanted, { paused, overtaken: steppedSoFar !== stepped, replaced: playsSoFar !== playCount });
    tell = () => say(outcomeText(answer, name));
  } catch (error) {
    if (wanted) takeBack(wanted);
    tell = () => sayFailure(error);
  }
  if (newest !== mine) return;
  newest = null;
  tell();
  lookAgain(0, ON_ITS_WAY_MS); // a speaker taken in for the play shows in the status about then
}

// What an answer changed stands in for the status until that says it as well; a play that came to
// nothing takes its wish back. ``wanted`` is the play's wish, null for a step; ``paused`` is whether the
// page knew of a pause when the answer came, ``overtaken`` whether a step was pressed since the press,
// and ``replaced`` whether a play was: while that one is asked, this answer is what it falls back to.
// What an answer before this one said, and no status has shown yet, still holds; only its number does
// not once a step has put the house on another.
function houseAnswered(answer, wanted, { paused, overtaken, replaced }) {
  const open = openWish(PLAY);
  const before = answeredBefore(open);
  const later = replaced && open?.answeredAt === null ? open : null;
  const goes = ENDS_A_PAUSE.has(answer.outcome) && paused;
  const fields = {
    ...(answer.switched_on ? { house_on: true } : {}),
    ...(goes ? { paused: false } : {}),
  };
  // The number before this answer is old news. Once a later play is answered it is that one's that holds.
  const movedOn = MOVES_ON.has(answer.outcome) && (replaced ? later !== null : wanted === null || open === wanted);
  const playing = answer.outcome === "playing" && wanted !== null && !overtaken && !replaced ? answer.number : null;
  if (!playing && !movedOn && Object.keys(fields).length === 0) {
    if (wanted) (STOPS_THE_HOUSE.has(answer.outcome) ? drop : takeBack)(wanted);
    return;
  }
  const number = playing ?? (movedOn ? null : (before?.asking ?? null));
  const known = { ...before?.fields, ...fields };
  const holds = number !== null || Object.keys(known).length > 0;
  if (later) later.earlier = holds ? { ...goingOnWith(number, known), answeredAt: now() } : null;
  else if (holds) granted(goesOn(number, known));
  else drop(open);
}

// The page's stop: every speaker in multiroom goes quiet and keeps its place, and Play goes on from
// there. It also ends a play still being asked, whose answer would be old news. The house's switch is
// never the page's to write.
export async function pauseHouse() {
  if (isPausing()) return; // asked already
  stopCount += 1;
  drop(openWish(PLAY));
  const wanted = wishPaused();
  // A sleeping speaker switched on since ends the pause again; any other press on a speaker leaves it.
  const stands = () => openPause() === wanted && isPausing();
  await ask({ request: api.pause, wanted: [wanted], done: "pause.done", nothing: "pause.nothing", stands });
}

/** A speaker by itself was pressed (views/speakers.js): that the house is off is not said over that. */
export function speakerPressed() {
  speakerPresses += 1;
}

// The power button: every speaker in multiroom goes to standby, each keeping its level; a speaker
// playing on its own is left alone. Like a pause it ends a play still being asked. The house switches
// off the speakers that are in multiroom; one that was just pressed on is not yet, so that one is
// asked by itself, and its answer counts when the house says that nobody was in it.
export async function allOff() {
  const comingOn = (speaker) => openWish(speakerKey(speaker.id))?.want === "on";
  const shown = lastStatus()?.speakers.filter((one) => one.state === "in_multiroom" || comingOn(one)) ?? [];
  if (spinning() && shown.some(allGoingOff) && !shown.some(comingOn)) return; // asked already
  stopCount += 1;
  drop(openWish(PLAY));
  const reported = new Set(houseSaid()?.speakers.filter((one) => one.state === "in_multiroom").map((one) => one.id));
  const wanted = [];
  for (const speaker of shown) {
    const off = speakerWish(speaker, "off", "all");
    if (off && reported.has(speaker.id)) wanted.push(off);
    else if (off) off.askedAlone = ask({ request: () => api.speakerPower(speaker.id, false), wanted: [off] });
  }
  // With nobody left to switch off the house changes nothing, but its pause is over all the same.
  const request = () => goingOn(api.allOff, (answer) => answer.changed || wanted.length === 0);
  const pressesSoFar = speakerPresses;
  await ask({ request, wanted, done: "off.done", nothing: "off.nothing", stands: () => speakerPresses === pressesSoFar, beside: ownOffs() });
}

// The speakers' own "off"s still to be answered, an earlier press of the power button's too. One that a
// later press on its speaker has replaced says nothing of that speaker any more, so it is not among them.
function ownOffs() {
  const open = (lastStatus()?.speakers ?? []).map((one) => openWish(speakerKey(one.id)));
  return open.filter((one) => one?.askedAlone && one.answeredAt === null).map((one) => one.askedAlone);
}

const allGoingOff = (speaker) => spins(speakerKey(speaker.id), "all");

/** Whether the house's power button turns its spinner: while a speaker it switches off is not off yet. */
export const housePowerSpins = (status) => Boolean(status?.speakers.some(allGoingOff));

// Asks the house and settles what was wished: a refusal, and an answer that nothing was changed, take
// it back. Of two taps only the newest one's answer is said; without words of its own, only a refusal,
// and no answer once a later press has made it old news (``stands``), but always the house's own refusal:
// its speakers show as on again. A press with words ends what is still being asked, so that one's
// "Asking ..." goes with the press: the answer that would replace it may never be said. Without words,
// ``wanted`` is one speaker's and is settled as a press on that speaker is. ``beside`` are such askings
// that are still out: what one of them changed counts, and one refused says so itself, before the house's
// answer or after it, but not over a later play still being asked. So the answer is said only once all of
// them are in, and not at all over a refusal: that speaker may still come on.
// Gives what the house changed, null for a refusal.
async function ask({ request, wanted, done = null, nothing = null, stands = () => true, beside = [] }) {
  const mine = {};
  if (done) {
    newest?.asking?.();
    newest = mine;
  }
  let tell = () => {};
  let outcome = null;
  try {
    const answer = await request();
    const { changed } = answer;
    const news = stands();
    for (const one of wanted) (changed ? granted : done ? drop : leftAsItIs)(one);
    outcome = changed;
    if (done && news) tell = () => say(t(changed ? done : nothing));
  } catch (error) {
    const stood = wanted.filter((one) => drop(one)).length > 0;
    if (done || (stood && !newest?.asking)) tell = () => sayFailure(error);
  }
  if (outcome !== null && beside.length > 0) {
    lookAgain(...FOLLOWED_BY_MS); // the speakers follow the house's answer, whatever is still out beside it
    const others = await Promise.all(beside);
    if (others.includes(null)) tell = () => {};
    else if (others.includes(true)) tell = () => say(t(done));
    if (!stands()) tell = () => {}; // pressed while they were out
  }
  if (!done || newest === mine) tell();
  lookAgain(...FOLLOWED_BY_MS);
  return outcome;
}

// Why nobody hears a number the house is on, by the answer's ``waiting_for``: each names what helps.
// While another program holds a port the zone needs, nothing done to a speaker does.
const WAITING_WORDS = { no_speaker: "play.waiting", not_in_multiroom: "play.waitingMultiroom", zone_port_held: "play.waitingPort" };

// What a person reads for each outcome; ``tapped`` is the station tapped, for an answer naming none,
// and null for a step, which names none before it has found one.
function outcomeText(answer, tapped) {
  const name = answer.name ?? tapped;
  const texts = {
    playing: () => t(answer.instead ? "play.instead" : "play.playing", { name }),
    waiting: () => t(WAITING_WORDS[answer.waiting_for] ?? "play.waiting", { name }), // nobody hears it yet
    no_audio: () => t("play.noAudio", { name }),
    overtaken: () => t("play.overtaken"),
    switched_off: () => t(tapped === null ? "step.houseOff" : "play.switchedOff"),
    stopped: () => t("play.stopped"),
    still_asking: () => (name === null ? t("step.stillAsking") : t("play.stillAsking", { name })),
    stepped: () => t("step.stepped", { name }),
    nowhere: () => t("step.nowhere"),
    nobody: () => t("step.nobody"),
    not_ready: () => t("step.notReady"),
  };
  return [answer.switched_on ? t("play.switchedOn") : null, texts[answer.outcome]()].filter(Boolean).join(" ");
}

// A station row that a tap anywhere plays or pauses, as its play button does; a tap on the play
// button itself, or on ``keep`` (the heart), is theirs alone. A row whose button cannot play stays
// as it is.
export function pressesItsPlay(row, play, keep = null) {
  if (play.disabled) return;
  row.classList.add("is-pressable");
  row.addEventListener("click", (event) => {
    if (play.contains(event.target) || keep?.contains(event.target)) return;
    play.click();
  });
}

/**
 * Whether the station a row stands for plays, as the page shows it: while the house is asked for a
 * number, that one's row does and no other.
 */
export function rowPlays(status, number, plays) {
  return zonePlays(status) && (status.asking ? status.asking === number : plays(status.now));
}

// ``plays(now)`` says whether what the house is on is this row's station; ``number`` is the one to
// ask for, null for a station that left the library, which nothing can play. While its station
// plays, the button pauses the house.
export function playButton({ number, name, plays }) {
  let playing = false;
  const button = el(
    "button",
    {
      type: "button",
      class: "play",
      disabled: number === null,
      onclick: oncePerDoubleTap(() => (playing ? pauseHouse() : play(number, name))),
    },
    icon("play"),
  );
  follow(button, (status) => {
    const before = playing;
    playing = rowPlays(status, number, plays);
    if (playing !== before) replace(button, icon(playing ? "pause" : "play")); // never under a finger for nothing
    const asking = beingAsked(number);
    button.setAttribute("aria-label", t(playing ? (asking ? "play.asking" : "play.stop") : "play.label", { name }));
    paintBusy(button, asking || (playing && pausing()));
  });
  return button;
}

// The main button: it pauses the house while something plays and plays the selected number while
// nothing does, a paused house going on from its place. With no number chosen yet it asks nothing.
export function playStopButton() {
  let now = null;
  let playing = false;
  const button = el(
    "button",
    {
      type: "button",
      class: "play-stop",
      "aria-label": t("main.playStop"),
      onclick: oncePerDoubleTap(() => {
        if (playing) pauseHouse();
        else if (now?.number) play(now.number, now.name ?? now.number);
        else say(t("play.nothingChosen"));
      }),
    },
    icon("pause"),
    icon("play"),
  );
  follow(button, (status) => {
    now = status?.now ?? null;
    playing = zonePlays(status);
    paintBusy(button, beingAsked(now?.number) || (playing && pausing()));
  });
  return button;
}
