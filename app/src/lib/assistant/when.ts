import type { Chat } from "./types";

const startOfDay = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());

/** "Today", "Yesterday", "Monday" within the week, then the date. */
export function when(iso: string, now = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  // Rounded: a day is not always 24 hours.
  const days = Math.round((startOfDay(now).getTime() - startOfDay(date).getTime()) / 86_400_000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return date.toLocaleDateString(undefined, { weekday: "long" });
  const year = date.getFullYear() === now.getFullYear() ? undefined : "numeric";
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short", year });
}

/** When a chat was last used. */
export const usedAt = (chat: Chat) => chat.lastMessageAt ?? chat.createdAt;

export const latestFirst = (a: Chat, b: Chat) => usedAt(b).localeCompare(usedAt(a));

/** The list beside the chat. A project's chats are on the project's own page. */
export function groupChats(chats: Chat[], now = new Date()): Array<{ label: string; chats: Chat[] }> {
  const mine = chats
    .filter((chat) => !chat.projectId && !chat.archived)
    .sort(latestFirst);
  const isToday = (chat: Chat) => when(usedAt(chat), now) === "Today";
  return [
    { label: "Today", chats: mine.filter(isToday) },
    { label: "Earlier", chats: mine.filter((chat) => !isToday(chat)) },
  ].filter((group) => group.chats.length > 0);
}
