// What the page knows about the house between requests: the last status and who on the page follows
// it, the shelf tiles, and the favourite stations as a Set of "station/kind/key" texts that every
// heart on the screen reads.
import { api } from "./api.js";
import { countryName } from "./i18n.js";

let status = null;
let shelves = null;
const favourites = new Set();
const followers = new Set(); // each {node, paint}, until its node has left the page
let refresh = async () => {}; // reads the status and paints the page; given once, by main.js
let looks = []; // the timers of the status reads still to come

export function favouriteKey(station, shelf) {
  return `${station}/${shelf.kind}/${shelf.key}`;
}

export function lastStatus() {
  return status;
}

export async function loadStatus() {
  status = await api.status();
  repaint();
  return status;
}

/** Whether the zone is audible: the house is on and at least one box is in multiroom. A box on its
 * own plays its own channel, never the zone's, so it does not count. Nothing plays before the first
 * status was read. */
export function zonePlays(status) {
  return Boolean(status?.house_on) && status.speakers.some((one) => one.state === "in_multiroom");
}

// Paint ``node`` from the last status now, and again after every status read while it is on the
// page: what a row or a button shows and does depends on what plays, and that changes under it.
export function follow(node, paint) {
  paint(status);
  followers.add({ node, paint });
}

export function repaint() {
  for (const follower of followers) {
    if (follower.node.isConnected) follower.paint(status);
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
  return body.favourites;
}

export function isFavourite(station, shelf) {
  return favourites.has(favouriteKey(station, shelf));
}

export async function setFavourite(station, shelf, on) {
  if (on) await api.star(station, shelf.kind, shelf.key);
  else await api.unstar(station, shelf.kind, shelf.key);
  if (on) favourites.add(favouriteKey(station, shelf));
  else favourites.delete(favouriteKey(station, shelf));
}
