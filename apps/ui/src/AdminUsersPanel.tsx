import { type FormEvent, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { ActionToast } from "./ActionToast";
import { revokeAdminUserSessions } from "./accountApi";
import {
  type AdminContext,
  type AdminIssuedInvitation,
  type AdminIssuedToken,
  type AdminTokenView,
  type AdminUser,
  createAdminToken,
  createAdminUser,
  deactivateAdminUser,
  fetchAdminContext,
  fetchAdminTokens,
  fetchAdminUsers,
  inviteAdminUser,
  reactivateAdminUser,
  resetAdminUserPassword,
  revokeAdminToken,
  setAdminUserRole,
} from "./api";
import { useBackLayer } from "./backLayers";
import { ChangePasswordModal } from "./ChangePasswordModal";
import { RevokeSessionsDialog } from "./RevokeSessionsDialog";
import { UserHistoryPanel } from "./UserHistoryPanel";
import { purgeAdminUserMemories } from "./memoryAdminApi";
import "./adminUsers.css";

const ROLES = ["viewer", "editor", "admin"] as const;

type AdminUserRow = AdminUser & {
  created_at?: string | null;
  last_active?: string | null;
  memory_count?: number | null;
  memories?: number | null;
};

type SheetState =
  | { kind: "user"; userId: string }
  | { kind: "invite" }
  | { kind: "reset"; userId: string }
  | { kind: "history"; userId: string }
  | { kind: "purge"; userId: string }
  | { kind: "deactivate"; userId: string }
  | { kind: "role"; userId: string; nextRole: string }
  | { kind: "tokenRevoke"; tokenId: string };

function errMsg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback;
}

function randomPassword(): string {
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"; // pragma: allowlist secret
  const bytes = new Uint32Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => alphabet[b % alphabet.length]).join("");
}

function mergeFetchedUsers(fetched: AdminUserRow[], recent: AdminUserRow[]): AdminUserRow[] {
  if (recent.length === 0) return fetched;
  const ids = new Set(fetched.map((u) => u.id));
  const emails = new Set(fetched.map((u) => u.email.toLowerCase()));
  const missing = recent.filter(
    (u) => !ids.has(u.id) && !emails.has(u.email.toLowerCase()),
  );
  return missing.length ? [...fetched, ...missing] : fetched;
}

function IdChip({ id, describe }: { id: string; describe: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <span className="au-id-chip">
      <span title={id}>ID {id.slice(0, 8)}…</span>
      <button
        type="button"
        className="au-btn au-btn-link"
        aria-label={`Copy ${describe}`}
        onClick={() => {
          navigator.clipboard?.writeText(id);
          setCopied(true);
          setTimeout(() => setCopied(false), 2000);
        }}
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </span>
  );
}

function SecretReveal({
  label,
  value,
  note,
  onDone,
}: {
  label: string;
  value: string;
  note?: string;
  onDone: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const [warn, setWarn] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <div className="admin-secret au-secret" role="status" tabIndex={-1} ref={ref}>
      <div className="admin-secret-label">{label} — copy it now, it will not be shown again:</div>
      <code className="admin-secret-value au-secret-value">{value}</code>
      {note && <div className="admin-secret-note au-muted">{note}</div>}
      {warn && !copied && (
        <div className="status-error">Not copied. Press Done again to dismiss anyway.</div>
      )}
      <div className="au-sheet-actions au-secret-actions">
        <button
          type="button"
          className="au-btn au-btn-sm au-btn-outline-accent"
          onClick={() => {
            navigator.clipboard?.writeText(value);
            setCopied(true);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
        <button
          type="button"
          className="au-btn au-btn-sm au-btn-accent"
          onClick={() => (copied || warn ? onDone() : setWarn(true))}
        >
          Done
        </button>
      </div>
    </div>
  );
}

function AuSheet({
  title,
  dialogLabel,
  onClose,
  busy = false,
  wide = false,
  history = false,
  children,
  footer,
}: {
  title: string;
  dialogLabel?: string;
  onClose: () => void;
  busy?: boolean;
  wide?: boolean;
  history?: boolean;
  children: React.ReactNode;
  footer?: React.ReactNode;
}) {
  const sheetRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const busyRef = useRef(busy);
  busyRef.current = busy;

  useEffect(() => {
    const el = sheetRef.current;
    const target =
      el?.querySelector<HTMLElement>("[data-au-focus]") ?? el ?? null;
    target?.focus({ preventScroll: true });

    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (!busyRef.current) {
          e.preventDefault();
          e.stopPropagation();
          closeRef.current();
        }
        return;
      }
      if (e.key !== "Tab" || !el) return;
      const focusable = Array.from(
        el.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (focusable.length === 0) {
        e.preventDefault();
        el.focus({ preventScroll: true });
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && (document.activeElement === first || document.activeElement === el)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  const cls = [
    "au-sheet",
    wide ? "au-sheet-wide" : "",
    history ? "au-sheet-history" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div
      className="au-scrim"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div
        ref={sheetRef}
        tabIndex={-1}
        className={cls}
        role="dialog"
        aria-modal="true"
        aria-label={dialogLabel ?? title}
      >
        <div className="au-sheet-head">
          <h4 className="au-sheet-title">{title}</h4>
          <button
            type="button"
            className="au-btn au-btn-sm au-btn-link"
            aria-label="Close dialog"
            onClick={onClose}
            disabled={busy}
          >
            ×
          </button>
        </div>
        <div className="au-sheet-body">{children}</div>
        {footer && <div className="au-sheet-footer">{footer}</div>}
      </div>
    </div>
  );
}

export function AdminUsersPanel() {
  const [ctx, setCtx] = useState<AdminContext | null>(null);
  const [users, setUsers] = useState<AdminUserRow[] | null>(null);
  const [tokens, setTokens] = useState<AdminTokenView[] | null>(null);
  const [ctxErr, setCtxErr] = useState<string | null>(null);
  const [membersErr, setMembersErr] = useState<string | null>(null);
  const [tokensErr, setTokensErr] = useState<string | null>(null);
  const [actionErr, setActionErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reveal, setReveal] = useState<{ label: string; value: string; note?: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [changePwOpen, setChangePwOpen] = useState(false);
  const [revokeSessionsFor, setRevokeSessionsFor] = useState<AdminUserRow | null>(null);
  const [revokeSessionsErr, setRevokeSessionsErr] = useState<string | null>(null);
  const [sheet, setSheet] = useState<SheetState | null>(null);
  const [usersTab, setUsersTab] = useState<"members" | "tokens">("members");

  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<string>("viewer");
  const [inviteMode, setInviteMode] = useState<"link" | "direct">("link");
  const [invitePw, setInvitePw] = useState("");
  const [inviteShowPw, setInviteShowPw] = useState(false);
  const [inviteReveal, setInviteReveal] = useState<{
    label: string;
    value: string;
    note: string;
  } | null>(null);

  const [resetPw, setResetPw] = useState("");
  const [resetShow, setResetShow] = useState(false);
  const [resetGenerated, setResetGenerated] = useState(false);

  const [tokenName, setTokenName] = useState("");
  const [tokenUser, setTokenUser] = useState("");
  const [tokenRole, setTokenRole] = useState<string>("viewer");

  const loadSeqRef = useRef(0);
  const createdUsersRef = useRef<AdminUserRow[]>([]);

  const loadAll = useCallback(() => {
    const seq = ++loadSeqRef.current;
    setCtxErr(null);
    setMembersErr(null);
    setTokensErr(null);
    fetchAdminContext()
      .then((c) => {
        if (seq === loadSeqRef.current) setCtx(c);
      })
      .catch((e: unknown) => {
        if (seq === loadSeqRef.current) {
          setCtxErr(errMsg(e, "could not load tenant context"));
        }
      });
    fetchAdminUsers()
      .then((next) => {
        if (seq === loadSeqRef.current) {
          setUsers(mergeFetchedUsers(next, createdUsersRef.current));
        }
      })
      .catch((e: unknown) => {
        if (seq === loadSeqRef.current) setMembersErr(errMsg(e, "could not load members"));
      });
    fetchAdminTokens()
      .then((next) => {
        if (seq === loadSeqRef.current) setTokens(next);
      })
      .catch((e: unknown) => {
        if (seq === loadSeqRef.current) setTokensErr(errMsg(e, "could not load tokens"));
      });
  }, []);

  useEffect(loadAll, [loadAll]);

  const closeBackState = useCallback(() => {
    setSheet(null);
    setInviteReveal(null);
    setActionErr(null);
    setRevokeSessionsFor(null);
    setRevokeSessionsErr(null);
    setChangePwOpen(false);
  }, []);

  const layerOpen = sheet !== null || revokeSessionsFor !== null || changePwOpen;
  useBackLayer(layerOpen, closeBackState, "admin-users-layer");
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  const wasLayerOpenRef = useRef(false);
  useLayoutEffect(() => {
    if (layerOpen && !wasLayerOpenRef.current) {
      restoreFocusRef.current = document.activeElement as HTMLElement | null;
    } else if (!layerOpen && wasLayerOpenRef.current) {
      const el = restoreFocusRef.current;
      if (el && el.isConnected) el.focus({ preventScroll: true });
      restoreFocusRef.current = null;
    }
    wasLayerOpenRef.current = layerOpen;
  }, [layerOpen]);

  const canManage = ctx?.role === "admin";
  const activeAdmins = (users ?? []).filter(
    (u) => u.role === "admin" && u.status === "active",
  );
  const isSelf = useCallback(
    (u: AdminUser) => ctx?.user_id != null && u.id === ctx.user_id,
    [ctx?.user_id],
  );

  function openSheet(next: SheetState) {
    setActionErr(null);
    setSheet(next);
  }

  function rememberCreated(u: AdminUserRow) {
    createdUsersRef.current = [
      ...createdUsersRef.current.filter(
        (x) => x.id !== u.id && x.email.toLowerCase() !== u.email.toLowerCase(),
      ),
      u,
    ];
  }

  function refreshUsers() {
    return fetchAdminUsers()
      .then((next) => {
        setUsers(mergeFetchedUsers(next, createdUsersRef.current));
        setMembersErr(null);
      })
      .catch((e: unknown) => {
        setMembersErr(errMsg(e, "could not load members"));
      });
  }

  async function run(
    fn: () => Promise<void>,
    onErr: (m: string) => void,
    failMsg: string,
  ): Promise<boolean> {
    setBusy(true);
    try {
      await fn();
      return true;
    } catch (e) {
      onErr(errMsg(e, failMsg));
      return false;
    } finally {
      setBusy(false);
    }
  }

  function openInvite() {
    setInviteEmail("");
    setInviteRole("viewer");
    setInviteMode("link");
    setInvitePw("");
    setInviteShowPw(false);
    setInviteReveal(null);
    openSheet({ kind: "invite" });
  }

  const inviteEmailValid =
    inviteEmail.trim().length >= 3 && inviteEmail.trim().includes("@");
  const inviteValid =
    inviteEmailValid && (inviteMode !== "direct" || invitePw.length > 0);

  function submitInvite() {
    if (!inviteValid || busy) {
      setActionErr("Enter a valid email (and non-empty password for direct create).");
      return;
    }
    const email = inviteEmail.trim();
    const password = invitePw;
    void run(
      async () => {
        if (inviteMode === "direct") {
          const created: AdminUserRow = await createAdminUser({
            email,
            role: inviteRole,
            password,
          });
          rememberCreated(created);
          setUsers((prev) =>
            mergeFetchedUsers(prev ?? [], [created]),
          );
          setInviteReveal({
            label: `Password for ${created.email || email}`,
            value: password,
            note: "Share this password once so the new member can sign in.",
          });
        } else {
          const inv: AdminIssuedInvitation = await inviteAdminUser({
            email,
            role: inviteRole,
          });
          const invitedRow: AdminUserRow = {
            id: inv.user_id,
            email: inv.email || email,
            display_name: "",
            role: inv.role || inviteRole,
            status: "invited",
          };
          rememberCreated(invitedRow);
          setInviteReveal({
            label: `Invitation for ${inv.email} (expires ${new Date(inv.expires_at).toLocaleString()})`,
            value: inv.token,
            note: "Share it with the invitee; they redeem it to set a password.",
          });
        }
      },
      setActionErr,
      "could not add member",
    );
  }

  function finishInvite() {
    closeBackState();
    void refreshUsers();
  }

  function applyRole(u: AdminUserRow, role: string) {
    void run(
      async () => {
        const updated = await setAdminUserRole(u.id, role);
        setUsers((prev) =>
          (prev ?? []).map((x) =>
            x.id === u.id ? { ...x, ...updated, id: x.id, role: updated.role || role } : x,
          ),
        );
        setNotice(`Role updated to ${role} for ${u.email}`);
      },
      setActionErr,
      "could not change role",
    );
  }

  function changeRole(u: AdminUserRow, role: string) {
    if (!canManage || busy || role === u.role) return;
    const lastAdminDemote =
      u.role === "admin" &&
      u.status === "active" &&
      activeAdmins.length <= 1 &&
      role !== "admin";
    if (lastAdminDemote || (isSelf(u) && u.role === "admin" && role !== "admin")) {
      openSheet({ kind: "role", userId: u.id, nextRole: role });
      return;
    }
    applyRole(u, role);
  }

  function reactivateUser(u: AdminUserRow) {
    void run(
      async () => {
        const updated = await reactivateAdminUser(u.id);
        setUsers((prev) =>
          (prev ?? []).map((x) =>
            x.id === u.id ? { ...x, ...updated, id: x.id, status: updated.status || "active" } : x,
          ),
        );
        closeBackState();
        setNotice(`Reactivated ${u.email}`);
      },
      setActionErr,
      "could not change status",
    );
  }

  function confirmDeactivate(u: AdminUserRow) {
    void run(
      async () => {
        const updated = await deactivateAdminUser(u.id);
        setUsers((prev) =>
          (prev ?? []).map((x) =>
            x.id === u.id
              ? { ...x, ...updated, id: x.id, status: updated.status || "deactivated" }
              : x,
          ),
        );
        closeBackState();
        setNotice(`Deactivated ${u.email}`);
      },
      setActionErr,
      "could not change status",
    );
  }

  function setPassword(u: AdminUserRow, pw: string, generated: boolean) {
    void run(
      async () => {
        await resetAdminUserPassword(u.id, pw);
        closeBackState();
        if (generated) {
          setReveal({ label: `Password for ${u.email}`, value: pw });
        } else {
          setNotice(`Password reset for ${u.email}`);
        }
      },
      setActionErr,
      "could not reset password",
    );
  }

  function doRevokeSessions(u: AdminUserRow, alsoRevokeTokens: boolean) {
    void run(
      async () => {
        setRevokeSessionsErr(null);
        await revokeAdminUserSessions(u.id, { revokeApiTokens: alsoRevokeTokens });
        closeBackState();
        setNotice(
          `Sessions revoked for ${u.email}${
            alsoRevokeTokens ? " (user API tokens also revoked)" : ""
          }.`,
        );
        if (alsoRevokeTokens) {
          fetchAdminTokens()
            .then(setTokens)
            .catch(() => {});
        }
      },
      setRevokeSessionsErr,
      "could not revoke sessions",
    );
  }

  function confirmPurgeMemories(u: AdminUserRow) {
    void run(
      async () => {
        const res = await purgeAdminUserMemories(u.id);
        closeBackState();
        setNotice(`Deleted ${res.deleted} memories for ${u.email}`);
      },
      setActionErr,
      "could not purge memories",
    );
  }

  function issueToken() {
    void run(
      async () => {
        const t: AdminIssuedToken = await createAdminToken({
          name: tokenName.trim(),
          user_id: tokenUser || null,
          role: tokenRole,
        });
        setReveal({
          label: `API token "${t.name || t.token_prefix}"`,
          value: t.token,
          note: "Store this token securely; it is shown only once.",
        });
        setTokenName("");
        setTokenUser("");
        setTokenRole("viewer");
        fetchAdminTokens()
          .then(setTokens)
          .catch(() => {});
      },
      setTokensErr,
      "could not issue token",
    );
  }

  function confirmRevokeToken(t: AdminTokenView) {
    void run(
      async () => {
        await revokeAdminToken(t.id);
        setTokens((prev) =>
          (prev ?? []).map((x) => (x.id === t.id ? { ...x, active: false } : x)),
        );
        closeBackState();
        setNotice("API token revoked");
      },
      setActionErr,
      "could not revoke token",
    );
  }

  const tokenScope = (t: AdminTokenView) =>
    t.user_id
      ? (users ?? []).find((u) => u.id === t.user_id)?.email ?? t.user_id
      : "tenant";

  function renderSheet() {
    if (!sheet) return null;
    const close = closeBackState;

    if (sheet.kind === "invite") {
      if (inviteReveal) {
        return (
          <AuSheet
            key="invite-sheet"
            title={inviteMode === "direct" ? "Member created" : "Invitation created"}
            dialogLabel="Member invited"
            onClose={close}
            busy={busy}
          >
            {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
            <SecretReveal
              label={inviteReveal.label}
              value={inviteReveal.value}
              note={inviteReveal.note}
              onDone={finishInvite}
            />
          </AuSheet>
        );
      }
      return (
        <AuSheet
          key="invite-sheet"
          title="Invite member"
          onClose={close}
          busy={busy}
          footer={
            <>
              <button
                type="button"
                className="au-btn"
                onClick={close}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="button"
                className="au-btn au-btn-accent"
                disabled={busy || !inviteValid}
                onClick={submitInvite}
              >
                {inviteMode === "direct" ? "Add member" : "Invite member"}
              </button>
            </>
          }
        >
          {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
          <form
            onSubmit={(e: FormEvent) => {
              e.preventDefault();
              submitInvite();
            }}
          >
            <label className="au-field" style={{ marginTop: 0 }}>
              <span className="au-field-label">Email</span>
              <input
                type="email"
                className="au-inp"
                placeholder="email@example.com"
                aria-label="Invite email"
                data-au-focus=""
                value={inviteEmail}
                onChange={(e) => setInviteEmail(e.target.value)}
              />
            </label>
            <label className="au-field">
              <span className="au-field-label">Role</span>
              <select
                className="au-sel"
                aria-label="Invite role"
                value={inviteRole}
                onChange={(e) => setInviteRole(e.target.value)}
              >
                {ROLES.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            </label>
            <div role="radiogroup" aria-label="Invite mode" className="au-radio-list">
              <label className={`au-radio-card${inviteMode === "link" ? " au-selected" : ""}`}>
                <input
                  type="radio"
                  name="au-invite-mode"
                  aria-label="Send an invite link"
                  checked={inviteMode === "link"}
                  onChange={() => setInviteMode("link")}
                />
                <span>
                  <span className="au-radio-title">Send an invite link</span>
                  <span className="au-radio-sub">
                    Recipient sets their own password via the link.
                  </span>
                </span>
              </label>
              <label className={`au-radio-card${inviteMode === "direct" ? " au-selected" : ""}`}>
                <input
                  type="radio"
                  name="au-invite-mode"
                  aria-label="Create directly with a password now"
                  checked={inviteMode === "direct"}
                  onChange={() => setInviteMode("direct")}
                />
                <span>
                  <span className="au-radio-title">Create directly with a password now</span>
                  <span className="au-radio-sub">Account becomes active immediately.</span>
                </span>
              </label>
            </div>
            {inviteMode === "direct" && (
              <div className="au-field">
                <span className="au-field-label">Initial password</span>
                <div className="au-pw-row">
                  <input
                    type={inviteShowPw ? "text" : "password"}
                    className="au-inp"
                    placeholder="password"
                    aria-label="New member password"
                    value={invitePw}
                    onChange={(e) => setInvitePw(e.target.value)}
                  />
                  <button
                    type="button"
                    className="au-btn au-btn-sm"
                    onClick={() => {
                      setInvitePw(randomPassword());
                      setInviteShowPw(true);
                    }}
                  >
                    Generate
                  </button>
                  <button
                    type="button"
                    className="au-btn au-btn-sm"
                    onClick={() => setInviteShowPw((s) => !s)}
                  >
                    {inviteShowPw ? "Hide" : "Show"}
                  </button>
                </div>
              </div>
            )}
          </form>
        </AuSheet>
      );
    }

    if (sheet.kind === "tokenRevoke") {
      const t = (tokens ?? []).find((x) => x.id === sheet.tokenId);
      if (!t) return null;
      return (
        <AuSheet
          key={`token-revoke-${t.id}`}
          title="Revoke API token?"
          onClose={close}
          busy={busy}
          footer={
            <>
              <button
                type="button"
                className="au-btn"
                data-au-focus=""
                onClick={close}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="button"
                className="au-btn au-btn-danger"
                onClick={() => confirmRevokeToken(t)}
                disabled={busy}
              >
                Revoke
              </button>
            </>
          }
        >
          <p>{`Revoking "${t.name || t.token_prefix}…" immediately stops it from authenticating.`}</p>
          {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
        </AuSheet>
      );
    }

    const u = (users ?? []).find((x) => x.id === sheet.userId);
    if (!u) return null;
    const self = isSelf(u);
    const lastAdmin =
      u.role === "admin" && u.status === "active" && activeAdmins.length <= 1;

    if (sheet.kind === "user") {
      return (
        <AuSheet
          key={`user-${u.id}`}
          title="Member details"
          dialogLabel={`Member ${u.email}`}
          onClose={close}
          busy={busy}
          footer={
            <button type="button" className="au-btn" onClick={close} disabled={busy}>
              Done
            </button>
          }
        >
          <div className="au-email-block" data-status={u.status}>
            <span>{u.email}</span>
            {self && <span className="au-muted">(you)</span>}
          </div>
          <div className="au-role-row">
            <span className="au-muted">Role</span>
            {canManage ? (
              <select
                className="au-sel"
                aria-label={`Role for ${u.email}`}
                value={u.role}
                disabled={busy}
                onChange={(e) => changeRole(u, e.target.value)}
              >
                {ROLES.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            ) : (
              <span>{u.role}</span>
            )}
            <span className={`au-status au-status-${u.status}`}>{u.status}</span>
          </div>
          <div className="au-kv">
            <span className="au-kv-key">Last active</span>
            <span className="au-kv-val">
              {u.last_active ? new Date(u.last_active).toLocaleString() : "never"}
            </span>
          </div>
          <div className="au-kv">
            <span className="au-kv-key">Joined</span>
            <span className="au-kv-val">
              {u.created_at ? new Date(u.created_at).toLocaleDateString() : "—"}
            </span>
          </div>
          {(u.memory_count != null || u.memories != null) && (
            <div className="au-kv">
              <span className="au-kv-key">Memories</span>
              <span className="au-kv-val">{u.memory_count ?? u.memories} stored</span>
            </div>
          )}
          {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
          <div className="au-sec-head">
            <span>{canManage ? "Account actions" : "Member history"}</span>
          </div>
          <div className="au-account-grid">
            {canManage && (
              <>
                <button
                  type="button"
                  className="au-btn"
                  onClick={() => {
                    setResetPw("");
                    setResetShow(false);
                    setResetGenerated(false);
                    openSheet({ kind: "reset", userId: u.id });
                  }}
                  disabled={busy}
                >
                  Reset password
                </button>
                <button
                  type="button"
                  className="au-btn"
                  onClick={() => {
                    setNotice(null);
                    setActionErr(null);
                    setRevokeSessionsErr(null);
                    setSheet(null);
                    setRevokeSessionsFor(u);
                  }}
                  disabled={busy}
                >
                  Revoke sessions
                </button>
              </>
            )}
            <button
              type="button"
              className="au-btn"
              aria-expanded={false}
              onClick={() => openSheet({ kind: "history", userId: u.id })}
            >
              History
            </button>
            {canManage && (
              <>
                <button
                  type="button"
                  className="au-btn"
                  onClick={() => {
                    setNotice(null);
                    openSheet({ kind: "purge", userId: u.id });
                  }}
                  disabled={busy}
                >
                  Purge memories
                </button>
                <button
                  type="button"
                  className={`au-btn${u.status !== "deactivated" ? " au-btn-danger" : ""}`}
                  onClick={() => {
                    if (u.status === "deactivated") {
                      reactivateUser(u);
                    } else {
                      openSheet({ kind: "deactivate", userId: u.id });
                    }
                  }}
                  disabled={busy || (self && u.status !== "deactivated")}
                  title={
                    self && u.status !== "deactivated"
                      ? "You cannot deactivate your own account"
                      : u.status === "deactivated"
                        ? "Reactivate account"
                        : "Deactivate account"
                  }
                >
                  {u.status === "deactivated" ? "Reactivate" : "Deactivate"}
                </button>
              </>
            )}
          </div>
          {!canManage && (
            <p className="au-muted">Administrator role required to manage users.</p>
          )}
        </AuSheet>
      );
    }

    if (sheet.kind === "reset") {
      return (
        <AuSheet
          key={`reset-${u.id}`}
          title={`Reset password for ${u.email}`}
          onClose={close}
          busy={busy}
          footer={
            <>
              <button
                type="button"
                className="au-btn"
                onClick={close}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="button"
                className="au-btn au-btn-accent"
                disabled={resetPw.length === 0 || busy}
                onClick={() => setPassword(u, resetPw, resetGenerated)}
              >
                Set password
              </button>
            </>
          }
        >
          {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
          <p className="au-muted">
            Set a new password for <b>{u.email}</b>. This also revokes their active sessions.
          </p>
          <div className="au-pw-row">
            <input
              type={resetShow ? "text" : "password"}
              className="au-inp"
              aria-label="New password"
              data-au-focus=""
              value={resetPw}
              onChange={(e) => {
                setResetPw(e.target.value);
                setResetGenerated(false);
              }}
            />
            <button
              type="button"
              className="au-btn au-btn-sm"
              onClick={() => setResetShow((s) => !s)}
            >
              {resetShow ? "Hide" : "Show"}
            </button>
            <button
              type="button"
              className="au-btn au-btn-sm"
              onClick={() => {
                const p = randomPassword();
                setResetPw(p);
                setResetGenerated(true);
                setResetShow(true);
              }}
            >
              Generate
            </button>
          </div>
        </AuSheet>
      );
    }

    if (sheet.kind === "history") {
      const label = u.display_name || u.email;
      return (
        <AuSheet
          key={`history-${u.id}`}
          title={`History — ${label}`}
          onClose={close}
          wide
          history
          footer={
            <button type="button" className="au-btn" onClick={close}>
              Close
            </button>
          }
        >
          <UserHistoryPanel userId={u.id} userLabel={u.email} />
        </AuSheet>
      );
    }

    if (sheet.kind === "purge") {
      return (
        <AuSheet
          key={`purge-${u.id}`}
          title={`Purge memories for ${u.email}?`}
          onClose={close}
          busy={busy}
          footer={
            <>
              <button
                type="button"
                className="au-btn"
                data-au-focus=""
                onClick={close}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="button"
                className="au-btn au-btn-danger"
                onClick={() => confirmPurgeMemories(u)}
                disabled={busy}
              >
                Purge memories
              </button>
            </>
          }
        >
          <p>
            {`This permanently deletes all long-term memories of ${u.email} without ever displaying them. `}
            Their chats and documents are not deleted. This cannot be undone.
          </p>
          {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
        </AuSheet>
      );
    }

    if (sheet.kind === "deactivate") {
      return (
        <AuSheet
          key={`deactivate-${u.id}`}
          title={`Deactivate ${u.email}?`}
          onClose={close}
          busy={busy}
          footer={
            <>
              <button
                type="button"
                className="au-btn"
                data-au-focus=""
                onClick={close}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="button"
                className="au-btn au-btn-danger"
                onClick={() => confirmDeactivate(u)}
                disabled={busy}
              >
                Deactivate
              </button>
            </>
          }
        >
          <p>
            {"This immediately blocks all their sessions and API tokens."}
            {lastAdmin ? " This tenant will have no active admin left." : ""}
          </p>
          {lastAdmin && (
            <div className="au-banner au-banner-warn">
              This account is an active admin. Promote another admin first if you do not want to leave the tenant without an admin.
            </div>
          )}
          {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
        </AuSheet>
      );
    }

    const selfDemote = self && u.role === "admin" && sheet.nextRole !== "admin";
    return (
      <AuSheet
        key={`role-${u.id}-${sheet.nextRole}`}
        title={lastAdmin ? "Change role — guard check" : "Remove your own admin role?"}
        onClose={close}
        busy={busy}
        footer={
          <>
            <button
              type="button"
              className="au-btn"
              data-au-focus=""
              onClick={close}
              disabled={busy}
            >
              Cancel
            </button>
            <button
              type="button"
              className="au-btn au-btn-accent"
              disabled={lastAdmin || busy}
              onClick={() => {
                const next = sheet.nextRole;
                closeBackState();
                applyRole(u, next);
              }}
            >
              {lastAdmin ? "Confirm role change" : "Change my role"}
            </button>
          </>
        }
      >
        <p>
          {lastAdmin
            ? `Change ${u.email} from ${u.role} to ${sheet.nextRole}?`
            : "You are removing your own admin role; you may lose access to this page."}
        </p>
        {lastAdmin && (
          <div className="au-banner au-banner-danger">
            This account is the last active admin. Demoting it is blocked — promote another admin first.
          </div>
        )}
        {selfDemote && lastAdmin && (
          <p className="au-muted">You are removing your own admin role.</p>
        )}
        {actionErr && <p className="status-error" role="alert">{actionErr}</p>}
      </AuSheet>
    );
  }

  const loadErr = ctxErr || membersErr;

  return (
    <section className="au-root" aria-label="Users administration">
      <div className="au-head">
        <div className="au-head-main">
          <h3 className="au-tenant-name">{ctx ? ctx.tenant_name : "Your tenant"}</h3>
          {ctx && (
            <div className="au-tenant-meta">
              <IdChip
                id={ctx.tenant_id}
                describe={`tenant ID for ${ctx.tenant_name}`}
              />
              {users && (
                <span>
                  {users.length} member{users.length === 1 ? "" : "s"}
                </span>
              )}
            </div>
          )}
        </div>
        <div className="au-head-actions">
          <button
            type="button"
            className="au-btn au-btn-sm"
            onClick={() => setChangePwOpen(true)}
            disabled={busy}
          >
            Change password
          </button>
          <button
            type="button"
            className="au-btn au-btn-sm"
            onClick={loadAll}
            disabled={busy}
          >
            Refresh
          </button>
        </div>
      </div>

      {ctx && !canManage && (
        <div className="au-banner">
          Read-only member view — your role is <b>{ctx.role}</b>; administrator rights are needed
          to manage users.
        </div>
      )}

      {loadErr && (
        <div className="status-error au-banner au-banner-danger" role="alert">
          <span>{ctxErr ? `Could not load tenant context: ${loadErr}` : loadErr}</span>
          <button type="button" className="au-btn au-btn-sm" onClick={loadAll}>
            Retry
          </button>
        </div>
      )}

      <div className="au-sub-switch">
        <div className="au-seg" role="group" aria-label="Users section">
          <button
            type="button"
            className={`au-seg-btn${usersTab === "members" ? " au-on" : ""}`}
            aria-pressed={usersTab === "members"}
            onClick={() => setUsersTab("members")}
          >
            Members
          </button>
          <button
            type="button"
            className={`au-seg-btn${usersTab === "tokens" ? " au-on" : ""}`}
            aria-pressed={usersTab === "tokens"}
            onClick={() => setUsersTab("tokens")}
          >
            API tokens
          </button>
        </div>
        {usersTab === "members" && canManage && (
          <button
            type="button"
            className="au-btn au-btn-sm au-btn-accent"
            onClick={openInvite}
            disabled={busy}
          >
            + Invite member
          </button>
        )}
      </div>

      {reveal && (
        <SecretReveal
          label={reveal.label}
          value={reveal.value}
          note={reveal.note}
          onDone={() => setReveal(null)}
        />
      )}

      {usersTab === "members" ? (
        <>
          <div className="au-sec-head">
            <span>Members</span>
            <span className="au-muted" style={{ fontWeight: 400, fontSize: "11px" }}>
              Tap a member to manage
            </span>
          </div>
          {users === null ? (
            !membersErr && <p className="au-muted">Loading members…</p>
          ) : users.length === 0 ? (
            <p className="au-muted">No members yet. Invite the first member.</p>
          ) : (
            <div className="au-grid" aria-label="Members">
              {users.map((u) => {
                const self = isSelf(u);
                const display = u.display_name?.trim() || u.email.split("@")[0];
                return (
                  <button
                    key={u.id}
                    type="button"
                    className="au-tile"
                    data-status={u.status}
                    onClick={() => openSheet({ kind: "user", userId: u.id })}
                  >
                    <span className="au-tile-top">
                      <span className="au-tile-name">{display}</span>
                      <span className={`au-dot au-dot-${u.status}`} title={u.status} />
                    </span>
                    <span className="au-tile-email">{u.email}</span>
                    <span className="au-tile-sub">
                      <span>{`${u.role} · ${u.status}`}</span>
                      {self && <span className="au-tile-you"> (you)</span>}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          {actionErr && !sheet && !revokeSessionsFor && !changePwOpen && (
            <p className="status-error" role="alert">{actionErr}</p>
          )}
        </>
      ) : (
        <>
          <div className="au-sec-head">
            <span>API tokens</span>
          </div>
          {canManage ? (
            <>
              <div className="au-token-form">
                <label className="au-field">
                  <span className="au-field-label">Name</span>
                  <input
                    type="text"
                    className="au-inp"
                    placeholder="token name (optional)"
                    aria-label="Token name"
                    value={tokenName}
                    onChange={(e) => setTokenName(e.target.value)}
                  />
                </label>
                <label className="au-field">
                  <span className="au-field-label">Scope</span>
                  <select
                    className="au-sel"
                    aria-label="Token scope"
                    value={tokenUser}
                    onChange={(e) => setTokenUser(e.target.value)}
                  >
                    <option value="">Tenant-scoped</option>
                    {(users ?? []).map((u) => (
                      <option key={u.id} value={u.id}>
                        {u.email}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="au-field">
                  <span className="au-field-label">Role</span>
                  <select
                    className="au-sel"
                    aria-label="Token role"
                    value={tokenRole}
                    onChange={(e) => setTokenRole(e.target.value)}
                  >
                    {ROLES.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="au-token-form-submit">
                  <button
                    type="button"
                    className="au-btn au-btn-outline-accent"
                    onClick={issueToken}
                    disabled={busy}
                  >
                    Issue token
                  </button>
                </div>
              </div>
              {!tokenUser && tokenRole === "admin" && (
                <p className="au-muted" role="note">
                  A tenant-scoped token with the admin role is a full-access machine credential -
                  prefer viewer or editor unless the integration truly needs administration.
                </p>
              )}
              {tokenUser && (
                <p className="au-muted" role="note">
                  The role applies to tenant-scoped (machine) tokens only; a user-bound token acts
                  with the user&apos;s own role.
                </p>
              )}
            </>
          ) : (
            <p className="au-muted">
              Administrator role required to issue or revoke API tokens.
            </p>
          )}
          {tokensErr && (
            <p className="status-error" role="alert">
              {tokensErr}
            </p>
          )}
          {tokens === null ? (
            !tokensErr && <p className="au-muted">Loading tokens…</p>
          ) : tokens.length === 0 ? (
            <p className="au-muted">
              No API tokens issued yet. Issue one to let scripts and integrations call the API.
            </p>
          ) : (
            <ul className="au-token-list" aria-label="API tokens">
              {tokens.map((t) => (
                <li key={t.id} className="au-token-row" data-status={t.active ? "active" : "revoked"}>
                  <div className="au-token-top">
                    <span className="au-token-name">
                      {t.name || <span className="au-muted">(unnamed)</span>}
                    </span>
                    <span
                      className={`au-status ${t.active ? "au-status-active" : "au-status-deactivated"}`}
                    >
                      {t.active ? "active" : "revoked"}
                    </span>
                  </div>
                  <div className="au-token-meta">
                    <div className="au-token-kv">
                      <span className="au-muted">Prefix</span>
                      <code>{t.token_prefix}…</code>
                    </div>
                    <div className="au-token-kv">
                      <span className="au-muted">Scope</span>
                      <span>{tokenScope(t)}</span>
                    </div>
                    <div className="au-token-kv">
                      <span className="au-muted">Role</span>
                      <span>{t.user_id ? "per user" : t.role}</span>
                    </div>
                  </div>
                  {canManage && t.active && (
                    <div className="au-token-bottom">
                      <button
                        type="button"
                        className="au-btn au-btn-sm au-btn-danger"
                        onClick={() => openSheet({ kind: "tokenRevoke", tokenId: t.id })}
                        disabled={busy}
                      >
                        Revoke
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {renderSheet()}

      {revokeSessionsFor && (
        <RevokeSessionsDialog
          userEmail={revokeSessionsFor.email}
          busy={busy}
          error={revokeSessionsErr}
          onCancel={closeBackState}
          onConfirm={(alsoTokens) => doRevokeSessions(revokeSessionsFor, alsoTokens)}
        />
      )}
      {changePwOpen && <ChangePasswordModal onClose={closeBackState} />}

      <ActionToast
        open={notice !== null}
        message={notice ?? ""}
        onClose={() => setNotice(null)}
        variant="success"
      />
    </section>
  );
}
