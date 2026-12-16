/**
 * The composer (sprint 7): Enter sends, Shift+Enter is a newline; while a turn runs the input is
 * read-only (focus stays on it, not dropped to the body) and Stop takes Send's place, disabled
 * until the turn's id is known. `onSend` resolves whether the turn was accepted: on failure the
 * draft is restored.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { Composer } from "@/components/chat/composer";

function setup(props: Partial<Parameters<typeof Composer>[0]> = {}) {
  const onSend = vi.fn().mockReturnValue(true);
  const onStop = vi.fn();
  render(
    <Composer
      placeholder="Ask…"
      running={false}
      sending={false}
      stopEnabled
      onSend={onSend}
      onStop={onStop}
      {...props}
    />,
  );
  return { onSend, onStop };
}

describe("Composer", () => {
  it("Enter sends the message and clears the input when accepted", async () => {
    const { onSend } = setup();
    const input = screen.getByLabelText("Message");
    await userEvent.type(input, "What ratio?{Enter}");
    expect(onSend).toHaveBeenCalledWith("What ratio?");
    await screen.findByDisplayValue("");
  });

  it("restores the draft when the send is refused (S6)", async () => {
    const refused = vi.fn().mockReturnValue(false);
    setup({ onSend: refused });
    const input = screen.getByLabelText("Message");
    await userEvent.type(input, "What ratio?{Enter}");
    expect(refused).toHaveBeenCalledWith("What ratio?");
    expect(input).toHaveValue("What ratio?"); // not cleared
  });

  it("Shift+Enter is a newline, not a send", async () => {
    const { onSend } = setup();
    const input = screen.getByLabelText("Message");
    await userEvent.type(input, "line one{Shift>}{Enter}{/Shift}line two");
    expect(onSend).not.toHaveBeenCalled();
    expect(input).toHaveValue("line one\nline two");
  });

  it("does not send an empty or whitespace-only message", async () => {
    const { onSend } = setup();
    await userEvent.type(screen.getByLabelText("Message"), "   {Enter}");
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.getByTestId("chat-send")).toBeDisabled();
  });

  it("while a turn runs the input is read-only but keeps focus, and Stop shows (S2, S13)", async () => {
    const { onSend, onStop } = setup({ running: true, stopEnabled: false });
    const input = screen.getByLabelText("Message");
    input.focus();
    expect(input).toHaveFocus();
    await userEvent.type(input, "x"); // read-only: no change, focus kept
    expect(input).toHaveValue("");
    expect(input).toHaveFocus();
    expect(input).toHaveAttribute("aria-disabled", "true");
    expect(input).not.toBeDisabled();
    // Send is replaced by Stop, disabled until the turn id is known.
    expect(screen.queryByTestId("chat-send")).toBeNull();
    expect(screen.getByTestId("chat-stop")).toBeDisabled();
    await userEvent.click(screen.getByTestId("chat-stop"));
    expect(onStop).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it("Stop is enabled once the turn started and calls onStop", async () => {
    const { onStop } = setup({ running: true, stopEnabled: true });
    await userEvent.click(screen.getByTestId("chat-stop"));
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("refocuses the input on turn end only when the focus is in the composer or on body (item 9)", async () => {
    const outside = document.createElement("input");
    outside.setAttribute("aria-label", "Notes editor");
    document.body.appendChild(outside);
    const { rerender } = render(
      <>
        <Composer placeholder="Ask…" running sending={false} stopEnabled={false} onSend={() => true} onStop={() => {}} />
        {null}
      </>,
    );
    // Turn starts: focus was in the composer's textarea.
    const textarea = screen.getByLabelText("Message");
    textarea.focus();
    rerender(
      <Composer placeholder="Ask…" running sending={false} stopEnabled onSend={() => true} onStop={() => {}} />,
    );
    // Turn ends while the user typed in another field: focus must stay there.
    outside.focus();
    rerender(
      <Composer placeholder="Ask…" running={false} sending={false} stopEnabled onSend={() => true} onStop={() => {}} />,
    );
    expect(outside).toHaveFocus();
    // Turn ends while focus is inside the composer (e.g. on Stop): the input is refocused.
    rerender(
      <Composer placeholder="Ask…" running sending={false} stopEnabled onSend={() => true} onStop={() => {}} />,
    );
    screen.getByTestId("chat-stop").focus();
    rerender(
      <Composer placeholder="Ask…" running={false} sending={false} stopEnabled onSend={() => true} onStop={() => {}} />,
    );
    expect(textarea).toHaveFocus();
    outside.remove();
  });

  it("the Send button sends", async () => {
    const { onSend } = setup();
    await userEvent.type(screen.getByLabelText("Message"), "hello");
    await userEvent.click(screen.getByTestId("chat-send"));
    expect(onSend).toHaveBeenCalledWith("hello");
  });
});
