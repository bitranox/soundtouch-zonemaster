// The page's only way to the house: same origin, JSON, a closed set of error codes.
export class ApiError extends Error {
  constructor(code, status) {
    super(code);
    this.code = code;
    this.status = status;
  }
}

async function call(method, path, { signal, body: sent } = {}) {
  const headers = { Accept: "application/json" };
  if (sent !== undefined) headers["Content-Type"] = "application/json";
  let answer;
  try {
    answer = await fetch(path, { method, headers, cache: "no-store", signal, body: sent === undefined ? undefined : JSON.stringify(sent) });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("unavailable", 0);
  }
  if (answer.status === 204) return null;
  let body = null;
  try {
    body = await answer.json();
  } catch {
    body = null;
  }
  if (!answer.ok) throw new ApiError(body && typeof body.error === "string" ? body.error : "unavailable", answer.status);
  return body;
}

const enc = encodeURIComponent;
const SEARCH_RETRY_MS = 300;
let searching = null;

// Only the newest search answers. Starting one aborts the one before it, and an answer that comes
// back for a query already replaced is dropped: search() then resolves to null, which the search
// view ignores. The server runs one search at a time and answers an overlapping one 429, so a
// 429 is asked once more after 300 ms before it reaches the view as error.busy.
async function search(q) {
  searching?.abort();
  const mine = new AbortController();
  searching = mine;
  const path = `/api/v1/search?q=${enc(q)}`;
  try {
    let body;
    try {
      body = await call("GET", path, { signal: mine.signal });
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 429) throw error;
      await new Promise((resolve) => setTimeout(resolve, SEARCH_RETRY_MS));
      if (mine.signal.aborted) return null;
      body = await call("GET", path, { signal: mine.signal });
    }
    return mine.signal.aborted ? null : body;
  } catch (error) {
    if (mine.signal.aborted) return null;
    throw error;
  }
}

export const api = {
  status: () => call("GET", "/api/v1/status"),
  shelves: () => call("GET", "/api/v1/shelves"),
  shelf: (kind, key, only, after) =>
    call("GET", `/api/v1/shelves/${enc(kind)}/${enc(key)}?only=${enc(only || "")}&after=${enc(after || 0)}`),
  search,
  channels: () => call("GET", "/api/v1/channels"),
  favourites: () => call("GET", "/api/v1/favourites"),
  play: (number) => call("POST", "/api/v1/play", { body: { number } }),
  step: (steps) => call("POST", "/api/v1/step", { body: { steps } }),
  switchHouse: (on) => call("POST", "/api/v1/switch", { body: { on } }),
  volume: (step) => call("POST", "/api/v1/volume", { body: { step } }),
  star: (station, kind, key) => call("PUT", `/api/v1/favourites/${enc(station)}/${enc(kind)}/${enc(key)}`),
  unstar: (station, kind, key) => call("DELETE", `/api/v1/favourites/${enc(station)}/${enc(kind)}/${enc(key)}`),
};
