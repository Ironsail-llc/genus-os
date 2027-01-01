import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { MobileTabBar } from "../mobile-tab-bar";

function renderBar(overrides: Partial<React.ComponentProps<typeof MobileTabBar>> = {}) {
  const props: React.ComponentProps<typeof MobileTabBar> = {
    activePlace: "chat",
    onNavigate: vi.fn(),
    badges: {},
    role: "owner",
    navContext: {},
    ...overrides,
  };
  return { props, ...render(<MobileTabBar {...props} />) };
}

const buttons = () => [...screen.getByTestId("mobile-tab-bar").querySelectorAll("button")];

describe("MobileTabBar", () => {
  it("shows the same places as the sidebar, the Assistant first", () => {
    renderBar();
    expect(buttons().map((t) => t.getAttribute("data-testid"))).toEqual([
      "mobile-tab-assistant",
      "mobile-tab-chat",
      "mobile-tab-inbox",
      "mobile-tab-work",
      "mobile-tab-records",
      "mobile-tab-agents",
      "mobile-tab-admin",
    ]);
  });

  it("shows a member only what they may open", () => {
    renderBar({ role: "member" });
    expect(buttons().map((t) => t.textContent)).toEqual(["Assistant", "Agent chat", "Inbox", "Work", "Records", "Agents"]);
  });

  it("is a labelled nav landmark that clears a phone's home indicator", () => {
    renderBar();
    const nav = screen.getByTestId("mobile-tab-bar");
    expect(nav.tagName).toBe("NAV");
    expect(nav).toHaveAttribute("aria-label");
    expect(nav.className).toContain("safe-area-bottom");
  });

  it("marks the open place", () => {
    renderBar({ activePlace: "agents" });
    expect(screen.getByTestId("mobile-tab-agents")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("mobile-tab-agents").className).toContain("text-primary");
    expect(screen.getByTestId("mobile-tab-chat")).not.toHaveAttribute("aria-current");
    expect(screen.getByTestId("mobile-tab-chat").className).toContain("text-muted-foreground");
  });

  it("keeps 44px touch targets", () => {
    renderBar();
    for (const tab of buttons()) {
      expect(tab.className).toContain("min-w-[44px]");
      expect(tab.className).toContain("min-h-[44px]");
    }
  });

  it("goes to a place in one tap, Admin included", () => {
    const { props } = renderBar();
    fireEvent.click(screen.getByTestId("mobile-tab-admin"));
    expect(props.onNavigate).toHaveBeenCalledWith("admin");
  });

  it("badges a place with what waits there", () => {
    renderBar({ badges: { inbox: 3, work: 5, agents: 0 } });
    expect(screen.getByTestId("badge-inbox").textContent).toBe("3");
    expect(screen.getByTestId("badge-work").textContent).toBe("5");
    expect(screen.queryByTestId("badge-agents")).toBeNull();
  });
});
