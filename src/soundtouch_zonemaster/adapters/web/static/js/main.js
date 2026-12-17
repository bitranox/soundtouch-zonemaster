import { loadStatus, wireRefresh } from "./house.js";
import { startI18n } from "./i18n.js";
import { route, startRouter, show } from "./router.js";
import { wireToast } from "./toast.js";
import { renderMain, refreshStatus } from "./views/main.js";
import { renderBrowse } from "./views/browse.js";
import { renderShelf } from "./views/shelf.js";
import { renderSearch } from "./views/search.js";
import { renderFavourites } from "./views/favourites.js";
import { renderOwn } from "./views/own.js";
import { renderSpeakers } from "./views/speakers.js";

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
  const screens = [["main", renderMain], ["browse", renderBrowse], ["shelf", renderShelf], ["search", renderSearch], ["favourites", renderFavourites], ["own", renderOwn], ["speakers", renderSpeakers]];
  for (const [name, render] of screens) route(name, render);
  document.addEventListener("languagechange", () => {
    show();
    refreshStatus(); // the tablet column is painted from the status, in the language just chosen
  });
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
