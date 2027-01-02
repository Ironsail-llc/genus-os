"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useAppQueryClient } from "@/lib/query/query-client";
import { searchChats } from "@/lib/assistant/api";
import { linkTo, type Go } from "./go";
import { Notice } from "./notice";
import { CHAT_NAME } from "./names";

const PAUSE_MS = 250;

/** Search takes the list's place until it is closed. */
export function ChatSearch({ go, onClose }: { go: Go; onClose: () => void }) {
  const [words, setWords] = useState("");
  const [asked, setAsked] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setAsked(words.trim()), PAUSE_MS);
    return () => clearTimeout(timer);
  }, [words]);
  const found = useQuery(
    { queryKey: ["assistant", "search", asked], queryFn: ({ signal }) => searchChats(asked, signal), enabled: asked !== "" },
    useAppQueryClient(),
  );

  return (
    <div
      className="flex min-h-0 flex-1 flex-col gap-2"
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          onClose();
        }
      }}
    >
      <div className="flex items-center rounded-lg border border-input bg-card focus-within:ring-1 focus-within:ring-ring">
        <input
          type="search"
          autoFocus
          aria-label="Search your chats"
          placeholder="Search your chats"
          value={words}
          onChange={(e) => setWords(e.target.value)}
          className="h-[42px] min-w-0 flex-1 bg-transparent pl-3 text-[13px] focus:outline-none [&::-webkit-search-cancel-button]:hidden"
        />
        <button
          type="button"
          onClick={onClose}
          aria-label="Close search"
          className="flex size-[42px] shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          <X aria-hidden className="size-4" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto" aria-live="polite" aria-busy={found.isFetching}>
        {found.isError ? (
          <Notice className="px-2.5" onRetry={() => void found.refetch()}>The search did not work.</Notice>
        ) : found.data?.length === 0 ? (
          <p className="px-2.5 py-2 text-[13px] text-muted-foreground">No chat mentions that.</p>
        ) : (
          <ul>
            {found.data?.map((result) => (
              <li key={result.chat.id}>
                <a
                  {...linkTo({ chat: result.chat.id }, go)}
                  className="block rounded-lg px-2.5 py-2 text-[13px] leading-[18px] hover:bg-sidebar-accent/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <span className="block truncate font-medium">{result.chat.title || CHAT_NAME}</span>{" "}
                  <span className="line-clamp-2 text-xs text-muted-foreground">{result.snippet}</span>
                </a>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
