import type { ComponentType } from "react";
import type { SheetItem } from "@/lib/assistant/types";
import { ChangesSheet } from "./changes-sheet";
import { FileSheet } from "./file-sheet";
import { HandOffSheet } from "./handoff-sheet";

export interface SheetProps {
  chatId: string;
  item: SheetItem;
  onClose: () => void;
  /** Back to the message box, to say what should be different. */
  onAskForChange: () => void;
}

export interface SheetKind {
  // Each kind narrows its item by `kind`, which is how it was found here.
  Body: ComponentType<SheetProps>;
  /** Shown by itself the moment it is made, where there is room beside the chat. */
  opensItself?: boolean;
}

/** What the sheet can show, by the item's `kind`. An item of another kind has no card. */
export const SHEETS: Record<string, SheetKind> = {
  file: { Body: FileSheet },
  changes: { Body: ChangesSheet, opensItself: true },
  handoff: { Body: HandOffSheet, opensItself: true },
};
