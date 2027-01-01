"use client";

import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useAppQueryClient } from "@/lib/query/query-client";
import { ask, ASSISTANT_API, AssistantError, call, list } from "./api";
import { FILE_TOO_LARGE, MAX_FILE_BYTES } from "./file-limit";
import { noAnswer } from "./look-again";
import { redraft, useDraft, type Draft, type Drafts } from "./drafts";

/** What a file's start looks like, when it can be shown. `more`: there is more in the file. */
export type Preview =
  | { kind: "table"; columns: string[]; rows: string[][]; more: boolean }
  | { kind: "text"; text: string; more: boolean; /** Plain text when it is not said. */ format?: "markdown" | "text" };

export interface StoredFile {
  id: string;
  name: string;
  type: string;
  size: number;
  state: "ready" | "failed";
  /** How much there is, or why it cannot be read: "12 pages", "Password-protected". */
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

const notAdded = (name: string, error: unknown, projectId?: string) => {
  // One for a message is added by this screen; what a project holds is for the list to show.
  if (projectId && noAnswer(error)) return `There was no answer, so ${name} may have been added. Look before you try again.`;
  const said = error instanceof AssistantError ? error.said : null;
  return `${name} was not added.${said ? ` ${said}` : ""}`;
};

/** Uploads files one by one; resolves with the reasons for those that were not taken. */
async function uploadEach(files: File[], done: (file: StoredFile) => void, projectId?: string): Promise<string | null> {
  const failures: string[] = [];
  for (const file of files) {
    if (file.size > MAX_FILE_BYTES) {
      failures.push(`${file.name} was not added. ${FILE_TOO_LARGE}`);
      continue;
    }
    try {
      done(await uploadFile(file, projectId));
    } catch (error) {
      failures.push(notAdded(file.name, error, projectId));
    }
  }
  return failures.join(" ") || null;
}

export type AttachedFile = Pick<StoredFile, "id" | "name">;

const NONE: never[] = [];

/** The files that go with a message not sent yet. Held with its words, under the same key. */
export function useAttachments(drafts: Drafts, key: string) {
  const held = () => drafts.get(key);
  const draft = useDraft(drafts, key);
  const change = (changes: Partial<Draft>) => redraft(drafts, key, changes);
  return {
    files: draft?.files ?? NONE,
    /** Names of the ones on their way. */
    adding: draft?.adding ?? NONE,
    problem: draft?.filesProblem ?? null,
    add: async (chosen: FileList | File[]) => {
      const list = [...chosen];
      if (!list.length) return;
      change({ adding: [...(held()?.adding ?? []), ...list.map((f) => f.name)], filesProblem: null });
      const failure = await uploadEach(list, ({ id, name }) => change({ files: [...(held()?.files ?? []), { id, name }] }));
      const adding = [...(held()?.adding ?? [])];
      for (const { name } of list) if (adding.includes(name)) adding.splice(adding.indexOf(name), 1);
      change({ adding, filesProblem: failure });
    },
    remove: (id: string) => change({ files: held()?.files?.filter((f) => f.id !== id) }),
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
