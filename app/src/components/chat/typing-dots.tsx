/** An answer is on its way and has no words yet. */
export function TypingDots() {
  return (
    <div className="flex items-center gap-1.5 py-1">
      <span className="typing-dot" />
      <span className="typing-dot" />
      <span className="typing-dot" />
    </div>
  );
}
