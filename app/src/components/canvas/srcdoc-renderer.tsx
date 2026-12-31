"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import DOMPurify from "isomorphic-dompurify";
import { useTheme } from "next-themes";

import { CANVAS_BASE_STYLES } from "@/lib/canvas-theme";
import { reportDashboardError } from "@/lib/dashboard/error-reporter";

interface SrcdocRendererProps {
  html: string;
}

/** Render model HTML as a read-only, isolated document with no action channel. */
export function SrcdocRenderer({ html }: SrcdocRendererProps) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(400);
  const { resolvedTheme } = useTheme();
  const srcdoc = useMemo(() => {
    const sanitized = DOMPurify.sanitize(html, {
          ADD_TAGS: [
            "svg",
            "polyline",
            "path",
            "circle",
            "rect",
            "line",
            "text",
            "g",
            "defs",
            "linearGradient",
            "stop",
          ],
          ADD_ATTR: [
            "data-testid",
            "viewBox",
            "points",
            "stroke",
            "stroke-width",
            "stroke-linecap",
            "stroke-linejoin",
            "fill",
            "d",
            "cx",
            "cy",
            "r",
            "x1",
            "y1",
            "x2",
            "y2",
            "offset",
            "stop-color",
            "stop-opacity",
            "height",
            "width",
          ],
          ALLOW_DATA_ATTR: false,
          ALLOW_UNKNOWN_PROTOCOLS: false,
          FORBID_TAGS: [
            "script",
            "iframe",
            "object",
            "embed",
            "link",
            "meta",
            "base",
            "a",
            "form",
            "input",
            "button",
            "select",
            "textarea",
            "option",
            "fieldset",
          ],
          FORBID_ATTR: ["srcdoc"],
        });

    return `<!DOCTYPE html>
<html class="${resolvedTheme === "light" ? "" : "dark"}">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; font-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none';">
  <style>
${CANVAS_BASE_STYLES}
  </style>
</head>
<body>
${sanitized}
<script>
  function reportHeight() {
    window.parent.postMessage({ type: 'srcdoc-height', height: document.body.scrollHeight }, '*');
  }
  if (document.readyState === 'complete') reportHeight();
  else window.addEventListener('load', reportHeight);
  new ResizeObserver(reportHeight).observe(document.body);
  window.onerror = function(message, source, line, column) {
    window.parent.postMessage({
      type: 'robothor:error',
      source: 'read-only-dashboard',
      message: String(message).slice(0, 500),
      details: { line: line, column: column }
    }, '*');
  };
<\/script>
</body>
</html>`;
  }, [html, resolvedTheme]);

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      const source = iframeRef.current?.contentWindow;
      if (!source || event.source !== source || event.origin !== "null") return;

      if (
        event.data?.type === "srcdoc-height" &&
        typeof event.data.height === "number" &&
        Number.isFinite(event.data.height)
      ) {
        setHeight(Math.max(200, Math.min(event.data.height + 32, 5000)));
        return;
      }
      if (event.data?.type === "robothor:error") {
        const message = String(event.data.message ?? "dashboard error").slice(0, 500);
        console.error(`[iframe-error] read-only-dashboard: ${message}`);
        reportDashboardError("iframe/read-only-dashboard", message);
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  return (
    <iframe
      ref={iframeRef}
      srcDoc={srcdoc}
      className="w-full border-0"
      style={{ height: `${height}px` }}
      sandbox="allow-scripts"
      title="Read-only generated dashboard"
      data-testid="srcdoc-renderer"
      referrerPolicy="no-referrer"
    />
  );
}
