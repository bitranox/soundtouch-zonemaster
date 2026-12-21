// What the page knows about the house between requests: the last status and who on the page follows
// it, the shelf tiles, and the favourite stations as a Set of "station/kind/key" texts that every
// heart on the screen reads.
import { api } from "./api.js";
import { countryName } from "./i18n.js";

// How long an answered pause, or a play that ended one, stands in for a status that does not agree
// with it yet: the house's speakers follow its answer a moment later.
const ANSWER_STANDS_MS = 5000;

let status = null; // as the house last said it
let answered = null; // {fields, timer}: what the house answered, until a status agrees with it
let shelves = null;
const favourites = new Set();
const starring = new Set(); // the keys of the stars and unstars the house has not answered yet
const followers = new Set(); // each {node, paint}, until its node has left the page
let refresh = async () => {}; // reads the status and says when that fails; given once, by main.js
let looks = []; // the timers of the status reads still to come

export function favouriteKey(station, shelf) {
  return `${station}/${shelf.kind}/${shelf.key}`;
}

// What the page shows and its buttons act on: the last status, with what the house answered since.
// Without that, Play tapped right after Pause would still be the button that pauses the house.
export function lastStatus() {
  return status && answered ? { ...status, ...answered.fields } : status;
}

export async function loadStatus() {
  status = await api.status();
  if (answered && agrees(status, answered.fields)) stopStandingIn();
  repaint();
  return lastStatus();
}

// A status that does not name a field says it is false: an older house sends no ``paused``.
function agrees(said, fields) {
  return Object.entries(fields).every(([name, value]) => Boolean(said[name]) === value);
}

/** The house has answered ``fields`` (``{paused: true}``, ``{house_on: true}``); every button acts on them from here. */
export function houseAnswered(fields) {
  stopStandingIn();
  const timer = setTimeout(async () => {
    answered = null;
    await refresh();
    repaint(); // also when the house did not answer: what it said last is all the page has
  }, ANSWER_STANDS_MS);
  answered = { fields, timer };
  repaint();
}

function stopStandingIn() {
  clearTimeout(answered?.timer);
  answered = null;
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
// have followed it. A later tap's reads replace the ones an earlier tap still had to come.
export function lookAgain(...delays) {
  for (const timer of looks) clearTimeout(timer);
  looks = delays.map((ms) => setTimeout(() => refresh(), ms));
}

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

export function isFavourite(station, shelf) {
  return favourites.has(favouriteKey(station, shelf));
}

/** Whether a star or unstar of this station is still on its way to the house. */
export function beingStarred(station, shelf) {
  return starring.has(favouriteKey(station, shelf));
}

// Star the station or unstar it, and paint every heart of it when that is under way and when the
// house has answered. A second press before the answer would ask for the same thing again.
export async function toggleFavourite(station, shelf) {
  const key = favouriteKey(station, shelf);
  if (starring.has(key)) return;
  const on = !favourites.has(key);
  starring.add(key);
  repaint();
  try {
    if (on) await api.star(station, shelf.kind, shelf.key);
    else await api.unstar(station, shelf.kind, shelf.key);
    if (on) favourites.add(key);
    else favourites.delete(key);
  } finally {
    starring.delete(key);
    repaint();
  }
}
