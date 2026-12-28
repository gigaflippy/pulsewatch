import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { Clock } from "./describe";
import { card, inbox } from "./fixtures";
import { cardMeta, INBOX_FIRST, Inbox } from "./Inbox";

const clock: Clock = { now: new Date("2026-12-26T15:00:05Z"), locale: "en-GB", timeZone: "UTC" };

afterEach(cleanup);

function cards(n: number) {
  return Array.from({ length: n }, (_, i) => card({ key: `${n - i}.0`, name: `Alert${i}` }));
}

it("shows the heartbeat, the cards newest first, and links to the sink page and the raw data", () => {
  const notes = [
    card({ key: "2.0", status: "resolved", tone: "up", tag: "Resolved", ends_at: "2026-12-26T14:58:00Z" }),
    card({ key: "1.0" }),
  ];
  render(<Inbox inbox={inbox({ notifications: notes, total: 2 })} error={null} clock={clock} />);
  const box = screen.getByRole("region", { name: "Alert inbox 2 notifications" });
  expect(within(box).getByText("Alerting path OK: last heartbeat 12s ago.").className).toBe(
    "heartbeat heartbeat--up",
  );
  const items = within(box).getAllByRole("listitem");
  expect(items.map((li) => li.className)).toEqual(["alert alert--up", "alert alert--down"]);
  expect(items[0]?.textContent).toContain("Resolved");
  expect(within(box).getByRole("link", { name: "Open the inbox page (:9095)" }).getAttribute("href")).toBe(
    "http://localhost:9095",
  );
  expect(within(box).getByRole("link", { name: "Raw data" }).getAttribute("href")).toBe("/api/alerts");
  expect(within(box).queryByRole("button")).toBeNull();
});

it("says in words where, to whom, when and how long", () => {
  expect(cardMeta(card({ region: "us-sim" }), clock)).toBe(
    "blackhole · us-sim · to page at 14:51, 9 min ago · started 14:50, 10 min ago",
  );
  expect(
    cardMeta(
      card({ status: "resolved", target: null, received_at: "", ends_at: "2026-12-26T14:59:30Z", starts_at: null }),
      clock,
    ),
  ).toBe("to page · ended 14:59, just now");
  expect(cardMeta(card({ starts_at: null }), clock)).toBe("blackhole · to page at 14:51, 9 min ago");
  expect(cardMeta(card({ status: "resolved", ends_at: null }), clock)).toBe("blackhole · to page at 14:51, 9 min ago");
});

it(`shows the newest ${INBOX_FIRST} first; the rest are one click away`, () => {
  const many = cards(INBOX_FIRST + 3);
  render(<Inbox inbox={inbox({ notifications: many, total: 60 })} error={null} clock={clock} />);
  expect(screen.getAllByRole("listitem")).toHaveLength(INBOX_FIRST);
  const more = screen.getByRole("button", { name: `Show all ${many.length}` });
  expect(more.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(more);
  expect(screen.getAllByRole("listitem")).toHaveLength(many.length);
  const fewer = screen.getByRole("button", { name: "Show fewer" });
  expect(fewer.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByText(`The newest ${many.length} of 60; the inbox page has them all.`)).toBeTruthy();
});

it("has an empty state, and hides the sink link when unset", () => {
  render(<Inbox inbox={inbox({ inbox_url: null })} error={null} clock={clock} />);
  expect(screen.getByText(/No notifications yet\./)).toBeTruthy();
  expect(screen.queryByRole("link", { name: /inbox page/ })).toBeNull();
  expect(screen.queryByRole("list")).toBeNull();
});

it("names a source it couldn't read, and keeps what the other one said", () => {
  const { rerender } = render(
    <Inbox
      inbox={inbox({ heartbeat: null, alert_sink_error: "ConnectError: refused" })}
      error={null}
      clock={clock}
    />,
  );
  expect(screen.getByText(/Can't read the alert sink, so delivered alerts aren't shown: ConnectError: refused\./)).toBeTruthy();
  expect(screen.queryByText(/No notifications yet/)).toBeNull();

  rerender(
    <Inbox
      inbox={inbox({ notifications: [card()], total: 1, alertmanager_error: "HTTPStatusError: 503" })}
      error={null}
      clock={clock}
    />,
  );
  expect(screen.getByText(/Can't read Alertmanager, so alerts it holds back aren't marked/)).toBeTruthy();
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
});

it("loads, then explains a failed request and keeps the last data", () => {
  const { rerender } = render(<Inbox inbox={null} error={null} clock={clock} />);
  expect(screen.getByText("Loading the alert inbox…")).toBeTruthy();
  rerender(<Inbox inbox={null} error="HTTP 502" clock={clock} />);
  expect(screen.getByText("Can't load the alert inbox: HTTP 502.")).toBeTruthy();
  rerender(<Inbox inbox={inbox({ notifications: [card()], total: 1 })} error="HTTP 502" clock={clock} />);
  expect(screen.getByText("Can't load the alert inbox: HTTP 502. Showing the last data that loaded.")).toBeTruthy();
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
});

it("colours a waiting or missing heartbeat", () => {
  const { rerender } = render(
    <Inbox
      inbox={inbox({ heartbeat: { state: "missing", tone: "down", text: "Heartbeat missing", last_seen: null } })}
      error={null}
      clock={clock}
    />,
  );
  expect(screen.getByText("Heartbeat missing").className).toBe("heartbeat heartbeat--down");
  rerender(
    <Inbox
      inbox={inbox({ heartbeat: { state: "waiting", tone: "neutral", text: "Waiting", last_seen: null } })}
      error={null}
      clock={clock}
    />,
  );
  expect(screen.getByText("Waiting").className).toBe("heartbeat heartbeat--neutral");
});
