import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ChatLanding } from "../chat-landing";

it("shows what it is given, then prompts that go to the composer", () => {
  const onPrompt = vi.fn();
  render(
    <ChatLanding suggestedPrompts={["How's everything running?", "What happened today?"]} onPrompt={onPrompt}>
      <p>What needs you today</p>
    </ChatLanding>,
  );
  expect(screen.getByTestId("chat-landing")).toHaveTextContent(/^What needs you today/);
  fireEvent.click(screen.getByText("What happened today?"));
  expect(onPrompt).toHaveBeenCalledWith("What happened today?");
});
