import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { SettingsFormProvider, SettingsSection } from "@/components/settings/settingsForm";
import { useSettingsFormEntry, useSettingsFormState } from "@/components/settings/useSettingsForm";
import { SaveBar } from "@/components/ui/save-bar";

function FakeCard({ id, onSave, fail }: { id: string; onSave: (v: string) => void; fail?: boolean }) {
  const [value, setValue] = useState("");
  const { managed } = useSettingsFormEntry(id, {
    count: value ? 1 : 0,
    save: () => {
      if (fail) throw new Error("nope");
      onSave(`${id}:${value}`);
      setValue("");
    },
    discard: () => setValue(""),
  });
  return (
    <div>
      <input aria-label={id} value={value} onChange={(e) => setValue(e.target.value)} />
      {!managed ? <button type="button">own save {id}</button> : null}
    </div>
  );
}

function Bar() {
  const form = useSettingsFormState();
  if (!form) return null;
  return (
    <>
      <span data-testid="counts">{JSON.stringify(form.counts)}</span>
      <SaveBar count={form.total} saving={form.saving} onSave={() => void form.saveAll()} onDiscard={form.discardAll} />
    </>
  );
}

describe("settings form context", () => {
  it("counts unsaved changes per section and saves every dirty card from one bar", async () => {
    const onSave = vi.fn();
    render(
      <SettingsFormProvider>
        <SettingsSection id="general">
          <FakeCard id="a" onSave={onSave} />
        </SettingsSection>
        <SettingsSection id="storage">
          <FakeCard id="b" onSave={onSave} />
          <FakeCard id="c" onSave={onSave} />
        </SettingsSection>
        <Bar />
      </SettingsFormProvider>,
    );
    expect(screen.queryByRole("region", { name: "Unsaved changes" })).toBeNull();
    fireEvent.change(screen.getByLabelText("a"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("b"), { target: { value: "2" } });
    await waitFor(() => expect(screen.getByTestId("counts")).toHaveTextContent('{"general":1,"storage":1}'));
    expect(screen.getByText("2 unsaved changes")).toBeInTheDocument();
    expect(screen.queryByText(/own save/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
    expect(onSave).toHaveBeenCalledWith("a:1");
    expect(onSave).toHaveBeenCalledWith("b:2");
    await waitFor(() => expect(screen.queryByText(/unsaved change/)).toBeNull());
  });

  it("keeps saving the other cards when one fails, and discard resets them", async () => {
    const onSave = vi.fn();
    render(
      <SettingsFormProvider>
        <SettingsSection id="general">
          <FakeCard id="bad" fail onSave={onSave} />
          <FakeCard id="good" onSave={onSave} />
        </SettingsSection>
        <Bar />
      </SettingsFormProvider>,
    );
    fireEvent.change(screen.getByLabelText("bad"), { target: { value: "x" } });
    fireEvent.change(screen.getByLabelText("good"), { target: { value: "y" } });
    fireEvent.click(await screen.findByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledExactlyOnceWith("good:y"));

    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
    await waitFor(() => expect(screen.getByLabelText("bad")).toHaveValue(""));
  });

  it("leaves a standalone card with its own save button", () => {
    render(<FakeCard id="solo" onSave={vi.fn()} />);
    expect(screen.getByRole("button", { name: "own save solo" })).toBeInTheDocument();
  });
});
