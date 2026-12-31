/**
 * What a chart says can be read in both themes: its labels, axis, grid, legend
 * and tooltip are measured against what is really behind them on the page.
 */
import { expect, test, type Locator, type Page } from "@playwright/test";

const POINTS = ["Owner", "Creator", "Engineer", "Designer", "Buyer"].map((name, i) => ({ name, value: 21 - i * 3 }));
const CHARTS = [
  { id: "bar", component: "render_bar_chart", props: { title: "People per role", data: POINTS, dataKey: "value" } },
  { id: "line", component: "render_line_chart", props: { title: "People per week", data: POINTS, dataKey: "value" } },
  { id: "pie", component: "render_pie_chart", props: { title: "Share by role", data: POINTS } },
  { id: "card", component: "render_metric_card", props: { title: "People", value: 75, trend: "up", trendValue: "12%", description: "this week" } },
  { id: "down", component: "render_metric_card", props: { title: "Overdue", value: 3, trend: "down", trendValue: "2%", description: "this week" } },
];
/** WCAG AA for text and for the shapes that carry the figures. A grid only has to be there. */
const TEXT = 4.5;
const SHAPE = 3;
const FAINT = 1.1;

async function open(page: Page) {
  const json = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/chat/history*", (r) => r.fulfill(json({ messages: [] })));
  await page.route("**/api/chat/plan/status*", (r) => r.fulfill(json({ active: false, plan: null })));
  await page.route("**/api/chat/deep/status*", (r) => r.fulfill(json({ active: false, deep: null })));
  await page.route("**/api/health", (r) => r.fulfill(json({ status: "ok", services: [], timestamp: "2026-01-01T00:00:00Z" })));
  await page.route("**/api/actions/execute", (r) => r.fulfill(json({ data: { tasks: [], agents: [] } })));
  await page.route("**/api/events/stream*", (r) => r.abort());
  const id = "33333333-3333-4333-8333-333333333333";
  await page.route(`**/api/bridge/api/views/${id}`, (r) => r.fulfill(json({
    id, title: "Charts", visibility: "private", state: "saved", rev: 1,
    ownerId: "u", ownerName: "Sample", mine: true, canEdit: true, canSave: true,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", link: "",
    spec: { version: 1, title: "Charts", blocks: CHARTS },
  })));
  await page.goto(`/?v=chat&view=${id}`);
}

/** The lowest contrast among the elements, each against everything painted behind it. */
function contrast(of: Locator, paint: "color" | "fill" | "stroke"): Promise<number> {
  return of.evaluateAll((els, prop) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext("2d", { willReadFrequently: true })!;
    const light = () => {
      const [r, g, b] = [...ctx.getImageData(0, 0, 1, 1).data].map((v) => {
        const c = v / 255;
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const put = (color: string) => {
      ctx.fillStyle = color;
      ctx.fillRect(0, 0, 1, 1);
    };
    if (els.length === 0) throw new Error("nothing to measure");
    return Math.min(...els.map((el) => {
      put("white");
      const behind: string[] = [];
      for (let at: Element | null = el; at; at = at.parentElement) behind.unshift(getComputedStyle(at).backgroundColor);
      behind.forEach(put);
      const back = light();
      const color = getComputedStyle(el)[prop];
      if (color === "none") return 1;
      put(color);
      const front = light();
      return (Math.max(front, back) + 0.05) / (Math.min(front, back) + 0.05);
    }));
  }, paint);
}

/**
 * Measured until the chart has settled: a shape it redraws between being found
 * and being measured is off the page, has no colour, and would read as invisible.
 */
async function readable(of: Locator, paint: "color" | "fill" | "stroke", what: string, least: number) {
  await expect.soft.poll(() => contrast(of, paint), { message: what, timeout: 5_000 }).toBeGreaterThan(least);
}

for (const theme of ["light", "dark"] as const) {
  test(`every part of a chart can be seen in the ${theme} theme`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await page.setViewportSize({ width: 1440, height: 1000 });
    await open(page);
    await expect(page.locator("html")).toHaveClass(new RegExp(theme));
    const [bar, line, pie] = ["bar-chart", "line-chart", "pie-chart"].map((id) => page.getByTestId(id));

    for (const [name, chart] of [["bar", bar], ["line", line]] as const) {
      await chart.scrollIntoViewIfNeeded();
      await expect(chart.locator(".recharts-cartesian-axis-tick-value").first()).toBeVisible({ timeout: 20_000 });
      await readable(chart.locator(".recharts-cartesian-axis-tick-value"), "fill", `${name} labels`, TEXT);
      await readable(chart.locator(".recharts-cartesian-grid line"), "stroke", `${name} grid`, FAINT);
      await readable(chart.locator("line.recharts-cartesian-axis-line"), "stroke", `${name} axis`, FAINT);
    }
    await expect(bar.locator(".recharts-bar-rectangle path")).toHaveCount(POINTS.length);
    await readable(bar.locator(".recharts-bar-rectangle path"), "fill", "bars", SHAPE);
    await readable(line.locator("path.recharts-line-curve"), "stroke", "line", SHAPE);

    await pie.scrollIntoViewIfNeeded();
    await expect(pie.locator(".recharts-pie-label-text")).toHaveCount(POINTS.length, { timeout: 20_000 });
    await readable(pie.locator(".recharts-pie-label-text"), "fill", "pie labels", TEXT);
    await readable(pie.locator(".recharts-legend-item-text > *, .recharts-legend-item-text:not(:has(*))"), "color", "legend", TEXT);
    await readable(pie.locator("path.recharts-sector"), "fill", "slices", SHAPE);

    for (const [name, chart, on] of [
      ["bar", bar, ".recharts-bar-rectangle"],
      ["line", line, ".recharts-line-dot"],
      ["pie", pie, "path.recharts-sector"],
    ] as const) {
      await chart.scrollIntoViewIfNeeded();
      await chart.locator(on).nth(1).hover({ force: true });
      const tip = chart.locator(".recharts-default-tooltip");
      await expect(tip).toBeVisible();
      await readable(tip.locator(".recharts-tooltip-label:not(:empty), .recharts-tooltip-item"), "color", `${name} tooltip`, TEXT);
      await chart.screenshot({ path: test.info().outputPath(`${name}-${theme}.png`) });
    }

    const cards = page.getByTestId("metric-card");
    await readable(cards.locator("p, [data-testid=metric-value]"), "color", "a number and its trend", TEXT);
    await readable(cards.locator("p span span"), "color", "trend arrows", SHAPE);
    await cards.first().screenshot({ path: test.info().outputPath(`card-${theme}.png`) });
  });
}
