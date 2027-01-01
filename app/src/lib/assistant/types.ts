/**
 * What the Assistant's routes answer. Names follow the tables behind them, and
 * every time is an ISO 8601 string.
 */

/** `GET /api/assistant/chats` → `{ chats: Chat[] }`, newest first. */
export interface Chat {
  id: string;
  /** Empty until the server has named it. */
  title: string;
  project_id: string | null;
  archived_at: string | null;
  last_message_at: string;
}

/** Something the Assistant did on the way to an answer: "Looked at 214 orders". */
export interface Step {
  id: string;
  label: string;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  /** Markdown, for an answer. */
  content: string;
  created_at: string;
  steps?: Step[];
  /** An answer that did not finish; `content` holds what there was. */
  failed?: boolean;
  /** Why, in words for the person. */
  error?: string;
}

/** `GET /api/assistant/chats/{id}`. */
export interface ChatDetail {
  chat: Chat;
  /** Oldest first. */
  messages: Message[];
  /** The answer being written, which `/stream` follows; null when there is none. */
  running: string | null;
}

/** `POST /api/assistant/chats/{id}/messages`. */
export interface NewMessage {
  text: string;
  /** The same id sent twice is one message. */
  request_id: string;
}
export interface SentMessage {
  message: Message;
  running: string;
}

export interface Project {
  id: string;
  name: string;
  instructions: string;
}

export interface Prompt {
  id: string;
  text: string;
  /** What it needs: "Paste the text", or the app it uses. */
  hint?: string;
}

export interface SearchResult {
  chat_id: string;
  title: string;
  /** The words around the match, as plain text. */
  snippet: string;
  last_message_at: string;
}
