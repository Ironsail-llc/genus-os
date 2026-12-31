/**
 * What every chart shares, in the colours of the theme: the CSS variables of
 * globals.css, so a chart follows light and dark like the text around it.
 */
export const CHART_COLORS = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)", "var(--chart-4)", "var(--chart-5)"];

export const GRID = { strokeDasharray: "3 3", stroke: "var(--border)" };

export const AXIS = {
  fontSize: 12,
  stroke: "var(--muted-foreground)",
  tick: { fill: "var(--muted-foreground)" },
};

export const TOOLTIP = {
  contentStyle: {
    backgroundColor: "var(--popover)",
    border: "1px solid var(--border)",
    borderRadius: "8px",
    color: "var(--popover-foreground)",
  },
  // By default a row takes the colour of its bar or slice.
  itemStyle: { color: "var(--popover-foreground)" },
  cursor: { fill: "var(--muted)", stroke: "var(--border)" },
};
