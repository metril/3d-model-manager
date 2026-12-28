import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import "@/i18n";
import { DEFAULT_TOOLS } from "@/components/viewer/tools";
import { ViewerMorePanel } from "./ViewerMorePanel";

test.each([1024, 360])("one Escape closes More viewer options at %ipx and returns the focus", async (width) => {
  window.innerWidth = width;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  const noop = () => {};
  render(
    <ViewerMorePanel
      preset="theme" custom="#000000" onPresetChange={noop} onCustomChange={noop} lightingPreset="studio" onLightingChange={noop}
      tools={DEFAULT_TOOLS} onToolsChange={noop} explodeMode="none" onFit={noop} onScreenshot={noop} hasColors={false}
      onResetColors={noop} printerId={undefined} checkedList={[]} onApplyAmsColors={noop} onOpenWindow={noop}
      showWindowButtons={false} container={null}
    />,
  );
  const button = screen.getByRole("button", { name: "More viewer options" });
  button.focus();
  fireEvent.click(button);
  const dialog = await screen.findByRole("dialog");
  // On a swatch: its tooltip is the top layer.
  screen.getByRole("radio", { name: "Match theme" }).focus();
  await screen.findByRole("tooltip");
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
  await waitFor(() => expect(button).toHaveFocus());
});
