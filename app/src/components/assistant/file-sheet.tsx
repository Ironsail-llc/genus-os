"use client";

import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { ChatMarkdown } from "@/components/chat/chat-markdown";
import { Button } from "@/components/ui/button";
import { downloadUrl, fetchFile, type Preview } from "@/lib/assistant/files";
import { useAppQueryClient } from "@/lib/query/query-client";
import { Notice } from "./notice";
import { SheetBody, SheetHead } from "./sheet";
import type { SheetProps } from "./sheet-kinds";

/** A file: the start of it, and a way to keep it. */
export function FileSheet({ item }: SheetProps) {
  const file = useQuery(
    { queryKey: ["assistant", "file", item.id], queryFn: ({ signal }) => fetchFile(item.id, signal) },
    useAppQueryClient(),
  );
  const preview = file.data?.preview;
  return (
    <>
      <SheetHead title={item.title} sub={file.data?.detail}>
        <Button asChild variant="outline" className="h-11 rounded-[9px] bg-card">
          <a href={downloadUrl(item.id)} download>
            <Download aria-hidden />
            Download
          </a>
        </Button>
      </SheetHead>
      <SheetBody className={preview?.kind === "table" ? "md:px-2.5" : undefined}>
        {file.isError ? (
          <Notice onRetry={() => void file.refetch()}>This file could not be loaded.</Notice>
        ) : file.isPending ? (
          <div role="status" aria-label="Loading this file" className="h-40 animate-pulse rounded-lg bg-muted" />
        ) : preview ? (
          <>
            <Shown preview={preview} />
            {preview.more && (
              <p className="py-3 text-[13px] text-muted-foreground md:px-3">This is the start of the file. Download it to see the rest.</p>
            )}
          </>
        ) : (
          <p className="text-muted-foreground">This file cannot be shown here. Download it to open it.</p>
        )}
      </SheetBody>
    </>
  );
}

function Shown({ preview }: { preview: Preview }) {
  if (preview.kind === "text" && preview.format === "markdown") {
    return <div className="max-w-[70ch] pb-4 pt-3 md:pt-1 [&_.prose]:text-foreground"><ChatMarkdown content={preview.text} /></div>;
  }
  if (preview.kind === "text") return <div className="max-w-[70ch] whitespace-pre-wrap break-words pb-4">{preview.text}</div>;
  return (
    <table className="w-full border-collapse">
      <thead>
        <tr className="border-b border-border text-left text-[13px] text-muted-foreground [&>th]:px-3 [&>th]:py-2.5 [&>th]:font-medium">
          {preview.columns.map((column, n) => <th key={n}>{column}</th>)}
        </tr>
      </thead>
      <tbody>
        {preview.rows.map((row, n) => (
          <tr key={n} className="border-b border-border">
            {row.map((cell, c) => <td key={c} className="px-3 py-2.5 align-top">{cell}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
