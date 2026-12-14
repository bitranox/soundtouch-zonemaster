// Search: one field, the hits under it. A query is asked 250 ms after the last keystroke, and an
// answer for a query already replaced comes back as null from api.search and is dropped here.
import { api } from "../api.js";
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { countryName, t } from "../i18n.js";
import { backHeader, mount, sayError, statusLine } from "../chrome.js";
import { knownShelves, lastStatus, loadFavourites, shelfName } from "../house.js";
import { stationRow } from "./shelf.js";

const WAIT_MS = 250;
const SEP = " \u00b7 ";

export function searchField(value, onQuery, focus = false) {
  const input = el("input", { id: "find", class: "find-input", type: "search", placeholder: t("browse.findHint"), autocomplete: "off", enterkeyhint: "search", value });
  let timer = null;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => onQuery(input.value.trim()), WAIT_MS);
  });
  if (focus) {
    requestAnimationFrame(() => {
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    });
  }
  return el("div", { class: "find" }, el("label", { class: "find-label", for: "find" }, t("browse.findLabel")), el("div", { class: "find-box" }, icon("search"), input));
}

export async function renderSearch({ query }) {
  const view = mount("search");
  const hits = el("div", { class: "rows" });
  const line = statusLine();
  const ask = async (q) => {
    history.replaceState(null, "", `#/search?q=${encodeURIComponent(q)}`);
    await showHits(q, { view, hits, line });
  };
  add(view.root, backHeader(), searchField(query.get("q") || "", ask, true), hits, line);
  await Promise.allSettled([knownShelves(), loadFavourites()]);
  if (view.alive()) await showHits((query.get("q") || "").trim(), { view, hits, line });
}

async function showHits(q, { view, hits, line }) {
  if (!q) return replace(hits);
  let body;
  try {
    body = await api.search(q);
  } catch (error) {
    if (view.alive()) sayError(line, error);
    return;
  }
  if (body === null || !view.alive()) return;
  line.textContent = "";
  if (!body.hits.length) return replace(hits, el("p", { class: "muted empty" }, t("search.none")));
  const on = lastStatus()?.now.station;
  // A country shelf's name already is the country's name, so its hits do not say it twice.
  replace(hits, body.hits.map((hit) => stationRow({
    station: hit.station, name: hit.name, shelf: hit.shelf, playing: hit.station === on,
    meta: [shelfName(hit.shelf), hit.shelf.kind === "country" ? "" : countryName(hit.country), t("dial.number", { number: hit.number })].filter(Boolean).join(SEP),
  }, line)));
}
