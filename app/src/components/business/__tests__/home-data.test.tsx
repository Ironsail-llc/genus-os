import { render, screen, fireEvent, act } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

/**
 * What the home screens share: one health poll behind the header, Today and the
 * generated dashboard, and quick actions that open a view. No model call.
 */

const mockPushView = vi.fn();
vi.mock("@/hooks/use-visual-state", () => ({
  useVisualState: () => ({ pushView: mockPushView }),
}));

import { DefaultDashboard } from "../default-dashboard";
import { useQuickActions } from "../quick-actions";
import { SectionError } from "../section-error";
import { useHomeMetrics } from "../use-home-metrics";

function jsonResponse(body: unknown, status = 200): Response {
  const text = JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 401 ? "Unauthorized" : "OK",
    json: async () => JSON.parse(text),
    text: async () => text,
  } as Response;
}

interface RouteOverrides {
  health?: Response;
  people?: Response;
}

function routedFetch(overrides: RouteOverrides = {}) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/health")) {
      return (
        overrides.health ??
        jsonResponse({
          status: "ok",
          services: [
            { name: "bridge", status: "healthy" },
            { name: "orchestrator", status: "healthy" },
            { name: "vision", status: "unhealthy" },
          ],
        })
      );
    }
    if (url.includes("/api/bridge/api/people")) {
      return overrides.people ?? jsonResponse({ people: [] });
    }
    if (url.includes("/api/actions/execute")) {
      const body = JSON.parse(String(init?.body ?? "{}")) as { tool?: string };
      if (body.tool === "agent_status") {
        return jsonResponse({
          data: {
            agents: [
              { name: "worker", status: "healthy" },
              { name: "helper", status: "healthy" },
              { name: "broken", status: "failed" },
            ],
          },
        });
      }
      return jsonResponse({
        data: {
          tasks: [
            { id: "1", title: "One", status: "TODO" },
            { id: "2", title: "Two", status: "IN_PROGRESS" },
            { id: "3", title: "Three", status: "REVIEW" },
            { id: "4", title: "Four", status: "DONE" },
          ],
        },
      });
    }
    return jsonResponse({});
  });
}

function Home({ onViewOpened }: { onViewOpened?: () => void }) {
  const { healthyCount, totalServices, activeTasks, agentSummary, healthFailure } = useHomeMetrics();
  const { actions, failure, run } = useQuickActions();
  return (
    <>
      <p data-testid="figures">{`${healthyCount}/${totalServices} ${activeTasks} ${agentSummary.healthy}`}</p>
      {healthFailure && <SectionError failure={healthFailure} testId="section-error-health" />}
      {failure && <SectionError failure={failure} testId="section-error-actions" />}
      {actions.map((action) => (
        <button key={action.label} onClick={() => run(action, onViewOpened)} data-testid="quick-action">
          {action.label}
        </button>
      ))}
    </>
  );
}

const renderHome = (props: { onViewOpened?: () => void } = {}) => render(<Home {...props} />);

beforeEach(() => {
  vi.stubGlobal("fetch", routedFetch());
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("home data", () => {
  it("counts healthy services, open tasks and healthy agents", async () => {
    renderHome();
    // TODO + IN_PROGRESS + REVIEW are active; DONE is not.
    await vi.waitFor(() => expect(screen.getByTestId("figures")).toHaveTextContent("2/3 3 2"));
  });

  it("names a failed health read, and keeps the last known figure beside it", async () => {
    const first = renderHome();
    await vi.waitFor(() => expect(screen.getByTestId("figures")).toHaveTextContent("2/3"));
    first.unmount();
    vi.stubGlobal("fetch", routedFetch({ health: jsonResponse({}, 401) }));
    renderHome();
    const error = await screen.findByTestId("section-error-health");
    expect(error.textContent).toMatch(/unavailable \(401\)/i);
    expect(error.textContent).toContain("/api/health");
    expect(screen.getByTestId("figures")).toHaveTextContent("2/3");
  });

  it("offers the dashboard's quick actions, and one opens its canvas view", async () => {
    renderHome();
    expect(screen.getAllByTestId("quick-action")).toHaveLength(4);
    fireEvent.click(screen.getByRole("button", { name: /show my contacts/i }));
    await vi.waitFor(() =>
      expect(mockPushView).toHaveBeenCalledWith(
        expect.objectContaining({ toolName: "render_contact_table" }),
      ),
    );
  });

  it("reports a failed quick action, and says no view opened", async () => {
    vi.stubGlobal("fetch", routedFetch({ people: jsonResponse({}, 401) }));
    const onViewOpened = vi.fn();
    renderHome({ onViewOpened });
    fireEvent.click(screen.getByRole("button", { name: /show my contacts/i }));
    const error = await screen.findByTestId("section-error-actions");
    expect(error.textContent).toMatch(/unavailable \(401\)/i);
    expect(error.textContent).toContain("/api/bridge/api/people");
    expect(onViewOpened).not.toHaveBeenCalled();
  });

  it("tells its caller once a quick action has opened its view", async () => {
    const onViewOpened = vi.fn();
    renderHome({ onViewOpened });
    fireEvent.click(screen.getByRole("button", { name: /show my contacts/i }));
    await vi.waitFor(() => expect(onViewOpened).toHaveBeenCalledTimes(1));
    expect(mockPushView).toHaveBeenCalledWith(
      expect.objectContaining({ toolName: "render_contact_table" }),
    );
  });

  it("shares one health poll with the Today panel mounted beside it", () => {
    vi.useFakeTimers();
    const fetchMock = routedFetch();
    vi.stubGlobal("fetch", fetchMock);
    const healthCalls = () =>
      fetchMock.mock.calls.filter(([input]) => String(input).includes("/api/health")).length;

    render(
      <>
        <DefaultDashboard />
        <Home />
      </>,
    );
    expect(healthCalls()).toBe(1);
    act(() => {
      vi.advanceTimersByTime(30000);
    });
    expect(healthCalls()).toBe(2);
  });

  it("pauses the health poll while the browser tab is hidden", () => {
    vi.useFakeTimers();
    const fetchMock = routedFetch();
    vi.stubGlobal("fetch", fetchMock);
    const healthCalls = () =>
      fetchMock.mock.calls.filter(([input]) => String(input).includes("/api/health")).length;
    const setHidden = (hidden: boolean) => {
      Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
    };

    const { unmount } = renderHome();
    expect(healthCalls()).toBe(1);
    try {
      act(() => setHidden(true));
      act(() => {
        vi.advanceTimersByTime(120000);
      });
      expect(healthCalls()).toBe(1);

      // Back on screen: one read straight away for a figure of unknown age.
      act(() => setHidden(false));
      expect(healthCalls()).toBe(2);
    } finally {
      unmount();
      Object.defineProperty(document, "hidden", { value: false, configurable: true });
    }
  });

  it("polls health every 30 seconds while shown, and stops once it unmounts", () => {
    vi.useFakeTimers();
    const fetchMock = routedFetch();
    vi.stubGlobal("fetch", fetchMock);
    const healthCalls = () =>
      fetchMock.mock.calls.filter(([input]) => String(input).includes("/api/health")).length;

    const { unmount } = renderHome();
    expect(healthCalls()).toBe(1);
    act(() => {
      vi.advanceTimersByTime(30000);
    });
    expect(healthCalls()).toBe(2);

    unmount();
    act(() => {
      vi.advanceTimersByTime(90000);
    });
    expect(healthCalls()).toBe(2);
  });
});
