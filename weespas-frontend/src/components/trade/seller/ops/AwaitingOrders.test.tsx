// The shop's Orders section — closed-shop acceptance (shop-operations.md §9.7; Owner instruction of 2026-12-20).
// Orders placed while the shop is closed are shown FIRST, each with a countdown to the server's deadline and the two
// actions the existing permissions allow: Accept (the fulfilment move placed → accepted) and Decline (the
// cancellation with a reason). What happens when time runs out is stated. A refusal after the deadline is shown.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../../api/shopOperations";
import type { PermissionsMineOut } from "../../../../api/governance";
import type { ShopOrder, ShopOrderAcceptance, ShopOrdersPage } from "../../../../api/shopOperations";
import { MANAGER, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { ORDER, opsPermissions, opsRefusal, page, shopOrder } from "../../../../test-utils/shopOpsHarness";
import { deadlineClock } from "../../ops/acceptanceText";
import ShopOrdersPanel from "./ShopOrdersPanel";

const mockList = vi.mocked(ops.listShopOrders);
const mockOrder = vi.mocked(ops.getShopOrder);
const mockMove = vi.mocked(ops.moveShopOrder);
const mockCancel = vi.mocked(ops.cancelShopOrder);
const mockBaskets = vi.mocked(ops.listShopBaskets);

const NOW = Date.parse("2026-12-20T09:01:00Z");
const DEADLINE = "2026-12-20T09:05:00Z";

function acceptance(over: Partial<ShopOrderAcceptance> = {}): ShopOrderAcceptance {
  return { state: "awaiting", deadline: DEADLINE, placed_at: "2026-12-20T09:00:00Z", window_seconds: 300, seconds_left: 240,
    evaluated_at: "2026-12-20T09:01:00Z", reason_if_expired: "The shop was closed and did not accept within 5 minutes",
    source: "Owner instruction of 2026-12-20", ...over };
}
const waiting = (over: Partial<ShopOrder> = {}) => shopOrder({
  lines: null, history: null, buyer_name: "Amina", allowed_transitions: ["accepted", "cancelled"], acceptance: acceptance(), ...over,
});

function renderPanel(mine: PermissionsMineOut = opsPermissions("manager"), awaiting: ShopOrdersPage = page("items", [waiting()])) {
  mockList.mockImplementation(async (_s, _shop, q) => (q?.awaiting ? awaiting : page("items", [waiting()])));
  return renderTeam(<ShopOrdersPanel session={SESSION} shopId={SHOP} mine={mine} me={MANAGER} />);
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW });
  mockBaskets.mockResolvedValue({ baskets: [] });
  mockOrder.mockResolvedValue(waiting({ lines: [], history: [] }));
});
afterEach(() => { vi.useRealTimers(); });

describe("ShopOrdersPanel — orders waiting for the shop's acceptance", () => {
  it("asks the shop's awaiting orders and shows them first, with the countdown and what happens at zero", async () => {
    renderPanel();
    const queue = await screen.findByTestId("awaiting-orders");
    expect(mockList).toHaveBeenCalledWith(SESSION, SHOP, { awaiting: true, limit: 50 });
    expect(queue).toHaveTextContent("Waiting for your acceptance (1)");
    const card = within(screen.getByTestId("awaiting-order"));
    expect(card.getByTestId("acceptance-countdown")).toHaveTextContent("4:00");
    expect(card.getByTestId("acceptance-explainer")).toHaveTextContent(
      `If nobody accepts it by ${deadlineClock(DEADLINE)}, it is cancelled automatically, its stock is released and the customer is told.`);
    expect(card.getByText("Amina")).toBeInTheDocument();
    // the queue comes before the full list of orders
    const table = await screen.findByTestId("shop-orders-table");
    expect(queue.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(table).getAllByTestId("shop-order-row")[0]).toHaveTextContent(`Needs your acceptance by ${deadlineClock(DEADLINE)}`);
  });

  it("Accept sends the existing fulfilment move placed → accepted", async () => {
    mockMove.mockResolvedValue(waiting({ fulfilment_status: "accepted", acceptance: acceptance({ state: "accepted" }), allowed_transitions: ["prepared", "cancelled"] }));
    renderPanel();
    fireEvent.click(await screen.findByTestId("awaiting-accept"));
    await waitFor(() => expect(mockMove).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "accepted", undefined));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Order accepted. It continues as a normal order."));
  });

  it("Decline needs a reason and sends the existing cancellation; the customer is told", async () => {
    mockCancel.mockResolvedValue(waiting({ fulfilment_status: "cancelled", acceptance: acceptance({ state: "declined" }) }));
    renderPanel();
    fireEvent.click(await screen.findByTestId("awaiting-decline-open"));
    const reason = screen.getByTestId("awaiting-decline-reason");
    expect(reason).toHaveFocus();
    expect(screen.getByTestId("awaiting-decline-confirm")).toBeDisabled();
    fireEvent.change(reason, { target: { value: "Closed for stock-taking" } });
    fireEvent.click(screen.getByTestId("awaiting-decline-confirm"));
    await waitFor(() => expect(mockCancel).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "Closed for stock-taking"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Order declined. The customer has been told."));
  });

  it("an acceptance after the deadline: the server's refusal is shown in place", async () => {
    mockMove.mockRejectedValue(opsRefusal(409, "acceptance-window-closed"));
    renderPanel();
    fireEvent.click(await screen.findByTestId("awaiting-accept"));
    expect(await within(screen.getByTestId("awaiting-order")).findByText(/Nothing was changed/)).toBeInTheDocument();
  });

  it("a member whose role does not include accepting or declining sees no buttons, and is told", async () => {
    renderPanel(opsPermissions("staff", { [ops.OPS_PERMISSION.orderRead]: "allowed" }));
    const card = within(await screen.findByTestId("awaiting-order"));
    expect(card.queryByTestId("awaiting-accept")).toBeNull();
    expect(card.queryByTestId("awaiting-decline-open")).toBeNull();
    expect(card.getByText(/does not include accepting or declining/)).toBeInTheDocument();
  });

  it("nothing waiting: no queue; an order the server does not call awaiting is never shown there", async () => {
    renderPanel(opsPermissions("manager"), page("items", [waiting({ acceptance: acceptance({ state: "accepted" }) })]));
    await screen.findByTestId("shop-orders-table");
    expect(screen.queryByTestId("awaiting-orders")).toBeNull();
  });

  it("at zero the queue re-asks the server", async () => {
    renderPanel(opsPermissions("manager"), page("items", [waiting({ acceptance: acceptance({ evaluated_at: "2026-12-20T09:04:59Z", seconds_left: 1 }) })]));
    vi.setSystemTime(Date.parse("2026-12-20T09:04:59Z"));
    await screen.findByTestId("awaiting-orders");
    const before = mockList.mock.calls.filter((c) => c[2]?.awaiting).length;
    await act(async () => { vi.advanceTimersByTime(1_500); });
    await waitFor(() => expect(mockList.mock.calls.filter((c) => c[2]?.awaiting).length).toBeGreaterThan(before));
  });
});
