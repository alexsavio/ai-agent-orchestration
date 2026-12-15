import assert from "node:assert/strict";
import { test } from "vitest";
import type { Closed, Entry, Meta, Opened, States, TabVisits } from "#/types";
import { checkText } from "#/texts";
import {
  navigateVisit,
  pruneMeta,
  recordStates,
  recordVisits,
  seedOpen,
  shouldClose,
  stillShowsPr,
  tabsToClose,
} from "#/core";

const background = { active: false };
const SINCE = Date.parse("2026-01-01T00:00:00Z");
const LATER = "2026-01-01T00:00:01Z";

test("a merged or closed PR closes its tab", () => {
  assert.equal(shouldClose(background, "MERGED"), true);
  assert.equal(shouldClose(background, "CLOSED"), true);
});

test("an open or unknown PR keeps its tab", () => {
  assert.equal(shouldClose(background, "OPEN"), false);
  assert.equal(shouldClose(background, undefined), false);
});

test("the tab in view stays until the user leaves it", () => {
  assert.equal(shouldClose({ active: true }, "MERGED"), false);
});

test("every background tab of a merged or closed PR is closed, nothing else", () => {
  const entries: Entry[] = [
    { tab: { id: 1, active: false }, pr: { key: "acme/webapp#1" } },
    { tab: { id: 2, active: false }, pr: { key: "acme/webapp#1" } },
    { tab: { id: 3, active: false }, pr: { key: "acme/webapp#2" } },
    { tab: { id: 4, active: false }, pr: { key: "acme/webapp#3" } },
    { tab: { id: 5, active: false }, pr: { key: "acme/webapp#4" } },
    { tab: { id: 6, active: true }, pr: { key: "acme/webapp#3" } },
  ];

  const states: States = {
    "acme/webapp#1": { state: "MERGED", closedAt: LATER },
    "acme/webapp#2": { state: "OPEN", closedAt: LATER },
    "acme/webapp#3": { state: "CLOSED", closedAt: LATER },
    "acme/webapp#4": null,
  };
  const visits: TabVisits = Object.fromEntries(
    entries.map(({ tab, pr }) => [tab.id, { key: pr.key, since: SINCE }]),
  );

  assert.deepEqual(tabsToClose(entries, states, visits), [1, 2, 4]);
});

test("a visit of another PR does not let a tab close", () => {
  const entries: Entry[] = [{ tab: { id: 1, active: false }, pr: { key: "acme/webapp#2" } }];
  const states: States = { "acme/webapp#2": { state: "MERGED", closedAt: LATER } };

  assert.deepEqual(tabsToClose(entries, states, { 1: { key: "acme/webapp#1", since: SINCE } }), []);
});

test("a manual check closes finished background tabs regardless of their visits", () => {
  const entries: Entry[] = [
    { tab: { id: 1, active: false }, pr: { key: "acme/webapp#1" } },
    { tab: { id: 2, active: false }, pr: { key: "acme/webapp#2" } },
    { tab: { id: 3, active: true }, pr: { key: "acme/webapp#1" } },
    { tab: { id: 4, active: false }, pr: { key: "acme/webapp#3" } },
  ];
  const states: States = {
    "acme/webapp#1": { state: "MERGED", closedAt: LATER },
    "acme/webapp#2": { state: "CLOSED", closedAt: LATER },
    "acme/webapp#3": { state: "OPEN" },
  };
  const visits: TabVisits = { 2: { key: "acme/webapp#2", since: Date.parse(LATER) + 1 } };

  assert.deepEqual(tabsToClose(entries, states, visits), []);
  assert.deepEqual(tabsToClose(entries, states, null), [1, 2]);
});

test("a PR closed in the same millisecond its visit started keeps the tab", () => {
  const entries: Entry[] = [{ tab: { id: 1, active: false }, pr: { key: "acme/webapp#1" } }];
  const states: States = {
    "acme/webapp#1": { state: "MERGED", closedAt: new Date(SINCE).toISOString() },
  };

  assert.deepEqual(tabsToClose(entries, states, { 1: { key: "acme/webapp#1", since: SINCE } }), []);
});

test("a scan keeps a visit on the same PR and starts one for a new or moved tab", () => {
  const entries: Entry[] = [
    { tab: { id: 1, active: false }, pr: { key: "acme/webapp#1" } },
    { tab: { id: 2, active: false }, pr: { key: "acme/webapp#2" } },
    { tab: { id: 3, active: false }, pr: { key: "acme/webapp#4" } },
  ];
  const visits: TabVisits = {
    1: { key: "acme/webapp#1", since: 5 },
    3: { key: "acme/webapp#3", since: 5 },
  };

  assert.deepEqual(recordVisits(visits, { entries, scannedAt: 10, moved: [] }, 20), {
    1: { key: "acme/webapp#1", since: 5 },
    2: { key: "acme/webapp#2", since: 20 },
    3: { key: "acme/webapp#4", since: 20 },
  });
});

test("a visit that started during a scan wins over that scan", () => {
  const entries: Entry[] = [{ tab: { id: 1, active: false }, pr: { key: "acme/webapp#1" } }];
  const visits: TabVisits = {
    1: { key: "acme/webapp#2", since: 10 },
    2: { key: "acme/webapp#3", since: 11 },
  };

  assert.deepEqual(recordVisits(visits, { entries, scannedAt: 10, moved: [] }, 20), visits);
});

test("a scan drops the older visit of a tab it did not find", () => {
  assert.deepEqual(
    recordVisits(
      { 1: { key: "acme/webapp#1", since: 9 } },
      { entries: [], scannedAt: 10, moved: [] },
      20,
    ),
    {},
  );
});

test("navigation keeps the visit on the same PR, restarts it on another and ends it off PRs", () => {
  const visits: TabVisits = { 1: { key: "acme/webapp#1", since: 5 } };

  assert.deepEqual(navigateVisit(visits, 1, { key: "acme/webapp#1", since: 20 }), visits);
  assert.deepEqual(navigateVisit(visits, 1, { key: "acme/webapp#2", since: 20 }), {
    1: { key: "acme/webapp#2", since: 20 },
  });
  assert.deepEqual(navigateVisit(visits, 1, null), {});
  assert.deepEqual(visits, { 1: { key: "acme/webapp#1", since: 5 } });
});

test("a tab that moved to another page since the poll started is not closed", () => {
  const key = "acme/webapp#1";

  assert.equal(
    stillShowsPr({ url: "https://github.com/acme/webapp/pull/1/files" }, key, "acme"),
    true,
  );
  assert.equal(stillShowsPr({ url: "https://github.com/acme/webapp/pull/2" }, key, "acme"), false);
  assert.equal(stillShowsPr({ url: "https://github.com/acme/webapp" }, key, "acme"), false);
  assert.equal(stillShowsPr(null, key, "acme"), false);
});

test("fetched states are recorded, missing PRs keep what was known", () => {
  const meta: Meta = { "acme/webapp#1": { state: "OPEN" }, "acme/webapp#3": { state: "OPEN" } };
  const states: States = {
    "acme/webapp#1": { state: "MERGED" },
    "acme/webapp#2": { state: "OPEN" },
    "acme/webapp#3": null,
  };

  assert.deepEqual(recordStates(meta, states), {
    "acme/webapp#1": { state: "MERGED" },
    "acme/webapp#2": { state: "OPEN" },
    "acme/webapp#3": { state: "OPEN" },
  });
});

test("opening a PR seeds OPEN only where no state is recorded yet", () => {
  const opened: Opened[] = [
    {
      hit: { title: "One", headRefName: "a", headRepository: { nameWithOwner: "fork/webapp" } },
      pr: { key: "acme/webapp#1" },
    },
    { hit: { title: "Two", headRefName: "b" }, pr: { key: "acme/webapp#2" } },
  ];

  const next = seedOpen(
    { "acme/webapp#2": { state: "CLOSED", title: "Two", headRefName: "b" } },
    opened,
  );

  assert.deepEqual(next, {
    "acme/webapp#1": {
      state: "OPEN",
      title: "One",
      headRefName: "a",
      headRepository: { nameWithOwner: "fork/webapp" },
    },
    "acme/webapp#2": { state: "CLOSED", title: "Two", headRefName: "b" },
  });
});

test("pruning keeps only PRs that still have a tab", () => {
  const meta: Meta = { "acme/webapp#1": { state: "OPEN" }, "acme/webapp#2": { state: "OPEN" } };

  assert.deepEqual(pruneMeta(meta, new Set(["acme/webapp#2"])), {
    "acme/webapp#2": { state: "OPEN" },
  });
});

test("the check result names what was closed, what stayed in view and what waits", () => {
  const closed: Closed[] = [
    { key: "acme/webapp#3273", state: "MERGED" },
    { key: "acme/webapp#3284", state: "MERGED" },
    { key: "acme/ai-agent-orchestration#17", state: "MERGED" },
  ];

  assert.equal(
    checkText({ tabs: 5, prs: 5, checked: 5, closed, inView: [] }),
    "Closed 3 merged tabs.",
  );
  assert.equal(
    checkText({
      tabs: 2,
      prs: 2,
      checked: 2,
      closed: [{ key: "acme/webapp#5", state: "CLOSED" }],
      inView: ["acme/webapp#9"],
    }),
    "Closed 1 closed-PR tab; 1 tab in view kept (acme/webapp#9).",
  );
  assert.equal(
    checkText({ tabs: 120, prs: 110, checked: 100, closed: [], inView: [] }),
    "Nothing to close among 100 PRs checked; 10 more next time.",
  );
  assert.equal(
    checkText({ tabs: 0, prs: 0, checked: 0, closed: [], inView: [] }),
    "No PR tabs open",
  );
});
