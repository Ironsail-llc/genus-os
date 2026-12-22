/**
 * A text that is edited on a page and kept with its history, such as an agent's
 * standing instructions.
 *
 * It lives below one address: GET reads the text in force, `/history` lists its
 * versions and `/history/{stamp}` reads one. A change sends the `read_stamp` of
 * the text it was made from, and one that would replace somebody else's is
 * refused with a 409. The box then keeps what was typed, and `newer` is what
 * the other person saved.
 *
 * What the text is for, and what the page says about it, is the caller's.
 */

import { useEffect, useState } from "react";

import { readBridgeReply } from "@/lib/bridge/read-reply";

export interface KeptVersion {
  /** Empty for the text in force when nobody saved it here and it is not kept yet. */
  stamp: string;
  /** Who saved it; empty when nobody did here. */
  actor: string;
  at: string;
  chars: number;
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
  done: (doc: Doc) => string;
}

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
  name: string
) {
  const [saved, setSaved] = useState<Doc | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<Version[] | null>(null);
  const [compared, setCompared] = useState<{ stamp: string; text: string } | null>(null);
  /** What somebody else saved since the text was read here. */
  const [newer, setNewer] = useState<Doc | null>(null);

  useEffect(() => {
    let live = true;
    void read<Doc>(url, name).then(([doc, failed]) => {
      if (!live) return;
      setError(failed);
      if (!doc) return;
      setSaved(doc);
      setText(doc.text ?? "");
    });
    return () => {
      live = false;
    };
  }, [url, name]);

  async function loadHistory() {
    const [found, failed] = await read<{ history: Version[] }>(`${url}/history`, "the history");
    if (found) setHistory(found.history ?? []);
    else setError(failed);
  }

  async function change({ method, path = "", body, text: next, done }: TextChange<Doc>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${url}${path}`, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, read_stamp: saved?.read_stamp ?? "" }),
      });
      if (res.status === 409) {
        const now = await fetch(url);
        if (now.ok) {
          setNewer((await now.json()) as Doc);
          if (historyOpen) void loadHistory();
          return;
        }
      }
      if (!res.ok) {
        setError(await readBridgeReply(res));
        return;
      }
      const doc = (await res.json()) as Doc;
      setSaved(doc);
      setText(doc.text ?? next);
      setCompared(null);
      setNewer(null);
      setNotice(done(doc));
      if (historyOpen) void loadHistory();
    } catch {
      setError("The dashboard could not reach the bridge to save.");
    } finally {
      setBusy(false);
    }
  }

  /** Once it was shown, a save may replace it. A box nobody typed in takes it. */
  function showNewer(doc: Doc) {
    if (text === saved?.text) setText(doc.text);
    setSaved(doc);
  }

  async function compare(stamp: string) {
    setError(null);
    const [version, failed] = await read<{ text: string }>(
      `${url}/history/${encodeURIComponent(stamp)}`,
      "that version"
    );
    if (version) setCompared({ stamp, text: version.text ?? "" });
    else setError(failed);
  }

  return {
    saved,
    text,
    type: (next: string) => {
      setText(next);
      setNotice(null);
    },
    busy,
    error,
    notice,
    change,
    newer,
    showNewer,
    history,
    historyOpen,
    toggleHistory: () => {
      setHistoryOpen(!historyOpen);
      if (!historyOpen) void loadHistory();
    },
    compared,
    compare,
    closeCompared: () => setCompared(null),
  };
}
