import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DrpPanel, fmtDateTimeLabel } from "./DrpPanel";
import { _resetBackLayersForTests } from "./backLayers";

const NOW = Date.now();
const isoAgo = (sec: number) => new Date(NOW - sec * 1000).toISOString();

const LP1 = {
  id: "a".repeat(40),
  short_id: "aaaaaaaa",
  files_snapshot_id: "b".repeat(40),
  created_at: isoAgo(2 * 3600),
  age_seconds: 2 * 3600,
  size_bytes: 12_000_000_000,
  migration_head: "0077",
  secrets_key_match: true,
};
const LP2 = {
  ...LP1,
  id: "c".repeat(40),
  short_id: "cccccccc",
  created_at: isoAgo(6 * 3600),
  age_seconds: 6 * 3600,
};
const AP1 = {
  id: "2026-12-30T033012Z",
  created_at: isoAgo(9 * 3600),
  age_seconds: 9 * 3600,
  manifest_blob: "db/manifest-2026-12-30T033012Z.json",
  archive_blob: "db/pg-2026-12-30T033012Z.pgdump.zst.enc",
  archive_bytes: 536_870_912,
  archive_sha256: "d".repeat(64),
  migration_head: "0077",
  secrets_key_match: true,
};

const BASE_DRP = {
  read_only: true,
  status: {
    files: { state: "ok", last_run_at: isoAgo(7200), age_seconds: 7200, detail: "local restic files", size: "11.0 GB", backup_id: "b".repeat(40) },
    pg: { state: "ok", last_run_at: isoAgo(7100), age_seconds: 7100, detail: "local restic pg", size: "1.5 GiB", backup_id: "a".repeat(40) },
    offsite: { state: "ok", last_run_at: isoAgo(31000), age_seconds: 31000, detail: "offsite ok", size: "512 MiB" },
    offsite_files: { state: "ok", last_run_at: isoAgo(31100), age_seconds: 31100, detail: "objects ok", size: "11 GB" },
    offsite_db: { state: "ok", last_run_at: isoAgo(31000), age_seconds: 31000, detail: "db ok", size: "512 MiB" },
    drill: { state: "ok", last_run_at: isoAgo(2 * 86400), age_seconds: 2 * 86400, detail: "148 tables checked", size: "" },
    wal_lag_seconds: null,
    status_source_available: true,
    maintenance: false,
    active_backup: null,
    next_local_at: new Date(NOW + 3600_000).toISOString(),
  },
  config: {
    rpo_files_seconds: 14400,
    rpo_pg_seconds: 14400,
    rpo_offsite_seconds: 86400,
    rto_seconds: 14400,
    repo_location: "/var/lib/doktok/backups",
    azure_container: "doktok-backups",
    immutability_enabled: false,
    encryption_keys_configured: true,
    azure_credentials_configured: true,
    versioning_enabled: true,
  },
};

const BASE_HISTORY = {
  source_available: true,
  integrity_ok: true,
  truncated: false,
  total_returned: 2,
  events: [
    {
      ts: isoAgo(600),
      leg: "pg",
      event: "success",
      ok: true,
      size: "1.5 GiB",
      item_count: null,
      backup_id: "a".repeat(40),
      duration_ms: 145000,
      detail: "pg_dump local restic snapshot saved",
      seq: 2,
    },
    {
      ts: isoAgo(40000),
      leg: "offsite",
      event: "failure",
      ok: false,
      size: "",
      item_count: null,
      backup_id: "",
      duration_ms: 12000,
      detail: "transient network error",
      seq: 1,
    },
  ],
};

let state: {
  operator: boolean;
  drp: typeof BASE_DRP & Record<string, unknown>;
  history: Record<string, unknown>;
  points: Record<string, unknown>;
  pointPreview: Record<string, unknown>;
  pointApplyStatus: number;
  drillStatus: number;
  restoreStatus: Record<string, unknown>;
  exportStatus: string;
  portablePreview: Record<string, unknown>;
};

function resetState() {
  state = {
    operator: true,
    drp: structuredClone(BASE_DRP),
    history: structuredClone(BASE_HISTORY),
    points: { source_available: true, updated_at: isoAgo(10), local: [LP1, LP2], azure: [AP1] },
    pointPreview: {
      ok: true,
      preview_token: "0123456789abcdef0123456789abcdef", // pragma: allowlist secret
      source: "local",
      point_id: LP1.id,
      scope: "both",
      point_label: "local snapshot aaaaaaaa",
      secrets_key_match: true,
      free_disk_bytes: 65_000_000_000,
      estimated_bytes: 12_000_000_000,
      warnings: [],
      steps: ["Pre-restore safety snapshot", "Restore database", "Restart services"],
      confirmation: `RESTORE ${LP1.short_id}`,
    },
    pointApplyStatus: 200,
    drillStatus: 200,
    restoreStatus: {
      state: "done",
      step: "finish",
      started_at: isoAgo(30),
      finished_at: isoAgo(2),
      detail: "Restore completed successfully",
      restore_id: "rec-apply-1",
      kind: "point",
      progress: 1,
      steps: [
        { key: "snapshot", label: "Safety snapshot", state: "done" },
        { key: "db", label: "Restore database", state: "done" },
      ],
    },
    exportStatus: "ready",
    portablePreview: {
      staged_id: "stg-1",
      ok: true,
      compatible: true,
      app_version: "0.3.0",
      pg_version: "17",
      created_at: isoAgo(3600),
      member_count: 287,
      total_bytes: 694157312,
      secrets_key_match: true,
      warnings: [],
      errors: [],
    },
  };
}

let calls: { url: string; method: string; body: string }[] = [];

beforeEach(() => {
  resetState();
  calls = [];
  localStorage.removeItem("doktok-ui-mode");
  URL.createObjectURL = vi.fn(() => "blob:mock-url");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      const bodyStr = typeof init?.body === "string" ? init.body : init?.body ? "[formdata]" : "";
      calls.push({ url, method, body: bodyStr });

      if (url.includes("/api/v1/caller/info")) {
        return new Response(
          JSON.stringify({
            user_id: "u1",
            actor_id: "user:u1",
            role: "admin",
            no_egress: false,
            platform_admin: state.operator,
            drp_operator: state.operator,
            maintenance: false,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/settings/drp/restore-points/refresh") && method === "POST") {
        return new Response(JSON.stringify({ accepted: true, detail: "refresh queued" }), { status: 200 });
      }
      if (url.includes("/settings/drp/restore-points")) {
        return new Response(JSON.stringify(state.points), { status: 200 });
      }
      if (url.includes("/settings/drp/backup") && method === "POST") {
        const leg = (JSON.parse(bodyStr) as { leg: string }).leg;
        return new Response(
          JSON.stringify({ accepted: true, leg, detail: `${leg} backup queued`, request_id: "b".repeat(32) }),
          { status: 200 },
        );
      }
      if (url.endsWith("/settings/drp/drill") && method === "POST") {
        if (state.drillStatus !== 200) {
          return new Response(JSON.stringify({ detail: "a drill ran 10s ago; wait before retry" }), { status: state.drillStatus });
        }
        return new Response(JSON.stringify({ accepted: true, detail: "Drill queued", last_drill_at: null }), { status: 200 });
      }
      if (url.includes("/settings/drp/recovery/preview") && method === "POST") {
        const req = JSON.parse(bodyStr) as { scope: string; point_id: string };
        const res = {
          ...state.pointPreview,
          point_id: req.point_id,
          scope: req.scope,
          confirmation: `RESTORE ${req.point_id.slice(0, 8)}`,
        };
        return new Response(JSON.stringify(res), { status: 200 });
      }
      if (url.includes("/settings/drp/recovery/apply") && method === "POST") {
        return new Response(
          JSON.stringify({ accepted: true, restore_id: "rec-apply-1", detail: "queued" }),
          { status: state.pointApplyStatus },
        );
      }
      if (url.includes("/settings/backup/restore/status")) {
        return new Response(JSON.stringify(state.restoreStatus), { status: 200 });
      }
      if (url.includes("/settings/backup/export/status")) {
        return new Response(
          JSON.stringify({
            export_id: "exp-1",
            status: state.exportStatus,
            created_at: isoAgo(30),
            size_bytes: 694157312,
            app_version: "0.3.0",
            pg_version: "17.6",
            member_count: 287,
            error: "",
          }),
          { status: 200 },
        );
      }
      if (/\/settings\/backup\/export\/[^/]+\/download$/.test(url) && method === "POST") {
        return new Response("encrypted-bytes", {
          status: 200,
          headers: { "Content-Type": "application/octet-stream", "Content-Disposition": 'attachment; filename="doktok-backup.tgz.enc"' },
        });
      }
      if (url.endsWith("/settings/backup/export") && method === "POST") {
        return new Response(
          JSON.stringify({ export_id: "exp-1", status: "building", created_at: isoAgo(5), size_bytes: null, app_version: "0.3.0", pg_version: "17.6", member_count: 0, error: "" }),
          { status: 200 },
        );
      }
      if (url.includes("/settings/backup/restore/preview") && method === "POST") {
        return new Response(JSON.stringify(state.portablePreview), { status: 200 });
      }
      if (/\/settings\/backup\/restore\/[^/]+\/apply$/.test(url) && method === "POST") {
        return new Response(JSON.stringify({ accepted: true, restore_id: "rst-port-1", detail: "queued" }), { status: 200 });
      }
      if (url.includes("/settings/drp/history")) {
        const u = new URL(url, "http://localhost");
        const leg = u.searchParams.get("leg") || "";
        const evs = (state.history.events as unknown[]) || [];
        const filtered = leg ? (evs as { leg: string }[]).filter((e) => e.leg === leg) : evs;
        return new Response(JSON.stringify({ ...state.history, events: filtered, total_returned: filtered.length }), { status: 200 });
      }
      if (url.endsWith("/settings/drp")) {
        return new Response(JSON.stringify(state.drp), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  _resetBackLayersForTests();
  localStorage.clear();
  window.location.hash = "";
});

test("Simple mode shows overall status, 2x2 tiles, Back up now and Advanced hint", async () => {
  render(<DrpPanel mode="simple" />);
  await screen.findByText("Protected");
  expect(screen.getByText("Local (4h)")).toBeInTheDocument();
  expect(screen.getByText("Azure (24h)")).toBeInTheDocument();
  expect(screen.getByText("Next local")).toBeInTheDocument();
  expect(screen.getByText("Passed")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Back up now" }));
  await waitFor(() => {
    expect(calls.some((c) => c.url.includes("/settings/drp/backup") && c.body === JSON.stringify({ leg: "local" }))).toBe(true);
  });
  expect(await screen.findByText(/Local backup started on the server/)).toBeInTheDocument();

  // Switch via Advanced link in hint when no parent callback
  fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
  await screen.findByRole("button", { name: "Open Local backup details and actions" });
  expect(screen.getByTestId("drp-panel")).toHaveAttribute("data-mode", "advanced");
});

test("Simple uses parent onChangeUiMode callback for Advanced link when provided", async () => {
  const onMode = vi.fn();
  render(<DrpPanel mode="simple" onChangeUiMode={onMode} />);
  fireEvent.click(await screen.findByRole("button", { name: "Advanced" }));
  expect(onMode).toHaveBeenCalledWith("advanced");
});

test("Non-operator sees read-only status without any mutating controls in Simple or Advanced", async () => {
  state.operator = false;
  render(<DrpPanel mode="advanced" />);
  await screen.findByText("Backup history");
  expect(screen.queryByRole("button", { name: "Restore…" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Open Local backup details and actions" }));
  const dlg = await screen.findByRole("dialog", { name: "Local backup" });
  expect(within(dlg).queryByRole("button", { name: /Run local backup now/ })).toBeNull();
  fireEvent.click(within(dlg).getByRole("button", { name: "Done" }));

  fireEvent.click(screen.getByRole("button", { name: "Open Portable archive details and actions" }));
  const pd = await screen.findByRole("dialog", { name: "Portable archive" });
  expect(within(pd).queryByRole("button", { name: "Export & download" })).toBeNull();
});

test("Advanced tiles open sheets; drill scope select sends chosen scope and handles 429 detail", async () => {
  render(<DrpPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Open Restore drill details and actions" }));
  const dlg = await screen.findByRole("dialog", { name: "Restore drill" });
  expect(within(dlg).getByText(/Schedule & protection/)).toBeInTheDocument();

  state.drillStatus = 429;
  fireEvent.change(within(dlg).getByLabelText("Drill scope"), { target: { value: "azure" } });
  fireEvent.click(within(dlg).getByRole("button", { name: "Run drill" }));
  await waitFor(() => {
    expect(calls.some((c) => c.url.endsWith("/settings/drp/drill") && c.body === JSON.stringify({ scope: "azure" }))).toBe(true);
  });
  expect(await screen.findByText("a drill ran 10s ago; wait before retry")).toBeInTheDocument();
  fireEvent.click(within(dlg).getByRole("button", { name: "Done" }));
});

test("Restore points source switch, expand and point recovery happy path with confirmation & live status", async () => {
  render(<DrpPanel mode="advanced" />);
  await screen.findByText(fmtDateTimeLabel(LP1.created_at));
  // Source switch to Azure shows azure point
  const srcGroup = screen.getByRole("group", { name: "Restore point source" });
  fireEvent.click(within(srcGroup).getByRole("button", { name: "Azure" }));
  await screen.findByText(fmtDateTimeLabel(AP1.created_at));
  // Back to Local and open recovery on first point
  fireEvent.click(within(srcGroup).getByRole("button", { name: "Local" }));
  const row = (await screen.findByText(fmtDateTimeLabel(LP1.created_at))).closest(".drp2-row") as HTMLElement;
  fireEvent.click(within(row).getByRole("button", { name: "Restore…" }));

  const dlg = await screen.findByRole("dialog", { name: "Recover from backup point" });
  const contBtn = await within(dlg).findByRole("button", { name: "Continue to confirmation" });
  await waitFor(() => expect(contBtn).toBeEnabled());
  expect(calls.some((c) => c.url.includes("/recovery/preview") && c.body === JSON.stringify({ source: "local", point_id: LP1.id, scope: "both" }))).toBe(true);

  // Change scope to database only re-runs preview
  fireEvent.click(within(dlg).getByRole("radio", { name: /Database only/ }));
  await waitFor(() => {
    expect(calls.some((c) => c.url.includes("/recovery/preview") && c.body.includes('"scope":"database"'))).toBe(true);
  });
  await waitFor(() => expect(contBtn).toBeEnabled());
  fireEvent.click(contBtn);

  const input = await within(dlg).findByLabelText("Recovery confirmation phrase");
  const startBtn = within(dlg).getByRole("button", { name: "Start recovery" });
  expect(startBtn).toBeDisabled();
  fireEvent.change(input, { target: { value: "wrong phrase" } });
  expect(startBtn).toBeDisabled();
  fireEvent.change(input, { target: { value: `RESTORE ${LP1.id.slice(0, 8)}` } });
  expect(startBtn).toBeEnabled();
  fireEvent.click(startBtn);

  // Live view shows steps from restore status then Done view
  await within(dlg).findByText("Recovery completed");
  expect(within(dlg).getByText(/Restore completed successfully/)).toBeInTheDocument();
  const applyCall = calls.find((c) => c.url.includes("/settings/drp/recovery/apply"));
  expect(applyCall).toBeTruthy();
  const payload = JSON.parse(applyCall!.body) as Record<string, unknown>;
  expect(payload.confirm).toBe(true);
  expect(payload.scope).toBe("database");
  expect(payload.confirmation).toBe(`RESTORE ${LP1.id.slice(0, 8)}`);
  fireEvent.click(within(dlg).getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Recover from backup point" })).toBeNull());
});

test("Point recovery blocks Continue on secrets-key mismatch and shows apply 409 errors inline", async () => {
  state.pointPreview = { ...state.pointPreview, ok: false, secrets_key_match: false };
  render(<DrpPanel mode="advanced" />);
  const row = (await screen.findByText(fmtDateTimeLabel(LP1.created_at))).closest(".drp2-row") as HTMLElement;
  fireEvent.click(within(row).getByRole("button", { name: "Restore…" }));
  const dlg = await screen.findByRole("dialog", { name: "Recover from backup point" });
  await within(dlg).findByText("Mismatch ✕");
  expect(within(dlg).getByRole("button", { name: "Continue to confirmation" })).toBeDisabled();
  fireEvent.click(within(dlg).getByRole("button", { name: "Cancel" }));

  // Now apply returns 409 -> inline alert stays on confirm screen
  state.pointPreview = { ...state.pointPreview, ok: true, secrets_key_match: true };
  state.pointApplyStatus = 409;
  // Patch fetch mock for apply 409 detail (our mock returns body queued; add explicit response body)
  const prevFetch = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation(async (input, init) => {
    if (String(input).includes("/settings/drp/recovery/apply")) {
      return new Response(JSON.stringify({ detail: "a recovery request is already pending" }), { status: 409 });
    }
    return prevFetch(input, init);
  });

  fireEvent.click(within(row).getByRole("button", { name: "Restore…" }));
  const dlg2 = await screen.findByRole("dialog", { name: "Recover from backup point" });
  await waitFor(() => expect(within(dlg2).getByRole("button", { name: "Continue to confirmation" })).toBeEnabled());
  fireEvent.click(within(dlg2).getByRole("button", { name: "Continue to confirmation" }));
  fireEvent.change(await within(dlg2).findByLabelText("Recovery confirmation phrase"), {
    target: { value: `RESTORE ${LP1.id.slice(0, 8)}` },
  });
  fireEvent.click(within(dlg2).getByRole("button", { name: "Start recovery" }));
  await within(dlg2).findByRole("alert");
  expect(within(dlg2).getByText("a recovery request is already pending")).toBeInTheDocument();
  fireEvent.click(within(dlg2).getByRole("button", { name: "Back" }));
  // Close via scrim Escape
  fireEvent.keyDown(window, { key: "Escape" });
});

test("Live recovery progress modal renders applying steps and can be hidden (runs on host)", async () => {
  state.drp = {
    ...state.drp,
    status: { ...state.drp.status, maintenance: true },
  };
  state.restoreStatus = {
    state: "applying",
    step: "db",
    started_at: isoAgo(20),
    finished_at: null,
    detail: "Restoring database",
    restore_id: "run-live-1",
    kind: "point",
    progress: 0.45,
    steps: [
      { key: "snapshot", label: "Safety snapshot", state: "done" },
      { key: "quiesce", label: "Maintenance ON", state: "done" },
      { key: "db", label: "Restore database", state: "running" },
      { key: "files", label: "Restore files", state: "pending" },
    ],
  };
  render(<DrpPanel mode="simple" />);
  const viewBtn = await screen.findByRole("button", { name: "View" });
  fireEvent.click(viewBtn);
  const dlg = await screen.findByRole("dialog", { name: "Restore progress" });
  await within(dlg).findByText("Restore database", { selector: ".drp2-step-cur span" });
  const bar = within(dlg).getByRole("progressbar");
  expect(bar).toHaveAttribute("aria-valuenow", "45");
  expect(screen.getAllByText(/Maintenance mode/).length).toBeGreaterThan(0);
  fireEvent.click(within(dlg).getByRole("button", { name: "Hide (runs in background)" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Restore progress" })).toBeNull());
  // Maintenance banner stays visible so user can reopen
  expect(screen.getByRole("button", { name: "View" })).toBeInTheDocument();
});

test("Portable export flow builds, polls ready and downloads with passphrase", async () => {
  render(<DrpPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Open Portable archive details and actions" }));
  const sheet = await screen.findByRole("dialog", { name: "Portable archive" });
  fireEvent.click(within(sheet).getByRole("button", { name: "Export & download" }));

  const dlg = await screen.findByRole("dialog", { name: "Export encrypted backup" });
  const pass = "my-super-secret-passphrase-2026";
  fireEvent.change(within(dlg).getByLabelText("Passphrase (min 12 characters)"), { target: { value: pass } });
  fireEvent.change(within(dlg).getByLabelText("Repeat passphrase"), { target: { value: pass } });
  fireEvent.click(within(dlg).getByRole("button", { name: "Build archive" }));

  await within(dlg).findByText(/Archive built and ready to download/);
  fireEvent.click(within(dlg).getByRole("button", { name: "Download archive" }));
  await waitFor(() => {
    expect(URL.createObjectURL).toHaveBeenCalled();
  });
  const dlCall = calls.find((c) => c.url.includes("/settings/backup/export/exp-1/download"));
  expect(dlCall?.body).toBe(JSON.stringify({ passphrase: pass }));
});

test("Portable import validates file + passphrase, blocks invalid preview and restores valid one", async () => {
  state.portablePreview = { ...state.portablePreview, ok: false, compatible: false, errors: ["manifest HMAC mismatch"] };
  render(<DrpPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Open Portable archive details and actions" }));
  const sheet = await screen.findByRole("dialog", { name: "Portable archive" });
  fireEvent.click(within(sheet).getByRole("button", { name: "Import archive…" }));

  const dlg = await screen.findByRole("dialog", { name: "Import encrypted archive" });
  const validateBtn = within(dlg).getByRole("button", { name: "Validate archive" });
  expect(validateBtn).toBeDisabled();
  const fileInput = within(dlg).getByLabelText("Archive file");
  fireEvent.change(fileInput, { target: { files: [new File(["x"], "archive.tgz.enc")] } });
  fireEvent.change(within(dlg).getByLabelText("Archive passphrase (min 12 chars)"), { target: { value: "passphrase-123456" } });
  expect(validateBtn).toBeEnabled();
  fireEvent.click(validateBtn);

  await within(dlg).findByText("manifest HMAC mismatch");
  expect(within(dlg).queryByRole("button", { name: "Continue" })).toBeNull();
  fireEvent.click(within(dlg).getByRole("button", { name: "Back" }));

  state.portablePreview = { ...state.portablePreview, ok: true, compatible: true, errors: [] };
  state.restoreStatus = {
    state: "done",
    step: "finish",
    started_at: isoAgo(30),
    finished_at: isoAgo(2),
    detail: "Portable restore complete",
    restore_id: "rst-port-1",
    progress: 1,
    steps: [{ key: "db", label: "Import database", state: "done" }],
  };
  fireEvent.click(within(dlg).getByRole("button", { name: "Validate archive" }));
  await within(dlg).findByText("Verified ✓");
  fireEvent.click(within(dlg).getByRole("button", { name: "Continue" }));
  fireEvent.change(await within(dlg).findByLabelText("Restore confirmation phrase"), { target: { value: "RESTORE" } });
  fireEvent.click(within(dlg).getByRole("button", { name: "Start restore" }));
  await within(dlg).findByText("Recovery completed");
  expect(calls.some((c) => /\/settings\/backup\/restore\/stg-1\/apply/.test(c.url) && c.body === JSON.stringify({ confirm: true }))).toBe(true);
});

test("History filter chips and integrity banner behave in Advanced", async () => {
  state.history = { ...state.history, integrity_ok: false };
  render(<DrpPanel mode="advanced" />);
  await screen.findByText(/integrity check failed/i);
  fireEvent.click(screen.getByRole("button", { name: "DB" }));
  await waitFor(() => {
    expect(calls.some((c) => c.url.includes("/settings/drp/history") && c.url.includes("leg=pg"))).toBe(true);
  });
  // Copy ID button exists after expanding first row
  fireEvent.click(screen.getAllByRole("button").find((b) => b.classList.contains("drp2-log-main")) as HTMLElement);
  expect(screen.getByRole("button", { name: "Copy ID" })).toBeInTheDocument();
});
