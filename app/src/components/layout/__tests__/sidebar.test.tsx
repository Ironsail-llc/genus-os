import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { Sidebar } from "../sidebar";

function renderSidebar(overrides: Partial<React.ComponentProps<typeof Sidebar>> = {}) {
  const props: React.ComponentProps<typeof Sidebar> = {
    activePlace: "chat",
    onNavigate: vi.fn(),
    badges: {},
    role: "owner",
    navContext: {},
    ...overrides,
  };
  return { props, ...render(<Sidebar {...props} />) };
}

const entries = () =>
  [...screen.getByTestId("sidebar").querySelectorAll('[data-testid^="nav-"]')].map((e) => e.textContent);

describe("Sidebar", () => {
  it("is a labelled nav landmark with the brand lockup", () => {
    renderSidebar();
    const nav = screen.getByTestId("sidebar");
    expect(nav.tagName).toBe("NAV");
    expect(nav).toHaveAttribute("aria-label");
    expect(screen.getByTestId("sidebar-bolt")).toHaveTextContent(/Genus\s*OS/);
  });

  it("lists the five places, then Admin", () => {
    renderSidebar();
    expect(entries()).toEqual(["Chat", "Inbox", "Work", "Records", "Agents", "Admin"]);
  });

  it("offers a member Records and no Admin, and keeps Status", () => {
    renderSidebar({ role: "member" });
    expect(entries()).toEqual(["Chat", "Inbox", "Work", "Records", "Agents", "Status"]);
  });

  it("marks the open place with aria-current and the accent", () => {
    renderSidebar({ activePlace: "work" });
    const work = screen.getByTestId("nav-work");
    expect(work).toHaveAttribute("aria-current", "page");
    expect(work.className).toContain("bg-primary/10");
    expect(screen.getByTestId("nav-chat")).not.toHaveAttribute("aria-current");
  });

  it("navigates on click", () => {
    const { props } = renderSidebar();
    fireEvent.click(screen.getByTestId("nav-agents"));
    expect(props.onNavigate).toHaveBeenCalledWith("agents");
  });

  it("badges a place with what waits there, capped at 99+, and nothing at zero", () => {
    renderSidebar({ badges: { inbox: 2, work: 0, agents: 120 } });
    expect(screen.getByTestId("badge-inbox").textContent).toBe("2");
    expect(screen.getByTestId("badge-agents").textContent).toBe("99+");
    expect(screen.queryByTestId("badge-work")).toBeNull();
  });

  it("offers the chat panel toggle only where there is a panel to toggle", () => {
    const onChatToggle = vi.fn();
    const { rerender, props } = renderSidebar();
    expect(screen.queryByTestId("chat-panel-toggle")).toBeNull();
    rerender(<Sidebar {...props} chatOpen onChatToggle={onChatToggle} />);
    const toggle = screen.getByTestId("chat-panel-toggle");
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(toggle.className).toContain("bg-primary/10");
    fireEvent.click(toggle);
    expect(onChatToggle).toHaveBeenCalledOnce();
  });
});
