/**
 * What the server's routes really answer, field for field, copied from the
 * server's own tests and `docs/ASSISTANT.md` / `docs/CONNECTIONS.md`. The
 * stand-in server and the screens' tests build on these, so a field renamed
 * there is renamed here, and the screens that still read the old name fail.
 */
const AT = "2026-01-05T09:30:00+00:00";

/** crm/bridge/tests/test_assistant_router.py: `test_a_persons_own_chats`. */
export const CHAT = {
  id: "aaaaaaaa-1111-4111-8111-111111111111", title: "Late orders", projectId: null, archived: false,
  lastMessageAt: AT, createdAt: AT, updatedAt: AT,
};
/** robothor/engine/chat_store.py: `load_history_page`. */
export const ASKED = { role: "user" as const, content: "Which orders are late?", id: 1, timestamp: AT };
export const ANSWERED = { role: "assistant" as const, content: "**Three** are late.", id: 2, timestamp: AT };
/** robothor/engine/tests/test_assistant_chat.py, and "The API" in the guide for the two that carry more. */
export const DONE = { text: "Three are late.", status: "completed", messageId: 2, runId: "run-1" };
export const NOT_FINISHED = "I could not finish this answer. Please try again.";
/** robothor/engine/tests/test_model_waiting.py: before each pause while the model refuses. */
export const NOT_ANSWERING = "The AI model is not answering right now. Your question is saved. Try again in a few minutes.";
/** robothor/engine/tests/test_assistant_ask_again.py: why an answer failed, on `done` and on its message in `/messages`. */
export const DOWN = { content: NOT_ANSWERING, failed: "model_unavailable" as const };
export const BROKEN = { content: NOT_FINISHED, failed: "error" as const };
/** The same file: nothing there to ask for again. */
export const NOT_FAILED = { detail: { error: "invalid_request", message: "There is no failed answer here to ask for again.", field: null } };
export const MODEL_WAITING = { event: "model_waiting", seconds: 4 };

/** crm/bridge/tests/test_assistant_router.py: `test_projects_prompts_and_preferences`. */
export const PROJECT = { id: "dddddddd-1111-4111-8111-111111111111", name: "Move", instructions: "The budget is 900", createdAt: AT, updatedAt: AT };
export const PROMPT = { id: "99999999-1111-4111-8111-111111111111", title: "Weekly", body: "Be brief", createdAt: AT, updatedAt: AT };
export const PREFERENCES = { instructions: "", confirmChanges: true, note: "Check what matters before you use it." };

/** robothor/assistant/tests/test_files.py: `test_a_file_comes_back_as_it_went_in`. */
export const FILE = {
  id: "77777777-1111-4111-8111-111111111111", name: "late.xlsx", type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  size: 5120, state: "ready" as const, detail: "2 sheets", projectId: null, createdAt: AT,
  preview: { kind: "table" as const, columns: ["Order", "Cost"], rows: [["A-1", "3.50"]], more: false },
};
export const MADE_FILE = { kind: "file", id: FILE.id, title: FILE.name };

/** robothor/assistant/tests/test_shown.py: `test_a_set_says_what_would_be_done`. */
export const CHANGES = {
  kind: "changes" as const, id: "s1", title: "Create 1 task", app: "Tracker", account: "alice@example.com", verb: "Create", noun: { one: "task", many: "tasks" },
  columns: ["for", "due"], status: "waiting" as const,
  items: [{ id: "i1", title: "Print label", detail: "", values: ["Alice", "Tomorrow"] }],
};
/** robothor/assistant/shown.py `_item`: an app's refusal in its own words, its silence, and an outcome nobody knows. */
export const REFUSED = { outcome: "failed" as const, result: "failed" as const, error: "The order is closed." };
export const NOT_DONE = { outcome: "failed" as const, result: "failed" as const, error: "The app did not do this." };
export const UNKNOWN = { outcome: "unknown" as const, result: "failed" as const, error: "It is not known whether this was done. Look in Tracker before you ask for it again." };
export const LEFT_OUT = { outcome: "skipped" as const, result: "skipped" as const };
export const MADE = { outcome: "done" as const, result: "done" as const };
/** Approving when the sign-in has ended: robothor/engine/personal_apps.py. */
export const SIGNED_OUT = {
  detail: { error: "not_connected", message: "The sign-in to Tracker has ended. Open Your accounts, sign in to Tracker again, then ask again.", field: null },
};
/** The same file: `test_the_activity_list_says_what_was_done_and_how_it_went`. */
export const DEED = { id: "s1", at: AT, text: "Created 1 task in Tracker. 1 did not work" };

/** robothor/assistant/tests/test_handoff.py: `test_the_agent_gets_the_page_and_no_way_to_the_chat`. */
export const HAND_OFF = {
  kind: "handoff" as const, id: "88888888-1111-4111-8111-111111111111", title: "For Shipping agent", agentId: "shipping",
  text: "Chase order 1042.", files: [], status: "sent" as const, taskId: "t1",
};
export const AGENT = { id: "shipping", name: "Shipping agent" };

/** crm/bridge/routers/connections.py: `_json`. */
export const CONNECTION = { connector: "notes", name: "Notes", description: "Your own notes.", state: "connected" as const, accountLabel: "alice@example.com", scopes: ["read"], connectedAt: AT };

/** Said by the routes, and by what stands before them. */
export const REFUSAL = { detail: { error: "not_found", message: "That is not here, or you don't have access to it.", field: null } };
export const ROLE_REFUSAL = { error: "insufficient scope" };

/** robothor/engine/assistant_steps.py `step`: each as it begins, as it ends, and as it ends when it did not work. */
const step = (id: string, label: string, state: "running" | "done" | "failed") => ({ id, label, state });
export const STEPS = [
  [step("step-1", "Looking at tasks", "running"), step("step-1", "Looked at tasks", "done"), step("step-1", "Could not look at tasks", "failed")],
  [step("step-1", "Looking at what is there", "running"), step("step-1", "Looked at what is there", "done"), step("step-1", "Could not look at what is there", "failed")],
  [step("step-1", "Using Tracker", "running"), step("step-1", "Prepared a change in Tracker", "done"), step("step-1", "Could not use Tracker", "failed")],
] as const;
/** The same answer in `/messages`, with the steps that ended. */
export const ANSWERED_WITH_STEPS = { ...ANSWERED, steps: [step("step-1", "Looked at tasks", "done"), step("step-2", "Could not use Tracker", "failed")] };
