// Browse: the search field, the phone card, your own lists, and the shelf tiles by country and genre.
import { api } from "../api.js";
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { countryName, plural, t } from "../i18n.js";
import { header, mount, sayError, statusLine } from "../chrome.js";
import { go } from "../router.js";
import { lastStatus, loadFavourites, loadShelves } from "../house.js";
import { soon } from "./overlay.js";
import { searchField } from "./search.js";

export async function renderBrowse() {
  const view = mount("browse");
  const mine = el("div", { class: "tile-grid three" });
  const countries = el("div", { class: "tile-grid two" });
  const genres = el("div", { class: "tile-grid three genre-grid" });
  const genreCount = el("span", { class: "muted small" });
  const line = statusLine();
  add(view.root, 
    header(t("browse.title")),
    searchField("", (q) => go(`#/search?q=${encodeURIComponent(q)}`)),
    soon({ class: "phone-card" }, el("span", { class: "phone-icon" }, icon("phone")), el("span", { class: "phone-text" }, el("span", { class: "phone-title" }, t("browse.phone")), el("span", { class: "muted small" }, t("browse.phoneSub"))), icon("forward")),
    section(t("browse.yours"), null, mine),
    section(t("browse.byCountry"), null, countries),
    section(t("browse.byGenre"), genreCount, genres),
    line,
  );
  const [shelves, channels, favourites] = await Promise.allSettled([loadShelves(), api.channels(), loadFavourites()]);
  if (!view.alive()) return;
  replace(mine, yourTiles(channels, favourites));
  if (shelves.status === "rejected") return sayError(line, shelves.reason);
  replace(countries, shelves.value.countries.map(countryTile));
  replace(genres, shelves.value.styles.map(genreTile));
  genreCount.textContent = plural("browse.genreCount", shelves.value.styles.length);
  for (const failed of [channels, favourites]) if (failed.status === "rejected") sayError(line, failed.reason);
}

function section(title, aside, body) {
  return el("section", { class: "section" }, el("div", { class: "section-head" }, el("h2", { class: "section-title" }, title), aside), body);
}

function yourTiles(channels, favourites) {
  const count = (answer, list) => (answer.status === "fulfilled" ? list(answer.value).length : null);
  const own = count(channels, (body) => body.channels);
  const favs = count(favourites, (rows) => rows);
  return [
    el("a", { class: "mine-tile tint-teal", href: "#/own" }, el("span", { class: "mine-icon" }, icon("home")), mineText(t("browse.own"), own === null ? "" : plural("browse.ownSub", own))),
    el("a", { class: "mine-tile tint-amber", href: "#/favourites" }, el("span", { class: "mine-icon" }, icon("star")), mineText(t("browse.fav"), favs === null ? "" : plural("count.stations", favs))),
    soon({ class: "mine-tile tint-purple" }, el("span", { class: "mine-icon" }, icon("book")), mineText(t("browse.books"), t("toast.notIntegrated"))),
  ];
}

function mineText(name, sub) {
  return el("span", { class: "mine-text" }, el("span", { class: "mine-name" }, name), el("span", { class: "muted tiny" }, sub));
}

function countryTile(tile) {
  return el(
    "a",
    { class: "country-tile", href: `#/shelf/country/${tile.key}` },
    el("span", { class: "country-top" }, el("span", { class: "country-code" }, tile.code), el("span", { class: "muted small" }, t("dial.number", { number: tile.number }))),
    el("span", { class: "country-name" }, countryName(tile.code)),
  );
}

function genreTile(tile) {
  const now = lastStatus()?.now.shelf;
  const playing = now && now.kind === "style" && now.key === tile.key;
  return el(
    "a",
    { class: playing ? "genre-tile is-playing" : "genre-tile", href: `#/shelf/style/${tile.key}` },
    el("span", { class: "genre-name" }, tile.name),
    el("span", { class: "muted tiny" }, t("dial.number", { number: tile.number })),
  );
}
