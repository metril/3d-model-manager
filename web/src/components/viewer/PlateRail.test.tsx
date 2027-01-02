import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { PortalContainerContext } from "@/lib/portalContainer";
import { PlateRail } from "@/components/viewer/PlateRail";
import type { PlateOut } from "@/api/types";

beforeAll(() => {
  // Radix Select needs these in jsdom.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => {};
  Element.prototype.scrollIntoView ??= () => {};
});

const plate = (index: number): PlateOut => ({
  index, prediction_s: null, weight_g: null, est_cost: null, thumbnail_available: false, filaments: [],
  name: `P${index}`, has_glb: true,
});

describe("PlateRail", () => {
  it("renders nothing for fewer than two plates and no profiles", () => {
    const { container, rerender } = render(<PlateRail blobHash="h" plates={[plate(1)]} value={null} onChange={() => {}} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<PlateRail blobHash="h" plates={null} value={null} onChange={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("lists All plates + each plate and reports the choice", () => {
    const onChange = vi.fn();
    render(<PlateRail blobHash="h" plates={[plate(1), plate(2)]} value={null} onChange={onChange} />);
    expect(screen.getByRole("radio", { name: /^All plates/ })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(screen.getByRole("radio", { name: /2\. P2/ }));
    expect(onChange).toHaveBeenCalledWith(2);
  });
});

describe("PlateRail print", () => {
  it("offers Print all plates in the all-plates view and Print plate N once selected", () => {
    const onPrint = vi.fn();
    const { rerender } = render(<PlateRail blobHash="h" plates={[plate(1), plate(2)]} value={null} onChange={() => {}} onPrint={onPrint} />);
    fireEvent.click(screen.getByRole("button", { name: "Print all plates" }));
    expect(onPrint).toHaveBeenCalledWith(null);
    rerender(<PlateRail blobHash="h" plates={[plate(1), plate(2)]} value={2} onChange={() => {}} onPrint={onPrint} />);
    fireEvent.click(screen.getByRole("button", { name: "Print plate 2" }));
    expect(onPrint).toHaveBeenCalledWith(2);
  });

  it("offers Print plate for a single-plate file and calls onPrint(1)", () => {
    const onPrint = vi.fn();
    render(<PlateRail blobHash="h" plates={[plate(1)]} value={null} onChange={() => {}} onPrint={onPrint} />);
    fireEvent.click(screen.getByRole("button", { name: "Print plate 1" }));
    expect(onPrint).toHaveBeenCalledWith(1);
  });

  it("hides Print plate N when no onPrint is given (no dialog mounted)", () => {
    render(<PlateRail blobHash="h" plates={[plate(1), plate(2)]} value={2} onChange={() => {}} />);
    expect(screen.queryByRole("button", { name: /Print plate/ })).not.toBeInTheDocument();
  });
});

describe("PlateRail profiles", () => {
  const profiles = [
    { fileId: 1, blobHash: "a", label: "100% infill", plates: [plate(1)] },
    { fileId: 2, blobHash: "b", label: "Canada dollar", plates: [plate(1)] },
    { fileId: 3, blobHash: "c", label: "No AMS", plates: [plate(1)] },
    { fileId: 4, blobHash: "d", label: "15% infill", plates: [plate(1), plate(2)] },
  ];
  const open = () => fireEvent.click(screen.getByRole("combobox", { name: /Print profile/ }));

  it("lists all profiles incl. single-plate ones, no All files without other meshes", () => {
    render(<PlateRail blobHash="a" plates={profiles[0].plates} value={null} onChange={() => {}} files={profiles} onFileChange={() => {}} />);
    open();
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
      "100% infill · 1 plate", "Canada dollar · 1 plate", "No AMS · 1 plate", "15% infill · 2 plates",
    ]);
  });

  it("offers All files only with other meshes, and reports the pick", () => {
    const onFileChange = vi.fn();
    render(<PlateRail blobHash="a" plates={profiles[0].plates} value={null} onChange={() => {}} files={profiles} hasAllFiles onFileChange={onFileChange} />);
    open();
    fireEvent.click(screen.getByRole("option", { name: "All files" }));
    expect(onFileChange).toHaveBeenCalledWith("*");
  });

  it("shows a single plate as one selected row when another profile has more, and keeps Print plate 1", () => {
    const onPrint = vi.fn();
    const onChange = vi.fn();
    const { rerender } = render(<PlateRail blobHash="a" plates={profiles[0].plates} value={null} onChange={onChange} files={profiles} onFileChange={() => {}} onPrint={onPrint} />);
    const row = screen.getByRole("radio");
    expect(row).toHaveAttribute("aria-checked", "true");
    expect(row).toHaveTextContent("1. P1");
    fireEvent.click(row);
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Print plate 1" }));
    expect(onPrint).toHaveBeenCalledWith(1);
    rerender(<PlateRail blobHash="d" plates={profiles[3].plates} value={null} onChange={onChange} files={profiles} onFileChange={() => {}} />);
    expect(screen.getAllByRole("radio")).toHaveLength(3);
  });

  it("is a dropdown and Print in one row when every profile has a single plate", () => {
    const singles = profiles.slice(0, 2);
    render(<PlateRail blobHash="a" plates={singles[0].plates} value={null} onChange={() => {}} files={singles} onFileChange={() => {}} onPrint={() => {}} />);
    expect(screen.queryByTestId("plate-rail")).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.getByRole("combobox", { name: /Print profile/ })).toHaveTextContent("100% infill · 1 plate");
    expect(screen.getByText("· 1 plate")).not.toHaveClass("sr-only");
    expect(screen.getByRole("button", { name: "Print plate 1" })).toBeInTheDocument();
  });
});

describe("PlateRail trigger + pause marker", () => {
  it("shows only the profile name beside the list, keeping the count in the title and accessible name", () => {
    const label = "A very long profile title 15% infill no AM";
    const files = [{ fileId: 1, blobHash: "a", label, plates: [plate(1), plate(2)] }];
    render(<PlateRail blobHash="a" plates={files[0].plates} value={null} onChange={() => {}} files={files} onFileChange={() => {}} />);
    const trigger = screen.getByRole("combobox", { name: /Print profile .* 2 plates/ });
    expect(trigger).toHaveAttribute("title", `${label} · 2 plates`);
    expect(screen.getByText("· 2 plates")).toHaveClass("sr-only");
    expect(screen.getByText(label)).toHaveClass("truncate");
  });

  it("marks plates that pause", () => {
    render(<PlateRail blobHash="h" plates={[{ ...plate(1), pauses: [{ z: 2 }] }, plate(2)]} value={null} onChange={() => {}} />);
    const rows = screen.getAllByRole("radio");
    expect(rows[1].querySelector("[data-testid=plate-pause]")).not.toBeNull();
    expect(rows[2].querySelector("[data-testid=plate-pause]")).toBeNull();
  });
});

describe("PlateRail accessibility + portal + collapse", () => {
  const files = [
    { fileId: 1, blobHash: "a", label: "A", plates: [plate(1), plate(2)] },
    { fileId: 2, blobHash: "b", label: "B", plates: [plate(1)] },
  ];

  it("rows are a roving radiogroup: one tab stop, arrows move and select", () => {
    const onChange = vi.fn();
    render(<PlateRail blobHash="h" plates={[plate(1), plate(2)]} value={1} onChange={onChange} />);
    const radios = screen.getAllByRole("radio");
    expect(radios.map((r) => r.tabIndex)).toEqual([-1, 0, -1]);
    fireEvent.keyDown(radios[1], { key: "ArrowRight" });
    expect(onChange).toHaveBeenLastCalledWith(2);
    fireEvent.keyDown(radios[0], { key: "ArrowLeft" });
    expect(onChange).toHaveBeenLastCalledWith(2);
    fireEvent.keyDown(radios[1], { key: "Home" });
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("gives screen readers text for too-large, colour-change and pause markers", () => {
    const p = { ...plate(1), fits: false, pauses: [{ z: 2 }], colour_changes: [{ z: 1, slot: 1, colour: "#00ff00" }] };
    render(<PlateRail blobHash="h" plates={[p, plate(2)]} value={null} onChange={() => {}} />);
    const row = screen.getByRole("radio", { name: /1\. P1/ });
    expect(row).toHaveTextContent("Too large");
    expect(row).toHaveTextContent("1 colour change");
    expect(row).toHaveTextContent("1 pause");
    expect(row.querySelector(".sr-only")).not.toBeNull();
  });

  it("labels the profile trigger by a label + its value", () => {
    render(<PlateRail blobHash="a" plates={files[0].plates} value={null} onChange={() => {}} files={files} onFileChange={() => {}} />);
    const trigger = screen.getByRole("combobox", { name: /Print profile/ });
    expect(trigger.getAttribute("aria-labelledby")?.split(" ")).toHaveLength(2);
  });

  it("opens the profile list inside the portal container (fullscreen-safe)", () => {
    const stage = document.createElement("div");
    document.body.appendChild(stage);
    render(
      <PortalContainerContext.Provider value={stage}>
        <PlateRail blobHash="a" plates={files[0].plates} value={null} onChange={() => {}} files={files} onFileChange={() => {}} />
      </PortalContainerContext.Provider>,
    );
    fireEvent.click(screen.getByRole("combobox", { name: /Print profile/ }));
    expect(stage.querySelector("[role=listbox]")).not.toBeNull();
    stage.remove();
  });

  it("lists every plate, however many, with lazy pictures and no compact select", () => {
    const many = Array.from({ length: 36 }, (_, i) => ({ ...plate(i + 1), thumbnail_available: true }));
    const { container } = render(<PlateRail blobHash="h" plates={many} value={null} onChange={() => {}} />);
    expect(screen.getAllByRole("radio")).toHaveLength(37);
    expect(screen.queryByRole("combobox")).toBeNull();
    const imgs = container.querySelectorAll("img");
    expect(imgs).toHaveLength(36);
    imgs.forEach((img) => expect(img).toHaveAttribute("loading", "lazy"));
  });
});

describe("PlateRail rows", () => {
  it("shows number, name and time, with the full name in the tooltip", () => {
    render(<PlateRail blobHash="h" plates={[{ ...plate(1), name: "Left arm", prediction_s: 3600 }, { ...plate(2), name: "" }]} value={null} onChange={() => {}} />);
    const first = screen.getByRole("radio", { name: /1\. Left arm/ });
    expect(first).toHaveTextContent("1h");
    expect(first.getAttribute("title")).toMatch(/^1\. Left arm/);
    expect(screen.getByRole("radio", { name: /^Plate 2/ })).toBeInTheDocument();
  });

  it("changes only colour and an inset ring on selection, never size", () => {
    render(<PlateRail blobHash="h" plates={[plate(1), plate(2)]} value={1} onChange={() => {}} />);
    const [, on, off] = screen.getAllByRole("radio");
    for (const r of [on, off]) expect(r).toHaveClass("h-12", "w-full", "shrink-0", "border");
    expect(on).toHaveClass("ring-inset");
    expect(off).not.toHaveClass("ring-1");
  });

  it("warms the plate GLB on hover", () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response()));
    vi.stubGlobal("fetch", fetchMock);
    render(<PlateRail blobHash="hover" plates={[plate(1), plate(2)]} value={null} onChange={() => {}} />);
    fireEvent.pointerEnter(screen.getByRole("radio", { name: /2\. P2/ }));
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/api/blobs/hover/plates/2/glb"));
    vi.unstubAllGlobals();
  });
});

describe("PlateRail narrow", () => {
  const files = [{ fileId: 1, blobHash: "a", label: "A", plates: [plate(1), plate(2)] }];

  it("shows one row: a plate button and Print", () => {
    const onPrint = vi.fn();
    render(<PlateRail narrow blobHash="a" plates={files[0].plates} value={2} onChange={() => {}} files={files} onFileChange={() => {}} onPrint={onPrint} />);
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.getByRole("button", { name: /Plate 2\/2 · P2/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Print plate 2" }));
    expect(onPrint).toHaveBeenCalledWith(2);
  });

  it("opens the same list in a popover inside the portal container and closes on a pick", () => {
    const stage = document.createElement("div");
    document.body.appendChild(stage);
    const onChange = vi.fn();
    render(
      <PortalContainerContext.Provider value={stage}>
        <PlateRail narrow blobHash="a" plates={files[0].plates} value={null} onChange={onChange} files={files} onFileChange={() => {}} />
      </PortalContainerContext.Provider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /All plates/ }));
    const popover = stage.querySelector<HTMLElement>("[data-slot=popover-content]")!;
    expect(within(popover).getByRole("combobox", { name: /Print profile/ })).toBeInTheDocument();
    fireEvent.click(within(popover).getByRole("radio", { name: /2\. P2/ }));
    expect(onChange).toHaveBeenCalledWith(2);
    expect(stage.querySelector("[data-slot=popover-content]")).toBeNull();
    stage.remove();
  });
});
