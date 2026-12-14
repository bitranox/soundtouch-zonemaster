// What the page knows about the house between requests: the last status, the shelf tiles, and the
// favourite stations as a Set of "station/kind/key" texts that every heart on the screen reads.
import { api } from "./api.js";
import { countryName } from "./i18n.js";

let status = null;
let shelves = null;
const favourites = new Set();

export function favouriteKey(station, shelf) {
  return `${station}/${shelf.kind}/${shelf.key}`;
}

export function lastStatus() {
  return status;
}

export async function loadStatus() {
  status = await api.status();
  return status;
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
