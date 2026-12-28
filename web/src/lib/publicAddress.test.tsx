import { renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { usePublicAddress } from "./publicAddress";

const state = vi.hoisted(() => ({ role: "admin", public_url: null as string | null }));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ data: { role: state.role, permissions: [] } }) }));
vi.mock("@tanstack/react-query", () => ({
  queryOptions: (options: unknown) => options,
  useQuery: () => ({ data: { config: { public_url: state.public_url } } }),
}));

afterEach(() => vi.unstubAllGlobals());

const address = () => renderHook(usePublicAddress).result.current.address;

it("is the Public URL for admins, and nothing while it isn't set", () => {
  Object.assign(state, { role: "admin", public_url: "https://models.example/" });
  expect(address()).toBe("https://models.example");
  state.public_url = null;
  expect(address()).toBeNull();
});

it("is this address for others, unless only this computer can open it", () => {
  state.role = "member";
  vi.stubGlobal("location", { hostname: "nas.local", origin: "http://nas.local" });
  expect(address()).toBe("http://nas.local");
  vi.stubGlobal("location", { hostname: "127.0.0.1", origin: "http://127.0.0.1" });
  expect(address()).toBeNull();
});
