"use client";

import { useState } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ask, ASSISTANT_API, AssistantError, call, list } from "./api";
import type { Drafts } from "./drafts";

/** What a file's start looks like, when it can be shown. `more`: there is more in the file. */
export type Preview =
  | { kind: "table"; columns: string[]; rows: string[][]; more: boolean }
  | { kind: "text"; text: string; more: boolean };

export interface StoredFile {
  id: string;
  name: string;
  type: string;
  size: number;
  state: "reading" | "ready" | "failed";
  /** How much there is, or how far it has been read: "12 pages", "Reading page 2 of 6". */
  detail: string;
  projectId: string | null;
  preview: Preview | null;
}

const fileUrl = (id: string) => `${ASSISTANT_API}/files/${encodeURIComponent(id)}`;

/** The dashboard's own route: the bridge proxy reads a reply as text. */
export const downloadUrl = (id: string) => `/api/assistant/files/${encodeURIComponent(id)}`;

export const fetchFile = (id: string, signal?: AbortSignal) => call<StoredFile>(fileUrl(id), { signal });

/** `POST /api/assistant/files`, a form with `file`, and `projectId` for one a project keeps. */
export async function uploadFile(file: File, projectId?: string): Promise<StoredFile> {
  const form = new FormData();
  form.set("file", file);
  if (projectId) form.set("projectId", projectId);
  return (await (await ask("/api/assistant/files", { method: "POST", body: form })).json()) as StoredFile;
}

const notAdded = (name: string, error: unknown) => {
  const said = error instanceof AssistantError ? error.said : null;
  return `${name} was not added.${said ? ` ${said}` : ""}`;
};

/** Uploads files one by one; resolves with the reasons for those that were not taken. */
async function uploadEach(files: File[], done: (file: StoredFile) => void, projectId?: string): Promise<string | null> {
  const failures: string[] = [];
  for (const file of files) {
    try {
      done(await uploadFile(file, projectId));
    } catch (error) {
      failures.push(notAdded(file.name, error));
    }
  }
  return failures.join(" ") || null;
}

export type AttachedFile = Pick<StoredFile, "id" | "name">;

/** The files that go with a message not sent yet. Held with its words, under the same key. */
export function useAttachments(drafts: Drafts, key: string) {
  const held = () => drafts.get(key)?.files ?? [];
  const [files, setFiles] = useState<AttachedFile[]>(held);
  const [adding, setAdding] = useState<string[]>([]);
  const [problem, setProblem] = useState<string | null>(null);

  const keep = (next: AttachedFile[]) => {
    drafts.set(key, { ...(drafts.get(key) ?? { text: "" }), files: next });
    setFiles(next);
  };
  return {
    files,
    /** Names of the ones on their way. */
    adding,
    problem,
    add: async (chosen: FileList | File[]) => {
      const list = [...chosen];
      if (!list.length) return;
      const names = list.map((f) => f.name);
      setAdding((was) => [...was, ...names]);
      setProblem(null);
      const failure = await uploadEach(list, ({ id, name }) => keep([...held(), { id, name }]));
      setAdding((was) => was.filter((name) => !names.includes(name)));
      setProblem(failure);
    },
    remove: (id: string) => keep(held().filter((f) => f.id !== id)),
    /** Shows what the draft holds: nothing once sent, the same files when that failed. */
    reread: () => setFiles(held()),
  };
}
export type Attachments = ReturnType<typeof useAttachments>;

const filesKey = (projectId: string) => ["assistant", "files", projectId] as const;

export function useProjectFiles(projectId: string, active: boolean) {
  return useQuery(
    {
      queryKey: filesKey(projectId),
      queryFn: ({ signal }) => list<StoredFile>(`${ASSISTANT_API}/files?${new URLSearchParams({ projectId })}`, "files", signal),
      enabled: active,
      refetchInterval: (query) => (query.state.data?.some((f) => f.state === "reading") ? 3_000 : false),
    },
    useAppQueryClient(),
  );
}

const refreshFiles = (client: QueryClient, projectId: string) => client.invalidateQueries({ queryKey: filesKey(projectId) });

export async function addToProject(client: QueryClient, projectId: string, files: File[]): Promise<string | null> {
  const failure = await uploadEach(files, () => {}, projectId);
  await refreshFiles(client, projectId);
  return failure;
}

export async function removeFromProject(client: QueryClient, projectId: string, id: string) {
  await call(fileUrl(id), { method: "DELETE" });
  await refreshFiles(client, projectId);
}
