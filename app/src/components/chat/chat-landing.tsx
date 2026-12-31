"use client";

import type { ReactNode } from "react";

/**
 * What the chat shows before the first message when it has the page to itself:
 * what the shell puts there (Today), then prompts to start from. A chip hands
 * its text to the composer, which stays below. No model call.
 */
export function ChatLanding({
  suggestedPrompts,
  onPrompt,
  children,
}: {
  suggestedPrompts: string[];
  onPrompt: (prompt: string) => void;
  children?: ReactNode;
}) {
  return (
    <div className="space-y-6 py-2 md:py-8" data-testid="chat-landing">
      {children}
      <div className="flex flex-wrap gap-2">
        {suggestedPrompts.map((prompt) => (
          <button
            key={prompt}
            onClick={() => onPrompt(prompt)}
            className="text-xs px-3 py-2 md:py-1.5 rounded-full border border-border text-muted-foreground hover:text-foreground hover:bg-accent transition-colors min-h-[44px] md:min-h-0"
            data-testid="suggested-prompt"
          >
            {prompt}
          </button>
        ))}
      </div>
    </div>
  );
}
