import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { FilterInput, FilterSelect } from "./filter-select";

const options: [string, string][] = [["", "Any"], ["a", "A"]];

describe("filter controls", () => {
  it("colours one that is on, without changing its size", () => {
    const view = render(<FilterSelect label="Kind" value="" onChange={() => {}} options={options} />);
    const off = screen.getByRole("combobox", { name: "Kind" }).className;
    expect(off).not.toContain("text-primary");
    view.rerender(<FilterSelect label="Kind" value="a" onChange={() => {}} options={options} />);
    const on = screen.getByRole("combobox", { name: "Kind" }).className;
    expect(on).toContain("text-primary");
    const size = (c: string) => c.split(" ").filter((x) => /^(h|w|min-w|p|px|py)-/.test(x));
    expect(size(on)).toEqual(size(off));
  });

  it("lets the caller say whether it narrows", () => {
    render(<FilterSelect label="Printer" value="a" onChange={() => {}} options={options} on={false} />);
    expect(screen.getByRole("combobox").className).not.toContain("text-primary");
  });

  it("colours a filled box and marks a bad one", () => {
    render(<FilterInput label="Length from" placeholder="Min" value="x" invalid onChange={() => {}} />);
    const box = screen.getByRole("textbox", { name: "Length from" });
    expect(box.className).toContain("text-primary");
    expect(box).toHaveAttribute("aria-invalid", "true");
  });
});
