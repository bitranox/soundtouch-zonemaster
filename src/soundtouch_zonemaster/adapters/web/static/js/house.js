// What the page knows about the house between requests: the last status and who on the page follows
// it, the shelf tiles, and the favourite stations as a Set of "station/kind/key" texts that every
// heart on the screen reads.
import { api } from "./api.js";
import { countryName } from "./i18n.js";
import { spinning } from "./pressmode.js";
import { drop, laidOver, now, openWish, settle, spins, stillWaiting, wireWishes, wish } from "./wishes.js";

const KEEP_LOOKING_MS = 2500; // between two reads while something answered is not in the status yet

let status = null; // as the house last said it
let shown = 0; // the moment the read of ``status`` began
let shelves = null;
const favourites = new Set();
const followers = new Set(); // each {node, paint}, until its node has left the page
let refresh = async () => null; // reads the status, says when that fails and gives the error, else null; given once, by main.js
let looks = []; // the timers of the status reads still to come

export function favouriteKey(station, shelf) {
  return `${station}/${shelf.kind}/${shelf.key}`;
}

// What the page shows and its buttons act on: the last status with every open wish laid over it
// (wishes.js). Without that, Play tapped right after Pause would still be the button that pauses.
export function lastStatus() {
  return laidOver(status);
}

/** The last status as the house said it, without anybody's wishes. */
export const houseSaid = () => status;

// Reads may come back in another order than they were begun: one older than the status shown is dropped.
export async function loadStatus() {
  const begun = now();
  const said = await api.status();
  if (begun > shown) {
    shown = begun;
    status = said;
    settle(said, begun);
    repaint();
  }
  return lastStatus();
}

/** Whether the zone is audible: the house is on, not paused, and at least one box is in multiroom.
 * A box on its own plays its own channel, never the zone's, so it does not count. Nothing plays
 * before the first status was read. */
export function zonePlays(status) {
  return Boolean(status?.house_on) && !status.paused && status.speakers.some((one) => one.state === "in_multiroom");
}

// Paint ``node`` from the last status now, and again after every status read while it is on the
// page: what a row or a button shows and does depends on what plays, and that changes under it.
export function follow(node, paint) {
  paint(lastStatus());
  followers.add({ node, paint });
}

export function repaint() {
  const seen = lastStatus();
  for (const follower of followers) {
    if (follower.node.isConnected) follower.paint(seen);
    else followers.delete(follower);
  }
}

export function wireRefresh(read) {
  refresh = read;
}

// Read the status again after each of ``delays`` (ms): the house answers a tap before its speakers
// have followed it. A later tap's reads replace the ones an earlier tap still had to come, so after
// the last one the page goes on looking while the house has not reported something it answered.
export function lookAgain(...delays) {
  for (const timer of looks) clearTimeout(timer);
  looks = delays.map((ms) => {
    const timer = setTimeout(async () => {
      looks = looks.filter((one) => one !== timer);
      await refresh();
      if (looks.length === 0 && stillWaiting()) lookAgain(KEEP_LOOKING_MS);
    }, ms);
    return timer;
  });
}

wireWishes({ read: () => refresh(), paint: repaint });

export async function loadShelves() {
  shelves = await api.shelves();
  return shelves;
}

export async function knownShelves() {
  return shelves ?? loadShelves();
}

// A shelf's name as the page shows it: a style by its tile's name, a country by its own language's
// name for the code; "" while the tiles are not known yet.
export function shelfName(shelf) {
  if (!shelf || !shelves) return "";
  const list = shelf.kind === "style" ? shelves.styles : shelves.countries;
  const tile = list.find((one) => one.key === shelf.key);
  if (!tile) return "";
  return shelf.kind === "style" ? tile.name : countryName(tile.code);
}

export function styleName(key) {
  return shelfName({ kind: "style", key });
}

// The short numbers a shelf's top six answer to: shelf 211 is dialled 2111 to 2116.
export function topSix(number) {
  return { first: `${number}1`, last: `${number}6` };
}

export async function loadFavourites() {
  const body = await api.favourites();
  favourites.clear();
  for (const row of body.favourites) favourites.add(favouriteKey(row.station, row.shelf));
  repaint();
  return body.favourites;
}

const starKey = (station, shelf) => `star/${favouriteKey(station, shelf)}`;

/** Whether the station's heart shows filled: as the house keeps it, or as the last press wants it. */
export function isFavourite(station, shelf) {
  const wanted = spinning() ? null : openWish(starKey(station, shelf));
  return wanted ? wanted.on : favourites.has(favouriteKey(station, shelf));
}

/** Whether the station's heart turns its spinner. */
export const beingStarred = (station, shelf) => spins(starKey(station, shelf));

// Star the station or unstar it, and paint every heart of it. The house is asked for one thing after
// the other: a press while it is still asked only changes what is wanted, and the last one wins.
export async function toggleFavourite(station, shelf) {
  const key = starKey(station, shelf);
  const open = openWish(key);
  if (open) {
    if (!spinning()) open.on = !open.on;
    repaint();
    return;
  }
  const kept = favouriteKey(station, shelf);
  const wanted = wish(key, { on: !favourites.has(kept) });
  try {
    while (wanted.on !== favourites.has(kept)) await keepFavourite(station, shelf, wanted);
  } finally {
    drop(wanted);
  }
}

async function keepFavourite(station, shelf, wanted) {
  const { on } = wanted;
  const kept = favouriteKey(station, shelf);
  try {
    if (on) await api.star(station, shelf.kind, shelf.key);
    else await api.unstar(station, shelf.kind, shelf.key);
  } catch (error) {
    if (wanted.on !== on) return; // taken back by a press meanwhile: what failed is not wanted any more
    throw error;
  }
  if (on) favourites.add(kept);
  else favourites.delete(kept);
}
