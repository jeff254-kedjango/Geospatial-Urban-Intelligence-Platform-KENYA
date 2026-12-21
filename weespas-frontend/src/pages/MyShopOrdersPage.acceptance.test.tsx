// MyShopOrdersPage — closed-shop acceptance (shop-operations.md §9.7; Owner instruction of 2026-12-20). An order
// placed while the shop was closed: the customer sees "Waiting for the shop to accept", the deadline as a clock time,
// a countdown from the SERVER's deadline (re-synced to the server's clock), and — once the server says so — that it
// was cancelled automatically, with the reason. The screen never decides the state itself: at zero it re-asks.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, screen, within } from "@testing-library/react";
import { Route, Routes } from "react-router";

vi.mock("../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../api/shopOperations")>());
});
vi.mock("../context/AuthContext", () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: "t", user: { id: "u-1" } })),
}));
vi.mock("../hooks/useCommerceSession", () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: "ctok", commerce_url: "http://c" }, isLoading: false, error: null })),
}));
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../api/shopOperations";
import type { ShopOrder, ShopOrderAcceptance } from "../api/shopOperations";
import { renderTeam } from "../test-utils/governanceHarness";
import { ORDER, page, shopOrder } from "../test-utils/shopOpsHarness";
import { deadlineClock, formatCountdown } from "../components/trade/ops/acceptanceText";
import MyShopOrdersPage from "./MyShopOrdersPage";

const mockList = vi.mocked(ops.listMyShopOrders);
const mockBaskets = vi.mocked(ops.listMyBaskets);
const mockOrder = vi.mocked(ops.getMyShopOrder);

const NOW = Date.parse("2026-12-20T09:00:00Z");
const DEADLINE = "2026-12-20T09:05:00Z";
const REASON = "The shop was closed and did not accept within 5 minutes";

function acceptance(over: Partial<ShopOrderAcceptance> = {}): ShopOrderAcceptance {
  return { state: "awaiting", deadline: DEADLINE, placed_at: "2026-12-20T09:00:00Z", window_seconds: 300,
    seconds_left: 300, evaluated_at: "2026-12-20T09:00:00Z", reason_if_expired: REASON,
    source: "Owner instruction of 2026-12-20", ...over };
}
const mine = (over: Partial<ShopOrder> = {}) => shopOrder({ allowed_transitions: ["cancelled"], acceptance: acceptance(), ...over }, "customer");
const expired = () => mine({
  fulfilment_status: "cancelled", allowed_transitions: [], acceptance: acceptance({ state: "expired", seconds_left: 0, evaluated_at: "2026-12-20T09:05:01Z" }),
  cancellation: { reason: REASON, by_role: "system", by_user_uuid: "system", at: "2026-12-20T09:05:00Z" },
});

function renderPage(path: string) {
  return renderTeam(
    <Routes>
      <Route path="/trade/orders" element={<MyShopOrdersPage />} />
      <Route path="/trade/orders/:orderId" element={<MyShopOrdersPage />} />
    </Routes>,
    path,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW });
  mockBaskets.mockResolvedValue({ baskets: [] });
});
afterEach(() => { vi.useRealTimers(); });

describe("MyShopOrdersPage — an order waiting for a closed shop's acceptance", () => {
  it("says it waits for the shop, by when, and counts down from the server's deadline", async () => {
    mockOrder.mockResolvedValue(mine());
    renderPage(`/trade/orders/${ORDER}`);
    const status = await screen.findByTestId("acceptance-status");
    expect(status).toHaveAttribute("data-state", "awaiting");
    expect(status).toHaveTextContent("Waiting for the shop to accept");
    expect(screen.getByTestId("acceptance-explainer")).toHaveTextContent(
      `The shop is closed; if it does not accept by ${deadlineClock(DEADLINE)} this order is cancelled automatically`);
    expect(screen.getByTestId("acceptance-countdown")).toHaveTextContent("5:00");
    await act(async () => { vi.advanceTimersByTime(61_000); });
    expect(screen.getByTestId("acceptance-countdown")).toHaveTextContent("3:59");
    // the customer can still withdraw it while it waits (the server lists it)
    expect(screen.getByTestId("my-order-cancel-open")).toBeInTheDocument();
  });

  it("re-syncs to the server's clock: a device 2 minutes fast still shows the server's time left", async () => {
    vi.setSystemTime(NOW + 120_000);                                       // this device runs 2 min ahead
    mockOrder.mockResolvedValue(mine({ acceptance: acceptance({ evaluated_at: "2026-12-20T09:01:00Z", seconds_left: 240 }) }));
    renderPage(`/trade/orders/${ORDER}`);
    expect(await screen.findByTestId("acceptance-countdown")).toHaveTextContent("4:00");
  });

  it("at zero it re-asks the server, and shows the automatic cancellation with its reason", async () => {
    mockOrder.mockResolvedValueOnce(mine({ acceptance: acceptance({ evaluated_at: "2026-12-20T09:04:58Z", seconds_left: 2 }) }));
    mockOrder.mockResolvedValue(expired());
    vi.setSystemTime(Date.parse("2026-12-20T09:04:58Z"));
    renderPage(`/trade/orders/${ORDER}`);
    expect(await screen.findByTestId("acceptance-countdown")).toHaveTextContent("0:02");
    await act(async () => { vi.advanceTimersByTime(2_500); });
    const status = await screen.findByText("Cancelled automatically");
    expect(mockOrder.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(status.closest("[data-testid='acceptance-status']")).toHaveAttribute("data-state", "expired");
    expect(screen.getByTestId("order-cancel-reason")).toHaveTextContent(REASON);
    expect(screen.getByTestId("order-cancellation")).toHaveTextContent("Cancelled by System");
    expect(screen.queryByTestId("my-order-cancel-open")).toBeNull();
    expect(document.body.textContent).not.toMatch(/\bpaid\b/i);
  });

  it("the list says which orders wait for the shop, and which were cancelled automatically", async () => {
    mockList.mockResolvedValue(page("items", [
      mine({ lines: null, history: null }),
      { ...expired(), id: "order-2", lines: null, history: null },
      shopOrder({ id: "order-3", lines: null, history: null }, "customer"),                  // an ordinary order
    ]));
    renderPage("/trade/orders");
    const cells = await screen.findAllByTestId("my-order-state");
    expect(cells.map((c) => c.textContent)).toEqual([
      `Waiting for the shop to accept (until ${deadlineClock(DEADLINE)})`, "Cancelled automatically", "Placed",
    ]);
    expect(within(screen.getByTestId("my-orders-table")).getAllByRole("row")).toHaveLength(4);
  });

  it("formats the countdown as m:ss, rounding up", () => {
    expect(formatCountdown(300_000)).toBe("5:00");
    expect(formatCountdown(59_001)).toBe("1:00");
    expect(formatCountdown(1)).toBe("0:01");
    expect(formatCountdown(-5)).toBe("0:00");
  });
});
