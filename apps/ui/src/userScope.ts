// Per-principal browser-storage key scoping (#1202). Pure key builders + draft cleanup so session,
// preference, and chat modules share one format without circular imports.

export const CHAT_DRAFT_KEY_PREFIX = "doktok.chat.composerDraft";
export const LEGACY_CHAT_DRAFT_KEY = "doktok.chat.composerDraft";
export const LAST_THREAD_KEY_PREFIX = "doktok.chat.lastThread";
export const LEGACY_LAST_THREAD_KEY = "doktok.chat.lastThread";

/** Namespace a local/sessionStorage key by tenant_id + principal id (user id or token/operator id). */
export function scopedUserKey(base: string, tenantId: string, principalId: string): string {
  return `${base}.${encodeURIComponent(tenantId)}.${encodeURIComponent(principalId)}`;
}

export function chatDraftStorageKey(
  tenantId: string,
  principalId: string,
  threadId: string | null,
): string {
  return `${scopedUserKey(CHAT_DRAFT_KEY_PREFIX, tenantId, principalId)}.${encodeURIComponent(
    threadId ?? "new",
  )}`;
}

export function lastThreadStorageKey(tenantId: string, principalId: string): string {
  return scopedUserKey(LAST_THREAD_KEY_PREFIX, tenantId, principalId);
}

/** Clear unsent composer drafts in this tab on logout / account switch (all principals, tab-local). */
export function clearComposerDrafts(): void {
  try {
    const toRemove: string[] = [];
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const k = sessionStorage.key(i);
      if (k && (k === CHAT_DRAFT_KEY_PREFIX || k.startsWith(`${CHAT_DRAFT_KEY_PREFIX}.`))) {
        toRemove.push(k);
      }
    }
    for (const k of toRemove) sessionStorage.removeItem(k);
  } catch {
    /* sessionStorage unavailable */
  }
}
