"use client";

/** The Assistant: the signed-in person's own chats. */
export function AssistantPlace({ visible }: { visible: boolean }) {
  return (
    <div className="h-full" hidden={!visible} data-testid="assistant-place">
      <h1 className="sr-only">Assistant</h1>
    </div>
  );
}
