/** What the Assistant's routes answer. Every time is an ISO 8601 string. */

export interface Chat {
  id: string;
  /** Empty until its first message names it. */
  title: string;
  projectId: string | null;
  archived: boolean;
  /** Null until something is said in it. */
  lastMessageAt: string | null;
  createdAt: string;
}

/** Something the Assistant did on the way to an answer: "Looked at tasks". Told when it begins and when it ends, with the same id. */
export interface Step {
  id: string;
  label: string;
  state: "running" | "done" | "failed";
}

/** Something an answer made that opens on the sheet beside the chat. Each kind adds its own fields. */
export interface SheetItem {
  kind: string;
  id: string;
  title: string;
  /** How far it has got, for the kinds that wait for something. */
  status?: string;
}

export interface Message {
  /** The server's number for it; a string for one that is not stored yet. */
  id: number | string;
  role: "user" | "assistant";
  /** Markdown, for an answer. */
  content: string;
  /** The ones that ended, kept with the answer. */
  steps?: Step[];
  items?: SheetItem[];
  /** What sort of message, where it is not plain talk: how a handed-over job ended. */
  kind?: "handoff_answer";
  /** Files that came with a person's message. */
  files?: Array<{ id: string; name: string }>;
  /**
   * An answer that did not come, and why: the model did not answer, or anything
   * else. Its content is then a sentence for the person. `lost` is the screen's
   * own: nobody is writing it and it is not stored.
   */
  failed?: "model_unavailable" | "error" | "lost";
}

/** `GET /api/assistant/chats/{id}`. */
export interface ChatDetail {
  chat: Chat;
  /** One page, oldest first. */
  messages: Message[];
  /** There are messages before these. */
  hasMore: boolean;
}

export interface Project {
  id: string;
  name: string;
  instructions: string;
}

export interface Prompt {
  id: string;
  title: string;
  /** What goes into the message box. */
  body: string;
}

export interface SearchResult {
  chat: Chat;
  /** The words around the match, as plain text. */
  snippet: string;
}
