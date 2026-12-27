import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { ApiReferenceCard } from "@/components/settings/ApiReferenceCard";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ to, children, ...props }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...props}>
      {children}
    </a>
  ),
}));

it("links to the docs page", () => {
  render(<ApiReferenceCard />);
  expect(screen.getByRole("link", { name: "Open API docs" })).toHaveAttribute("href", "/api-docs");
  expect(screen.getByText("X-API-Key")).toBeInTheDocument();
});
