/**
 * One workflow's text as the engine keeps it, for the tests of its page: what
 * the routes below `/api/workflows/{id}/text` answer, and what the list of
 * workflows says about it. A text is refused when a line has lost its colon.
 */
import type {
  WorkflowTextDoc,
  WorkflowTextState,
  WorkflowVersion,
} from "../../../lib/automations/workflow-text";

/** Spaces at the end of a line and an empty line at the end: a page must keep both. */
export const SHIPPED_TEXT = `id: order-flow
name: Order flow
description: Takes in an order.${"  "}
triggers:
  - type: hook
    stream: orders
    event_type: order.created
steps:
  - id: ask
    type: agent
    agent_id: example-agent
    message: Take in the order.

`;

export const ACCOUNTS: Record<string, string> = {
  Alice: "11111111-1111-4111-8111-111111111111",
  Bob: "22222222-2222-4222-8222-222222222222",
};

export type Answer = [status: number, body: unknown];
type Kept = Omit<WorkflowVersion, "chars" | "in_force"> & { text: string; over: string };

const refused = (status: number, detail: unknown): Answer => [status, { detail }];

export const stampOf = (text: string) =>
  [...text].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) % 0xffffffff, 7).toString(16);

/** The first line where a name is not followed by its colon, counted from 1; 0 for none. */
const lineWithoutColon = (text: string) =>
  text.split("\n").findIndex((line) => /^\s*(?:- )?[a-z_]+\s+\S/.test(line)) + 1;

export class KeptWorkflow {
  edit: string | null = null;
  /** Newest first. */
  versions: Kept[] = [];
  /** The shipped text that the edit was saved over. */
  over = "";
  problems: string[] = [];
  error: WorkflowTextDoc["error"] = null;
  locked = "";

  constructor(
    readonly id: string,
    public shipped = SHIPPED_TEXT
  ) {}

  get text(): string {
    return this.edit ?? this.shipped;
  }

  /** Whether an update brought another shipped text since. */
  get newer(): boolean {
    return this.edit !== null && this.over !== this.shipped;
  }

  private keep(actor: string, reason = "", at = new Date().toISOString()) {
    const second = String(this.versions.length + 10);
    const stamp = `20261222T1905${second}.000000Z`;
    const shipped = this.edit === null;
    const over = shipped ? this.shipped : this.over;
    this.versions.unshift({ stamp, actor, at, reason, shipped, text: this.text, over });
  }

  /** Somebody saves it, on the page or in the chat. A version put back keeps its own `over`. */
  save(actor: string, text: string, reason = "", at?: string, over = this.shipped): this {
    if (text === this.text) return this;
    if (this.versions[0]?.text !== this.text) this.keep("", "", at);
    this.edit = text === this.shipped ? null : text;
    this.over = over;
    this.error = null;
    this.keep(actor, reason, at);
    return this;
  }

  /** A newer version of its plugin is installed. */
  update(shipped: string): this {
    this.shipped = shipped;
    return this;
  }

  /** The text in force is the first one, also where it is not kept: an update, or a change by hand. */
  rows(): WorkflowVersion[] {
    const shipped = this.edit === null;
    const [newest] = this.versions;
    if (!newest && shipped) return [];
    const kept = newest?.text === this.text && newest.shipped === shipped;
    const now = { stamp: "", actor: "", at: "2026-12-05T12:00:00+00:00", reason: "" };
    const versions = kept ? this.versions : [{ ...now, shipped, text: this.text }, ...this.versions];
    return versions.map(({ stamp, actor, at, reason, shipped, text }, index) => ({
      stamp,
      actor,
      at,
      reason,
      shipped,
      chars: text.length,
      in_force: index === 0,
    }));
  }

  doc(): WorkflowTextDoc {
    return {
      workflow_id: this.id,
      text: this.text,
      read_stamp: stampOf(this.text),
      edited: this.edit !== null,
      last_change: this.rows()[0] ?? null,
      shipped_text: this.shipped,
      newer_shipped: this.newer,
      problems: this.problems,
      error: this.error,
      locked: this.locked,
    };
  }

  /** Its part of `GET /api/workflows/state`. */
  inList(): WorkflowTextState {
    const [last] = this.rows();
    const { actor, at, reason } = last ?? { actor: "", at: "", reason: "" };
    return {
      edited: this.edit === null ? null : { by: ACCOUNTS[actor] ?? "", by_name: actor, at, reason },
      newer_shipped: this.newer,
      error: this.error,
      locked: this.locked,
    };
  }

  /** What `/text` and what is below it answer `actor`. */
  answer(method: string, path: string, body: Record<string, string>, actor = "Alice"): Answer {
    if (method === "GET") {
      if (path === "") return [200, this.doc()];
      if (path === "/history") return [200, { workflow_id: this.id, history: this.rows() }];
      const version = this.versions.find(({ stamp }) => path === `/history/${stamp}`);
      return version ? [200, version] : refused(404, "no such version");
    }
    if (body.read_stamp !== stampOf(this.text)) {
      return refused(409, "this workflow changed since it was read, so nothing was saved");
    }
    const restored = this.versions.find(({ stamp }) => stamp === body.version);
    const text = method === "DELETE" ? this.shipped : (restored?.text ?? body.text);
    const line = lineWithoutColon(text);
    if (line) return refused(422, [{ msg: `line ${line}: could not find expected ':'`, line }]);
    this.save(actor, text, restored && "Restored an earlier version", undefined, restored?.over);
    return [200, this.doc()];
  }
}
