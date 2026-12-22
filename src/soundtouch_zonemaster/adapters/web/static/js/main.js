import { loadStatus, repaint, wireRefresh } from "./house.js";
import { startI18n } from "./i18n.js";
import { route, startRouter, show } from "./router.js";
import { wireSwipe } from "./swipe.js";
import { wireToast } from "./toast.js";
import { followHouse, renderMain, refreshStatus } from "./views/main.js";
import { renderBrowse } from "./views/browse.js";
import { renderShelf } from "./views/shelf.js";
import { renderSearch } from "./views/search.js";
import { renderFavourites } from "./views/favourites.js";
import { renderOwn } from "./views/own.js";
import { renderSpeakers } from "./views/speakers.js";
import { renderSettings } from "./views/settings.js";

const STATUS_EVERY_MS = 10000;

async function start() {
  let languages = ["en"];
  try {
    languages = (await loadStatus()).languages;
  } catch {
    // the page still renders in English and says the house is unavailable
  }
  await startI18n(languages);
  wireToast();
  wireRefresh(refreshStatus);
  followHouse();
  const screens = [["main", renderMain], ["browse", renderBrowse], ["shelf", renderShelf], ["search", renderSearch], ["favourites", renderFavourites], ["own", renderOwn], ["speakers", renderSpeakers], ["settings", renderSettings]];
  for (const [name, render] of screens) route(name, render);
  // A choice on the settings page that changes how everything looks: the screen is built again, and
  // the tablet's column is painted again, in the language or in the way just chosen.
  const chosen = () => {
    show();
    repaint();
  };
  document.addEventListener("languagechange", chosen);
  document.addEventListener("slidermodechange", chosen);
  document.addEventListener("pressmodechange", chosen);
  wireSwipe(document.getElementById("app"));
  startRouter();
  refreshStatus();
  setInterval(() => {
    if (document.visibilityState === "visible") refreshStatus();
  }, STATUS_EVERY_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refreshStatus();
  });
}

start();
