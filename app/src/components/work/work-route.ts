"use client";

import { useState, useSyncExternalStore } from "react";
import { followHref, recordHref, type RecordRef } from "@/lib/records/ref";
import { isRoomId } from "@/lib/rooms/room-id";

/**
 * Where Work is, as its URL says it:
 *
 *   /?v=work&tab=workspaces|tasks|goals|sales|views
 *   /?v=work&room=<id>[&item=<id>]     a workspace, and an item in it
 *   /?v=work&tab=tasks&task=<id>       a task
 *   /?v=work&tab=views&view=<id>       a saved view
 *
 * The URL is the only copy: Work reads it whenever it is on screen, so a
 * link, Back and the shell's own navigation all land in the same place.
 */

export const WORK_TABS = ["workspaces", "tasks", "goals", "sales", "views"] as const;
export type WorkTab = (typeof WORK_TABS)[number];

export interface WorkRoute {
  tab: WorkTab;
  room?: string;
  item?: string;
  task?: string;
  view?: string;
}

const HOME: WorkRoute = { tab: "workspaces" };
const RECORD_ID = /^[\w.:-]{1,128}$/;

function tabOf(value: string | null): WorkTab {
  return WORK_TABS.find((tab) => tab === value) ?? "workspaces";
}

/** The place in Work a query string names, or null when it names another place. */
export function parseWorkRoute(search: string): WorkRoute | null {
  const params = new URLSearchParams(search);
  const view = params.get("v");
  const room = params.get("room");
  // Links from before Work existed: a workspace on the chat view, and the
  // tasks, goals and sales views.
  const oldRoomLink = view === "chat" && isRoomId(room);
  const oldView = view === "tasks" || view === "goals" || view === "sales";
  if (view !== "work" && !oldRoomLink && !oldView) return null;

  if (isRoomId(room)) {
    const item = params.get("item");
    return item && RECORD_ID.test(item) ? { tab: "workspaces", room, item } : { tab: "workspaces", room };
  }
  const tab = tabOf(oldView ? view : params.get("tab"));
  const task = params.get("task");
  if (tab === "tasks" && task && RECORD_ID.test(task)) return { tab, task };
  const saved = params.get("view");
  return tab === "views" && saved && RECORD_ID.test(saved) ? { tab, view: saved } : { tab };
}

export function workLink(route: WorkRoute): string {
  const { tab, room, item, task, view } = route;
  const record: RecordRef | null = room
    ? item
      ? { type: "review_item", id: `${room}:${item}` }
      : { type: "workspace", id: room }
    : tab === "tasks" && task
      ? { type: "task", id: task }
      : null;
  if (record) return `/${recordHref(record)}`;
  return `/?v=work&tab=${tab}${tab === "views" && view ? `&view=${encodeURIComponent(view)}` : ""}`;
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  return () => window.removeEventListener("popstate", onChange);
}

/**
 * The route while `visible`, and the last one while hidden: another place's
 * URL is not Work's to read.
 */
export function useWorkRoute(visible: boolean): WorkRoute {
  const search = useSyncExternalStore(
    subscribe,
    () => window.location.search,
    () => "",
  );
  const [seen, setSeen] = useState<{ search: string | null; route: WorkRoute }>({ search: null, route: HOME });
  if (visible && search !== seen.search) {
    const next = { search, route: parseWorkRoute(search) ?? seen.route };
    setSeen(next);
    return next.route;
  }
  return seen.route;
}

/** Goes somewhere in Work, without a page load. */
export function goToWork(route: WorkRoute): void {
  followHref(workLink(route).slice(1));
}
