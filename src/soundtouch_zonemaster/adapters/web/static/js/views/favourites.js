// The favourites half of the Own screen: library stations only (book favourites live on Books),
// each under its permanent number; a station that left the library is dimmed, not hidden.
import { add, el, replace } from "../dom.js";
import { t } from "../i18n.js";
import { backHeader, mount, sayError, statusLine } from "../chrome.js";
import { knownShelves, lastStatus, loadFavourites, shelfName } from "../house.js";
import { switcher } from "./own.js";
import { stationRow } from "./shelf.js";

const SEP = " \u00b7 ";

export async function renderFavourites() {
  const view = mount("favourites");
  const rows = el("div", { class: "rows" });
  const line = statusLine();
  add(view.root, backHeader(), switcher("favourites"), el("p", { class: "muted intro" }, t("own.favIntro")), rows, line);
  let favourites;
  try {
    [favourites] = await Promise.all([loadFavourites(), knownShelves().catch(() => null)]);
  } catch (error) {
    if (view.alive()) sayError(line, error);
    return;
  }
  if (!view.alive()) return;
  const on = lastStatus()?.now.station;
  replace(rows, favourites.length ? favourites.map((row) => stationRow({
    station: row.station, name: row.name || t("own.gone"), shelf: row.shelf, playing: row.station === on, rank: row.number, dimmed: !row.active,
    meta: [t("own.library"), shelfName(row.shelf)].filter(Boolean).join(SEP),
  }, line)) : el("p", { class: "muted empty" }, t("own.none")));
}
