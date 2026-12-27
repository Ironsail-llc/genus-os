/**
 * A text that is edited on a page and kept with its history: an agent's
 * standing instructions, a workflow.
 *
 * It lives below one address: GET reads the text in force, `/history` lists its
 * versions and `/history/{stamp}` reads one. A change sends the `read_stamp` of
 * the text it was made from, and one that would replace somebody else's is
 * refused with a 409. `newer` is then what the other person saved.
 *
 * What was typed is never lost: the box takes another text only while it holds
 * the one in force or the one that was just saved. Discarding is a button of its
 * own, and can be undone.
 *
 * What the text is for, and what the page says about it, is the caller's.
 */

import { useEffect, useRef, useState } from "react";

import { readBridgeReply, readRefusal, type Refusal } from "@/lib/bridge/read-reply";

export interface KeptVersion {
  /** Empty for the text in force when nobody saved it here and it is not kept yet. */
  stamp: string;
  /** Who saved it; empty when nobody did here. */
  actor: string;
  at: string;
  chars: number;
  /** Why it was saved, where that is kept. */
  reason?: string;
  /** This is the text in force, where the history says so. */
  in_force?: boolean;
}

export interface KeptText {
  text: string;
  /** Which text this is. A change sends back the one it was made from. */
  read_stamp: string;
}

/** Something that puts another text in force. */
export interface TextChange<Doc> {
  method: "PUT" | "POST" | "DELETE";
  /** What follows the text's address. */
  path?: string;
  body: Record<string, string>;
  /** The text it puts in force. */
  text: string;
  /** What the page says once it is. */
  done: (doc: Doc, alreadySaved: boolean) => string;
}

/** What went wrong. `text` is the text that was refused, if one was. */
export interface Failure extends Refusal {
  text?: string;
}

interface Kept<Doc, Version> {
  /** The text in force, as it was read here. */
  saved: Doc | null;
  /** What is in the box. */
  text: string;
  /** What was typed, once it was taken out of the box by hand. */
  discarded: string | null;
  busy: boolean;
  error: Failure | null;
  notice: string | null;
  /** What somebody else saved since the text was read here. */
  newer: Doc | null;
  historyOpen: boolean;
  /** Newest first; null until it is read. */
  history: Version[] | null;
  /** The version that is compared with the text in force. */
  compared: { stamp: string; text: string } | null;
}

const isTyped = ({ saved, text }: Kept<KeptText, unknown>) => saved !== null && text !== saved.text;

const said = (msg: string): Failure => ({ msg, line: null });

/** An answer that has no text is an empty one: it does not take the page down. */
const withText = <T extends { text: string }>(answer: T, otherwise = ""): T => ({
  ...answer,
  text: answer.text ?? otherwise,
});

/** One read: the body, or the sentence that says why there is none. */
async function read<T>(url: string, what: string): Promise<[T, null] | [null, string]> {
  try {
    const res = await fetch(url);
    return res.ok ? [(await res.json()) as T, null] : [null, await readBridgeReply(res)];
  } catch {
    return [null, `The dashboard could not reach the bridge to read ${what}.`];
  }
}

export function useKeptText<Doc extends KeptText, Version extends KeptVersion>(
  url: string,
  /** The text as the page calls it, for "could not reach the bridge to read …". */
  name: string,
  /** Whether it is on the page. It is read when it is opened, and again for another number. */
  open: boolean | number = true
) {
  const [kept, setKept] = useState<Kept<Doc, Version>>({
    saved: null,
    text: "",
    discarded: null,
    busy: false,
    error: null,
    notice: null,
    newer: null,
    historyOpen: false,
    history: null,
    compared: null,
  });
  const { saved, newer, historyOpen } = kept;
  const unsaved = isTyped(kept);
  /** How often the text was changed here: a read from before the last one is out of date. */
  const changes = useRef(0);

  function update(next: (now: Kept<Doc, Version>) => Partial<Kept<Doc, Version>>) {
    setKept((now) => ({ ...now, ...next(now) }));
  }

  useEffect(() => {
    if (!open) return;
    let live = true;
    const before = changes.current;
    void read<Doc>(url, name).then(([answer, failed]) => {
      if (!live || before !== changes.current) return;
      setKept((now) => {
        if (failed !== null) return { ...now, error: said(failed) };
        const doc = withText(answer);
        if (!isTyped(now)) {
          return { ...now, saved: doc, text: doc.text, newer: null, error: null, notice: null };
        }
        // Another text is not put under what was typed: saving that is refused then. Of the
        // same one, what is known about it may be new.
        if (doc.read_stamp !== now.saved?.read_stamp) return now;
        return { ...now, saved: doc, newer: now.newer === now.saved ? doc : now.newer };
      });
    });
    return () => {
      live = false;
    };
  }, [url, name, open]);

  // Read again with every text that is put in force, here or by somebody else.
  useEffect(() => {
    if (!open || !historyOpen) return;
    let live = true;
    void read<{ history: Version[] }>(`${url}/history`, "the history").then(([found, failed]) => {
      if (!live) return;
      setKept((now) =>
        failed === null ? { ...now, history: found.history ?? [] } : { ...now, error: said(failed) }
      );
    });
    return () => {
      live = false;
    };
  }, [url, open, historyOpen, saved, newer]);

  /** `doc` is in force now: the box follows, unless something else was typed in it. */
  const follow = (now: Kept<Doc, Version>, doc: Doc, justSaved?: string) => ({
    saved: doc,
    text: isTyped(now) && now.text !== justSaved ? now.text : doc.text,
  });

  /** Whether the text is in force now. */
  async function change({ method, path = "", body, text, done }: TextChange<Doc>) {
    const inForce = (doc: Doc, alreadySaved = false) => {
      changes.current += 1;
      update((now) => ({
        ...follow(now, doc, text),
        discarded: null,
        newer: null,
        compared: null,
        notice: done(doc, alreadySaved),
      }));
      return true;
    };
    update(() => ({ busy: true, error: null, notice: null }));
    try {
      const res = await fetch(`${url}${path}`, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, read_stamp: saved?.read_stamp ?? "" }),
      });
      const now = res.status === 409 ? await fetch(url) : null;
      if (now?.ok) {
        const doc = withText((await now.json()) as Doc);
        // A lost response and another editor saving the same text look alike here.
        if (doc.text === text) return inForce(doc, true);
        update(() => ({ newer: doc }));
      } else if (res.ok) {
        return inForce(withText((await res.json()) as Doc, text));
      } else {
        const error = { ...(await readRefusal(res)), text };
        update(() => ({ error }));
      }
    } catch {
      update(() => ({ error: said("The dashboard could not reach the bridge to save.") }));
    } finally {
      update(() => ({ busy: false }));
    }
    return false;
  }

  async function compare(stamp: string) {
    update(() => ({ error: null }));
    const [version, failed] = await read<{ text: string }>(
      `${url}/history/${encodeURIComponent(stamp)}`,
      "that version"
    );
    update(() =>
      failed === null
        ? { compared: { stamp, text: withText(version).text } }
        : { error: said(failed) }
    );
  }

  return {
    ...kept,
    unsaved,
    notice:
      kept.notice && unsaved
        ? `${kept.notice} What you typed is still in the box, not saved.`
        : kept.notice,
    type: (text: string) => update(() => ({ text, notice: null })),
    discard: () =>
      update((now) => ({
        discarded: now.text,
        text: now.saved?.text ?? "",
        error: null,
        notice: null,
      })),
    putBack: () => update((now) => ({ text: now.discarded ?? now.text, discarded: null })),
    change,
    /** Once their text was shown, a save may replace it. */
    showNewer: () => update((now) => (now.newer ? follow(now, now.newer) : {})),
    toggleHistory: () => update((now) => ({ historyOpen: !now.historyOpen })),
    compare,
    closeCompared: () => update(() => ({ compared: null })),
  };
}
