"use client";

import { createContext } from "react";
import type { ShownView } from "./view-pane";

/**
 * Where a view drawn in a conversation opens: the canvas beside the main chat,
 * or the pane beside a workspace's. Null where nothing stands beside the
 * conversation; the reply then opens it over the chat.
 */
export const ShowViewContext = createContext<((view: ShownView) => void) | null>(null);
