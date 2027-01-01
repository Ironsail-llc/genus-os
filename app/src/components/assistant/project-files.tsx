"use client";

import { useState } from "react";
import { FileText, Plus, X } from "lucide-react";
import { addToProject, removeFromProject, useProjectFiles } from "@/lib/assistant/files";
import { useAppQueryClient } from "@/lib/query/query-client";
import { cn } from "@/lib/utils";
import { FileButton } from "./attach";
import { Notice } from "./notice";

/** The files every chat in a project can read. */
export function ProjectFiles({ projectId, active }: { projectId: string; active: boolean }) {
  const client = useAppQueryClient();
  const files = useProjectFiles(projectId, active);
  const [adding, setAdding] = useState(0);
  const [problem, setProblem] = useState<string | null>(null);

  const add = async (chosen: File[]) => {
    if (!chosen.length) return;
    setAdding((n) => n + chosen.length);
    setProblem(await addToProject(client, projectId, chosen));
    setAdding((n) => n - chosen.length);
  };
  const remove = async (id: string, name: string) => {
    setProblem(null);
    try {
      await removeFromProject(client, projectId, id);
    } catch {
      setProblem(`${name} was not removed.`);
    }
  };
  return (
    <section aria-label="It always knows" className="mb-[22px]">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-base font-semibold">It always knows</h2>
        <FileButton onFiles={(chosen) => void add(chosen)} className="h-11 rounded-[9px] border border-input bg-card px-[15px]">
          <Plus aria-hidden />
          Add files
        </FileButton>
      </div>
      {files.isError ? (
        <Notice onRetry={() => void files.refetch()}>This project&apos;s files could not be loaded.</Notice>
      ) : files.isPending ? (
        <div role="status" aria-label="Loading this project's files" className="h-12 animate-pulse rounded-lg bg-muted" />
      ) : files.data.length === 0 ? (
        <p className="border-t border-border py-3 text-sm text-muted-foreground">No files yet.</p>
      ) : (
        <ul className="border-b border-border">
          {files.data.map((file) => (
            <li key={file.id} className="flex items-center gap-2.5 border-t border-border text-sm">
              <FileText aria-hidden className="size-4 shrink-0 text-muted-foreground" />
              <span className="min-w-0 truncate py-[13px] font-medium">{file.name}</span>
              <span
                className={cn(
                  "ml-auto shrink-0 text-[13px] text-muted-foreground",
                  file.state === "reading" && "text-[color-mix(in_oklch,var(--warning),var(--foreground)_35%)]",
                  file.state === "failed" && "text-destructive",
                )}
              >
                {file.detail}
              </span>
              <button
                type="button"
                aria-label={`Remove ${file.name}`}
                onClick={() => void remove(file.id, file.name)}
                className="flex size-8 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:text-foreground focus:outline-none focus-visible:ring-1 focus-visible:ring-ring [@media(pointer:coarse)]:size-11"
              >
                <X aria-hidden className="size-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}
      {adding > 0 && (
        <p role="status" className="pt-2 text-[13px] text-muted-foreground">Adding {adding} {adding === 1 ? "file" : "files"}</p>
      )}
      {problem && <Notice className="pt-2">{problem}</Notice>}
    </section>
  );
}
