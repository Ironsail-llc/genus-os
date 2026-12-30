"use client";

import { createContext } from "react";
import { roomLink } from "@/lib/rooms/room-id";

/**
 * Where "open this workspace" leads from here. The chat view unless a place
 * that hosts workspaces itself says otherwise, so a workspace opened, made or
 * duplicated inside that place stays in it.
 */
export const RoomLinkContext = createContext<(roomId: string) => string>(roomLink);
