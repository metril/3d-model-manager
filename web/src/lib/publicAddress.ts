/** Where a phone reaches the app, for links that leave this browser. */
import { useQuery } from "@tanstack/react-query";

import { useAuth } from "@/api/auth";
import { serverSettingsQueryOptions } from "@/api/serverSettings";
import { can } from "@/lib/permissions";

const LOOPBACK = /^(localhost|127(\.\d+){3}|\[::1\])$/;

/** Admins: the Public URL, or nothing when it isn't set. Others can't read it,
 * so they get the address this page was opened at, unless only this computer
 * can use it. `pending` while that is being found out. */
export function usePublicAddress(): { address: string | null; pending: boolean } {
  const me = useAuth();
  const admin = can(me.data, "admin");
  const server = useQuery({ ...serverSettingsQueryOptions, enabled: admin, retry: false });
  if (me.isLoading || (admin && server.isLoading)) return { address: null, pending: true };
  if (admin) return { address: server.data?.config.public_url?.replace(/\/+$/, "") || null, pending: false };
  const { hostname, origin } = window.location;
  return { address: LOOPBACK.test(hostname) ? null : origin, pending: false };
}
