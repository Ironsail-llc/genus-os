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

/** The list beside the chat. A project's chats are on the project's own page. */
export function groupChats(chats: Chat[], now = new Date()): Array<{ label: string; chats: Chat[] }> {
  const mine = chats
    .filter((chat) => !chat.project_id && !chat.archived_at)
    .sort((a, b) => b.last_message_at.localeCompare(a.last_message_at));
  const isToday = (chat: Chat) => when(chat.last_message_at, now) === "Today";
  return [
    { label: "Today", chats: mine.filter(isToday) },
    { label: "Earlier", chats: mine.filter((chat) => !isToday(chat)) },
  ].filter((group) => group.chats.length > 0);
}
