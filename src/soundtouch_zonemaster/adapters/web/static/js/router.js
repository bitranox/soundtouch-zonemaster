// Hash routes, so a reload or the back button keeps the screen: #/, #/browse, #/shelf/style/11?only=AT, #/search, #/favourites, #/own, #/speakers, #/settings/house.
const views = new Map();

export function route(name, render) {
  views.set(name, render);
}

export function go(hash) {
  if (location.hash === hash) show();
  else location.hash = hash;
}

export function show() {
  const [path, query = ""] = location.hash.replace(/^#/, "").split("?");
  const parts = path.split("/").filter(Boolean);
  const render = views.get(parts[0] || "main") || views.get("main");
  render({ parts: parts.slice(1), query: new URLSearchParams(query) });
}

export function startRouter() {
  addEventListener("hashchange", show);
  show();
}
