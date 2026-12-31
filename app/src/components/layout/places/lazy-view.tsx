"use client";

import type { ReactNode } from "react";
import type { DynamicOptionsLoadingProps } from "next/dynamic";
import { ErrorBoundary } from "@/components/error-boundary";
import { isChunkLoadError } from "@/lib/chunk-load-error";
import { reloadPage } from "@/lib/reload-page";

/**
 * What stands in a view's place while its chunk downloads on first visit.
 * A failed download is rethrown so the view's boundary shows it: the app
 * router's loader throws by itself, the pages-router one hands it here.
 */
export function ViewLoading({ error }: Partial<DynamicOptionsLoadingProps>) {
  if (error) throw error;
  return (
    <div
      className="flex h-full flex-col gap-3 p-4"
      data-testid="view-loading"
      aria-busy="true"
      aria-label="Loading"
    >
      <div className="h-6 w-48 animate-pulse rounded-md bg-muted" />
      <div className="h-24 w-full max-w-3xl animate-pulse rounded-lg bg-muted/60" />
      <div className="h-24 w-full max-w-3xl animate-pulse rounded-lg bg-muted/60" />
    </div>
  );
}

/**
 * What a view that failed leaves in its place. A chunk that did not download
 * usually means the Helm was updated since this tab opened (the new build no
 * longer serves the old chunk hashes), so the way out is a reload.
 */
function ViewFailed({ chunk }: { chunk: boolean }) {
  return (
    <div
      className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center"
      data-testid="view-load-failed"
    >
      <p className="text-sm font-medium text-foreground">
        {chunk ? "This screen could not be loaded" : "This screen failed to render"}
      </p>
      <p className="max-w-sm text-xs text-muted-foreground">
        {chunk
          ? "The Helm was probably updated since this tab was opened. Reload to get the new version; nothing has been changed."
          : "Something in it threw while drawing. Reload the Helm, or pick another screen; nothing has been changed."}
      </p>
      <button
        type="button"
        onClick={reloadPage}
        data-testid="view-load-failed-reload"
        className="mt-1 rounded-md border border-border px-2.5 py-1 text-xs text-foreground hover:bg-accent"
      >
        Reload
      </button>
    </div>
  );
}

/**
 * A wall around one lazily loaded view: its chunk failing to download (or the
 * view throwing) costs that screen, not the sidebar, the chat and every other
 * view. The panel shows only while the view is the active one.
 */
export function ViewBoundary({ visible, children }: { visible: boolean; children: ReactNode }) {
  return (
    <ErrorBoundary
      fallback={(error) => (visible ? <ViewFailed chunk={isChunkLoadError(error)} /> : null)}
    >
      {children}
    </ErrorBoundary>
  );
}
