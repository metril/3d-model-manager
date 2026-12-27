/** The pasted key and what `/ping` says about it. Lives in React state only:
 * never storage, the URL, the query cache or a log. */
import { useEffect, useRef, useState } from "react";

import { API_BASE } from "@/components/api-docs/openapi";
import { useExpiry } from "@/hooks/useExpiry";

export interface KeyInfo {
  scopes: string[];
  printer_ids: number[] | null;
  expires_at: string | null;
}

export type KeyResult =
  | { status: "idle" | "checking" | "wrong" | "unchecked" }
  | { status: "ok"; info: KeyInfo }
  | { status: "expired"; at: string };

export const EXPIRED_HEADER = "X-API-Key-Expired";

function refused(response: Response): KeyResult {
  const at = response.headers.get(EXPIRED_HEADER);
  return at ? { status: "expired", at } : { status: "wrong" };
}

export function useApiKeyCheck() {
  const [key, setKey] = useState("");
  const [result, setResult] = useState<KeyResult>({ status: "idle" });
  const pending = useRef<AbortController | null>(null);
  const latest = useRef("");
  // Counts key changes, so that answers asked for under an earlier key are dropped.
  const [generation, setGeneration] = useState(0);
  useEffect(() => () => pending.current?.abort(), []);

  function change(value: string) {
    pending.current?.abort();
    if (value.trim() !== latest.current) setGeneration((n) => n + 1);
    latest.current = value.trim();
    setKey(value);
    setResult({ status: "idle" });
  }

  async function check(value: string) {
    change(value);
    const secret = value.trim();
    if (!secret) return;
    // Anything else can't go in a header, so it can't be a key.
    if (!/^[\x21-\x7e]+$/.test(secret)) return setResult({ status: "wrong" });
    const controller = (pending.current = new AbortController());
    setResult({ status: "checking" });
    let next: KeyResult = { status: "unchecked" };
    try {
      const response = await fetch(`${API_BASE}/ping`, {
        headers: { "X-API-Key": secret },
        credentials: "omit",
        signal: controller.signal,
      });
      if (response.ok) next = { status: "ok", info: ((await response.json()) as { key: KeyInfo }).key };
      else if (response.status === 401 || response.status === 403) next = refused(response);
    } catch {
      /* unreachable: not a wrong key */
    }
    if (!controller.signal.aborted) setResult(next);
  }

  // Runs out while the page is open.
  const { kind } = useExpiry(result.status === "ok" ? result.info.expires_at : null);
  const current: KeyResult =
    result.status === "ok" && kind === "expired" ? { status: "expired", at: result.info.expires_at! } : result;

  return {
    key,
    secret: key.trim(),
    generation,
    result: current,
    change,
    check,
    /** A request sent with `used` came back 401. */
    reject: (response: Response, used: string) => {
      if (used === latest.current) setResult(refused(response));
    },
  };
}

export type ApiKeyCheck = ReturnType<typeof useApiKeyCheck>;
