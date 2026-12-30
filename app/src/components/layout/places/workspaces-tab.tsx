"use client";

import { SurfaceBoundary } from "@/components/surface-boundary";
import { RoomRailHeader } from "@/components/rooms/new-in-workspaces";
import { ROOM_SLOTS_WITH_CONTROLS } from "@/components/rooms/room-controls-lazy";
import { RoomRail } from "@/components/rooms/room-rail";
import { HUB_ROOM_SLOTS } from "@/components/rooms/room-sections";
import { RoomView } from "@/components/rooms/room-view";
import { useShell } from "./shell-context";

const SLOTS = { ...ROOM_SLOTS_WITH_CONTROLS, ...HUB_ROOM_SLOTS };

/**
 * The workspaces list, and the one that is open beside it. Below desktop width
 * the list has the whole width until one is opened, then folds to a button
 * above it.
 */
export function WorkspacesTab({ visible }: { visible: boolean }) {
  const { rooms, route, openRoom, screenSize } = useShell();
  const open = visible ? route.room : undefined;
  const desktop = screenSize === "desktop";
  return (
    <div
      className={`h-full min-h-0 ${desktop ? "" : "flex-col"} ${open || desktop ? "" : "[&>aside]:w-full [&>aside]:flex-1"}`}
      style={{ display: visible ? "flex" : "none" }}
      data-testid="workspaces-tab"
    >
      <RoomRail
        rooms={rooms.rooms}
        // Null would mark "Main conversation" as the open one; here it is a way to Chat.
        activeRoomId={open ?? ""}
        onSelect={openRoom}
        isLoading={rooms.isLoading}
        error={rooms.error}
        collapsed={Boolean(open) && !desktop}
        header={
          <RoomRailHeader
            rooms={rooms.rooms}
            activeRoomId={open ?? null}
            onSelect={openRoom}
            isLoading={rooms.isLoading}
            error={rooms.error}
          />
        }
      />
      {open ? (
        <div className="min-h-0 min-w-0 flex-1">
          <SurfaceBoundary name="Workspace">
            <RoomView
              key={open}
              roomId={open}
              onLeave={() => openRoom(null)}
              markRead={rooms.markRead}
              slots={SLOTS}
            />
          </SurfaceBoundary>
        </div>
      ) : (
        desktop && (
          <div className="flex min-w-0 flex-1 flex-col items-center justify-center gap-1 p-6 text-center">
            <p className="text-sm font-medium text-foreground">Pick a workspace</p>
            <p className="max-w-sm text-xs text-muted-foreground">
              Open one from the list, or start a new one for a report, a task or an agent.
            </p>
          </div>
        )
      )}
    </div>
  );
}
