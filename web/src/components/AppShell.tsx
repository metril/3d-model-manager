import { lazy, Suspense, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Outlet, useNavigate } from "@tanstack/react-router";

import { FloatingCamera } from "@/components/camera/FloatingCamera";
import { PostPrintConfirmDialog } from "@/components/print/PostPrintConfirmDialog";
import { authQueryOptions, useAuth } from "@/api/auth";
import { ENROLL_2FA_EVENT } from "@/api/client";
import { EnrollTwoFactorPage } from "@/pages/EnrollTwoFactorPage";
import { DevModeBanner } from "@/components/shell/DevModeBanner";
import { AppSidebar } from "@/components/shell/AppSidebar";
import { ShortcutsDialog } from "@/components/shell/ShortcutsDialog";
import { useVisibleNav } from "@/components/shell/useVisibleNav";
import { TopBar } from "@/components/shell/TopBar";
import { SliceJobsHost } from "@/components/slice/SliceJobsHost";
import { openOrcaSlicerWindow } from "@/components/orcaslicer/orcaslicerNav";
import { EventsProvider } from "@/hooks/useEvents";
import { useHotkeys } from "@/hooks/useHotkeys";

// Loaded on first open: cmdk + the search hooks stay out of the initial bundle.
const CommandPalette = lazy(() =>
  import("@/components/shell/CommandPalette").then((m) => ({ default: m.CommandPalette })),
);

/** App-wide layout (R12 studio shell): the SSE provider, the sidebar +
 * topbar chrome, and the routed page in between. Each piece of behavior
 * that used to live here directly -- feature-gated printer nav, the
 * failed-imports badge, the scan chip, theme toggle, logout, username --
 * now lives in `components/shell/*`; this file only wires the two
 * dialogs (shortcuts, command palette) that any of those pieces can open. */
export function AppShell() {
  // T6 enrolment gate. `sticky` keeps the gate (and its one-time backup codes)
  // mounted after `me` flips, until the user presses Continue.
  const { data: me } = useAuth();
  const queryClient = useQueryClient();
  const [sticky, setSticky] = useState(false);
  const mustEnroll = me?.must_enroll_2fa === true;
  if (mustEnroll && !sticky) setSticky(true);
  // Admin turned require_2fa off mid-session: nothing left to enrol in.
  else if (!mustEnroll && me && !me.two_factor_enabled && sticky) setSticky(false);
  // A 403 `2fa_enrollment_required` from any call means our cached `me` is stale: refetch once
  // (no-op when the gate is already showing, so it can't loop).
  useEffect(() => {
    const onEnroll = () => {
      if (!queryClient.getQueryData<{ must_enroll_2fa?: boolean }>(authQueryOptions.queryKey)?.must_enroll_2fa) {
        void queryClient.invalidateQueries({ queryKey: authQueryOptions.queryKey });
      }
    };
    window.addEventListener(ENROLL_2FA_EVENT, onEnroll);
    return () => window.removeEventListener(ENROLL_2FA_EVENT, onEnroll);
  }, [queryClient]);
  // R9-C item 5: `?` opens the shortcuts dialog from anywhere in the app --
  // AppShell is mounted on every authenticated route.
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteLoaded, setPaletteLoaded] = useState(false);
  if (paletteOpen && !paletteLoaded) setPaletteLoaded(true);
  // Below `lg` the sidebar is an off-canvas drawer (see `AppSidebar`) --
  // this is the only state it needs from outside itself, opened by the
  // topbar's hamburger button.
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const navigate = useNavigate();
  const { ordered } = useVisibleNav();
  // Digits 1-9 jump to the first nine visible sidebar items (the same order
  // the sidebar renders). `useHotkeys` already ignores inputs/contenteditable.
  const digitBindings: Record<string, () => void> = {};
  ordered.slice(0, 9).forEach((item, index) => {
    digitBindings[String(index + 1)] = () => {
      if (document.querySelector('[role="dialog"]')) return;
      if (item.orcaslicerWindow) openOrcaSlicerWindow();
      else if (item.externalUrl) window.open(item.externalUrl, "_blank", "noopener,noreferrer");
      else void navigate({ to: item.to, params: item.params as never });
    };
  });
  useHotkeys({
    ...digitBindings,
    "mod+k": () => setPaletteOpen((o) => !o),
    "?": () => setShortcutsOpen(true),
    // Focus the page's global search, when it exposes one (LibraryPage keeps
    // its own `/` for the library search input).
    "/": () => document.querySelector<HTMLElement>("[data-global-search]")?.focus(),
  });

  if (mustEnroll || sticky) return <EnrollTwoFactorPage onFinished={() => setSticky(false)} />;

  return (
    <EventsProvider>
      <div className="flex h-svh">
        <AppSidebar
          onOpenShortcuts={() => setShortcutsOpen(true)}
          mobileOpen={mobileNavOpen}
          onCloseMobile={() => setMobileNavOpen(false)}
        />
        {/* `min-w-0` keeps this column (and its content) from being forced
            wider by the sidebar's own width -- the brief's "main content
            should not be constrained by the sidebar width when collapsed"
            is really "don't let a wide child force the layout back open",
            which a flex-1 + min-w-0 column already prevents. */}
        <div className="flex min-w-0 flex-1 flex-col">
          <TopBar onOpenPalette={() => setPaletteOpen(true)} onOpenMobileNav={() => setMobileNavOpen(true)} />
          <DevModeBanner />
          {/* `relative` contains absolutely positioned descendants (sr-only text),
              which would otherwise stretch the document past the viewport. */}
          <main className="relative flex-1 overflow-y-auto p-6">
            <Outlet />
          </main>
        </div>
      </div>
      <PostPrintConfirmDialog />
      <SliceJobsHost />
      <FloatingCamera />
      <ShortcutsDialog open={shortcutsOpen} onOpenChange={setShortcutsOpen} />
      {(paletteOpen || paletteLoaded) && (
        <Suspense fallback={null}>
          <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} />
        </Suspense>
      )}
    </EventsProvider>
  );
}
