// A fetch that ends. The browser's own waits for as long as the connection stands, which on a phone
// that changed networks, or with a machine that hung, is for ever: the button would stay busy and the
// page would go on showing an old state as the house's.
//
// Answers what ``read`` makes of the answer, whose body is awaited inside the same ``waitMs``.
// Rejects when it is over, and when ``signal`` aborts first. Built on a plain timer because
// AbortSignal.any and AbortSignal.timeout are missing in browsers of tablets still in use.
export async function fetchWithin(waitMs, path, { signal, ...options }, read) {
  const over = new AbortController();
  const end = () => over.abort();
  const timer = setTimeout(end, waitMs);
  signal?.addEventListener("abort", end);
  if (signal?.aborted) end();
  try {
    const answer = await fetch(path, { ...options, signal: over.signal });
    const body = await read(answer);
    if (over.signal.aborted) throw new Error("the answer was not read in time");
    return body;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", end);
  }
}
