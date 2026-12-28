/** What a printed guide waits for: its step pictures and photos. */

/** How many media have loaded or failed. Only the progress line listens, so
 * thousands of pictures don't render the page. */
export function createSettled() {
  const keys = new Set<string>();
  const listeners = new Set<() => void>();
  const tell = () => listeners.forEach((listener) => listener());
  return {
    add(key: string) {
      if (keys.has(key)) return;
      keys.add(key);
      tell();
    },
    delete(key: string) {
      if (keys.delete(key)) tell();
    },
    count: () => keys.size,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
  };
}
export type Settled = ReturnType<typeof createSettled>;

/** Longest one picture is waited for while the server says it is drawing. */
const GIVE_UP_MS = 3 * 60_000;

function sleep(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(signal.reason);
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, ms);
    signal.addEventListener("abort", abort, { once: true });
  });
}

/** The picture's bytes, or `null` when the server can't give one. */
async function fetchPicture(url: string, signal: AbortSignal): Promise<Blob | null> {
  let waited = 0;
  let broken = 0;
  for (;;) {
    let wait: number;
    try {
      const response = await fetch(url, { credentials: "include", signal });
      if (response.status === 200) return await response.blob();
      // 202: being drawn. 429 and 503: asked to come back.
      if (![202, 429, 503].includes(response.status)) return null;
      wait = (Number(response.headers.get("Retry-After")) || 2) * 1000;
    } catch (error) {
      if (signal.aborted || ++broken > 2) throw error;
      wait = 2000;
    }
    waited += wait;
    if (waited > GIVE_UP_MS) return null;
    await sleep(wait, signal);
  }
}

/** A few at a time, in the order asked: the server draws them one by one. */
export function createPictureQueue(concurrency = 4) {
  const waiting: (() => void)[] = [];
  let running = 0;
  const next = () => {
    while (running < concurrency && waiting.length) {
      running++;
      waiting.shift()!();
    }
  };
  return (url: string, signal: AbortSignal) =>
    new Promise<Blob | null>((resolve) => {
      waiting.push(() => {
        const done = (blob: Blob | null) => {
          running--;
          resolve(blob);
          next();
        };
        // Left while waiting: the loop takes the next, without recursing.
        if (signal.aborted) {
          running--;
          resolve(null);
        } else fetchPicture(url, signal).then(done, () => done(null));
      });
      next();
    });
}
export type PictureQueue = ReturnType<typeof createPictureQueue>;
