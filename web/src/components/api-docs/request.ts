/** A try-it request: plain fetch with the pasted key, never the app's session. */
export interface Reply {
  status: number;
  statusText: string;
  retryAfter: string | null;
  text?: string;
  image?: Blob;
  download?: { blob: Blob; name: string };
}

const STATUS_TEXT: Record<number, string> = {
  200: "OK",
  201: "Created",
  202: "Accepted",
  204: "No Content",
  401: "Unauthorized",
  403: "Forbidden",
  404: "Not Found",
  409: "Conflict",
  412: "Precondition Failed",
  422: "Unprocessable Content",
  428: "Precondition Required",
  429: "Too Many Requests",
  500: "Server Error",
  503: "Service Unavailable",
};

const MAX_TEXT = 100_000;

/** `status` 0 means the server couldn't be reached. */
export async function sendRequest(url: string, init: RequestInit, onRefused: (r: Response) => void): Promise<Reply> {
  try {
    const response = await fetch(url, { ...init, credentials: "omit" });
    if (response.status === 401) onRefused(response);
    const reply: Reply = {
      status: response.status,
      statusText: response.statusText || (STATUS_TEXT[response.status] ?? ""),
      retryAfter: response.status === 429 ? response.headers.get("Retry-After") : null,
    };
    const type = response.headers.get("Content-Type") ?? "";
    if (type.startsWith("image/")) reply.image = await response.blob();
    else if (!type || /json|^text\//.test(type)) {
      let text = await response.text();
      if (type.includes("json")) {
        try {
          text = JSON.stringify(JSON.parse(text), null, 2);
        } catch {
          /* shown as it came */
        }
      }
      reply.text = text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT)}\n…` : text;
    } else {
      const name = /filename="?([^";]+)"?/.exec(response.headers.get("Content-Disposition") ?? "")?.[1];
      reply.download = { blob: await response.blob(), name: name ?? "download" };
    }
    return reply;
  } catch {
    return { status: 0, statusText: "", retryAfter: null };
  }
}
