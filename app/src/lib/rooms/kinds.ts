import { BarChart3, Bot, ClipboardCheck, ListChecks, MessageSquare, type LucideIcon } from "lucide-react";
import { ROOM_GROUP_LABELS, ROOM_KIND_LABELS } from "./labels";

/*
 * The kinds as a list shows them. Read by plain string, so a kind the bridge
 * learned before this build is still listed, under a sensible name, instead
 * of dropped.
 */

const ORDER = ["review", "report", "agent", "task"];
const ICONS: Record<string, LucideIcon> = {
  review: ClipboardCheck,
  report: BarChart3,
  agent: Bot,
  task: ListChecks,
};
const GROUPS: Record<string, string> = { review: "Review lists", ...ROOM_GROUP_LABELS };
const NAMES: Record<string, string> = { review: "Review list", ...ROOM_KIND_LABELS };

/** The kinds present, known ones first in their usual order. */
export function kindsOf(rooms: ReadonlyArray<{ kind: string }>): string[] {
  const rank = (kind: string) => (ORDER.includes(kind) ? ORDER.indexOf(kind) : ORDER.length);
  return [...new Set(rooms.map((room) => room.kind))].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

const OTHER = "Other";
export const kindGroupLabel = (kind: string): string => GROUPS[kind] ?? OTHER;
export const kindLabel = (kind: string): string => NAMES[kind] ?? OTHER;
export const kindIcon = (kind: string): LucideIcon => ICONS[kind] ?? MessageSquare;
