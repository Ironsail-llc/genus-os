import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { ComposerTextarea, fileDropProps } from "../composer-textarea";
import { TypingDots } from "../typing-dots";

const file = new File(["x"], "notes.txt", { type: "text/plain" });

function setup() {
  const onSend = vi.fn();
  const onFiles = vi.fn();
  render(<ComposerTextarea aria-label="Message" onSend={onSend} onFiles={onFiles} />);
  return { onSend, onFiles, box: screen.getByLabelText("Message") };
}

describe("ComposerTextarea", () => {
  it("sends on Enter and leaves Shift+Enter to the text", () => {
    const { onSend, box } = setup();
    expect(fireEvent.keyDown(box, { key: "Enter", shiftKey: true })).toBe(true);
    expect(onSend).not.toHaveBeenCalled();
    expect(fireEvent.keyDown(box, { key: "Enter" })).toBe(false);
    expect(onSend).toHaveBeenCalledOnce();
  });

  it("takes pasted files only when the paste carries no text", () => {
    const { onFiles, box } = setup();
    fireEvent.paste(box, { clipboardData: { files: [file], types: ["text/plain", "Files"] } });
    expect(onFiles).not.toHaveBeenCalled();
    fireEvent.paste(box, { clipboardData: { files: [file], types: ["Files"] } });
    expect(onFiles).toHaveBeenCalledWith([file]);
  });
});

describe("fileDropProps", () => {
  it("takes dropped files, and nothing else", () => {
    const onFiles = vi.fn();
    render(<div data-testid="zone" {...fileDropProps(onFiles)} />);
    const zone = screen.getByTestId("zone");
    expect(fireEvent.dragOver(zone, { dataTransfer: { types: ["text/plain"] } })).toBe(true);
    expect(fireEvent.dragOver(zone, { dataTransfer: { types: ["Files"] } })).toBe(false);
    fireEvent.drop(zone, { dataTransfer: { files: [] } });
    expect(onFiles).not.toHaveBeenCalled();
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(onFiles).toHaveBeenCalledWith([file]);
  });
});

describe("TypingDots", () => {
  it("draws three dots", () => {
    const { container } = render(<TypingDots />);
    expect(container.querySelectorAll(".typing-dot")).toHaveLength(3);
  });
});
