import React, { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import Markdown from "react-native-markdown-display";
import * as Sharing from "expo-sharing";
import { useNavigation } from "@react-navigation/native";

import { ApiError } from "../api/client";
import { AuthImage } from "../components/AuthImage";

const MD_RULES = {
  text: (
    node: { key: string; content: string },
    _children: unknown,
    _parent: unknown,
    styles: Record<string, unknown>,
    inheritedStyles: Record<string, unknown> = {},
  ) => (
    <Text key={node.key} style={[inheritedStyles, styles.text] as never} selectable>
      {node.content}
    </Text>
  ),
};
import {
  documentFileUrl,
  documentPageThumbnailUrl,
  documentThumbnailUrl,
  fetchDocument,
  fetchDocumentActivity,
  fetchDocumentContent,
  fetchDocumentEntities,
  fetchDocumentTags,
  type AuditEvent,
  type DocEntity,
} from "../api/documentDetail";
import {
  addDocumentNote,
  deleteDocumentNote,
  listDocumentNotes,
  type DocumentNote,
} from "../api/notes";
import type { DocumentTag, DokDocument } from "../api/documents";
import { TagChip } from "../components/TagChip";
import { useAuth } from "../auth/AuthContext";
import { shareVerifiedPdf } from "../pdf/pdfCache";
import { legacyPdfCacheFs } from "../pdf/nativePdfCache";
import { idleSlice, sliceFailed, sliceLoaded, type AsyncSlice } from "./detailState";
import { colors, spacing, typeScale } from "../theme";

type Tab = "content" | "entities" | "activity" | "notes";
const TABS: { id: Tab; label: string }[] = [
  { id: "content", label: "Content" },
  { id: "entities", label: "Entities" },
  { id: "activity", label: "Activity" },
  { id: "notes", label: "Notes" },
];

function docVersion(doc: DokDocument): string {
  return (
    doc.ingested_at ??
    (doc.metadata?.activated_at as string | undefined) ??
    doc.created_at
  );
}

function errorMessage(e: unknown, fallback: string): string {
  return e instanceof ApiError || e instanceof Error ? e.message : fallback;
}

export function DocumentDetailScreen({
  id,
  onOpenPdf,
  onBack,
}: {
  id: string;
  onOpenPdf?: (variant: "original" | "normalized", version?: string | null) => void;
  onBack?: () => void;
}) {
  const navigation = useNavigation();
  const { token } = useAuth();
  const [doc, setDoc] = useState<DokDocument | null>(null);
  const [tab, setTab] = useState<Tab>("content");
  const [contentSlice, setContentSlice] = useState<AsyncSlice<string>>(idleSlice);
  const [entitiesSlice, setEntitiesSlice] = useState<AsyncSlice<DocEntity[]>>(idleSlice);
  const [activitySlice, setActivitySlice] = useState<AsyncSlice<AuditEvent[]>>(idleSlice);
  const [notesSlice, setNotesSlice] = useState<AsyncSlice<DocumentNote[]>>(idleSlice);
  const [docTags, setDocTags] = useState<DocumentTag[]>([]);
  const [newNote, setNewNote] = useState("");
  const [noteBusy, setNoteBusy] = useState(false);
  const [initialError, setInitialError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [sharing, setSharing] = useState(false);

  const loadDoc = useCallback(async () => {
    if (!token) return;
    setInitialError(null);
    try {
      setDoc(await fetchDocument(id, token));
    } catch (e) {
      setInitialError(errorMessage(e, "failed to load document"));
    }
  }, [id, token]);

  const loadContent = useCallback(async () => {
    if (!token) return;
    setContentSlice((s) => ({ ...s, error: null }));
    try {
      setContentSlice(sliceLoaded(await fetchDocumentContent(id, token)));
    } catch (e) {
      setContentSlice((s) => sliceFailed(s, errorMessage(e, "failed to load content")));
    }
  }, [id, token]);

  const loadEntities = useCallback(async () => {
    if (!token) return;
    setEntitiesSlice((s) => ({ ...s, error: null }));
    try {
      setEntitiesSlice(sliceLoaded(await fetchDocumentEntities(id, token)));
    } catch (e) {
      setEntitiesSlice((s) => sliceFailed(s, errorMessage(e, "failed to load entities")));
    }
  }, [id, token]);

  const loadActivity = useCallback(async () => {
    if (!token) return;
    setActivitySlice((s) => ({ ...s, error: null }));
    try {
      setActivitySlice(sliceLoaded(await fetchDocumentActivity(id, token)));
    } catch (e) {
      setActivitySlice((s) => sliceFailed(s, errorMessage(e, "failed to load activity")));
    }
  }, [id, token]);

  const loadNotes = useCallback(async () => {
    if (!token) return;
    setNotesSlice((s) => ({ ...s, error: null }));
    try {
      setNotesSlice(sliceLoaded(await listDocumentNotes(id, token)));
    } catch (e) {
      setNotesSlice((s) => sliceFailed(s, errorMessage(e, "failed to load notes")));
    }
  }, [id, token]);

  const loadAll = useCallback(() => {
    void loadDoc();
    void loadContent();
    void loadEntities();
    void loadActivity();
    void loadNotes();
    if (token) {
      fetchDocumentTags(id, token)
        .then(setDocTags)
        .catch(() => setDocTags([]));
    }
  }, [id, token, loadDoc, loadContent, loadEntities, loadActivity, loadNotes]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  async function addNote() {
    const body = newNote.trim();
    if (!body || !token || noteBusy) return;
    setNoteBusy(true);
    setActionError(null);
    try {
      const note = await addDocumentNote(id, body, token);
      setNotesSlice((s) => ({ ...s, data: [note, ...(s.data ?? [])] }));
      setNewNote("");
    } catch (e) {
      setActionError(errorMessage(e, "failed to add the note"));
    } finally {
      setNoteBusy(false);
    }
  }

  function confirmDeleteNote(note: DocumentNote) {
    if (!token) return;
    Alert.alert("Delete note?", "the deletion is recorded in the audit log", [
      { text: "cancel", style: "cancel" },
      {
        text: "delete",
        style: "destructive",
        onPress: () => {
          void deleteDocumentNote(id, note.id, token)
            .then(() =>
              setNotesSlice((s) => ({
                ...s,
                data: (s.data ?? []).filter((n) => n.id !== note.id),
              })),
            )
            .catch((e) => setActionError(errorMessage(e, "failed to delete the note")));
        },
      },
    ]);
  }

  async function sharePdf(variant: "original" | "normalized") {
    if (!token || !doc) return;
    setSharing(true);
    setActionError(null);
    try {
      await shareVerifiedPdf(
        legacyPdfCacheFs,
        (uri, opts) => Sharing.shareAsync(uri, opts),
        {
          id: doc.id,
          variant,
          version: docVersion(doc),
          url: documentFileUrl(doc.id, variant),
          token,
          title: doc.title ?? doc.original_filename,
        },
      );
    } catch (e) {
      setActionError(errorMessage(e, "could not open the PDF"));
    } finally {
      setSharing(false);
    }
  }

  const goBack = () => (onBack ? onBack() : navigation.goBack());

  if (initialError && !doc) {
    return (
      <View style={styles.center}>
        <Text style={styles.error} role="alert">
          {initialError}
        </Text>
        <View style={styles.initialButtons}>
          <TouchableOpacity
            style={styles.retryBtn}
            onPress={loadAll}
            accessibilityRole="button"
            accessibilityLabel="retry loading document"
          >
            <Text style={styles.retryBtnText}>Retry</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={[styles.retryBtn, styles.backBtn]}
            onPress={goBack}
            accessibilityRole="button"
            accessibilityLabel="go back"
          >
            <Text style={styles.retryBtnText}>Back</Text>
          </TouchableOpacity>
        </View>
      </View>
    );
  }
  if (!doc) {
    return (
      <View style={styles.center}>
        <ActivityIndicator color={colors.accent} size="large" />
      </View>
    );
  }

  const pageCount = (doc.metadata?.page_count as number | undefined) ?? 0;
  const { data: content, error: contentError } = contentSlice;
  const { data: entities, error: entitiesError } = entitiesSlice;
  const { data: activity, error: activityError } = activitySlice;
  const { data: notes, error: notesError } = notesSlice;

  const renderErrorWithRetry = (msg: string, onRetry: () => void, label: string) => (
    <View style={styles.tabErrorBox} accessibilityRole="alert">
      <Text style={styles.tabErrorText}>{msg}</Text>
      <TouchableOpacity onPress={onRetry} accessibilityRole="button" accessibilityLabel={label}>
        <Text style={styles.retryLink}>Retry</Text>
      </TouchableOpacity>
    </View>
  );

  return (
    <ScrollView style={styles.root} contentContainerStyle={{ paddingBottom: spacing.xl }}>
      {actionError && (
        <View style={styles.actionBanner} accessibilityRole="alert">
          <Text style={styles.actionBannerText} selectable>
            {actionError}
          </Text>
          <TouchableOpacity
            onPress={() => setActionError(null)}
            accessibilityRole="button"
            accessibilityLabel="dismiss error"
          >
            <Text style={styles.retryLink}>dismiss</Text>
          </TouchableOpacity>
        </View>
      )}

      <View style={styles.header}>
        <Text style={typeScale.title} numberOfLines={2}>
          {doc.title || doc.original_filename}
        </Text>
        <Text style={typeScale.muted} numberOfLines={1}>
          {new Date(doc.created_at).toLocaleDateString()} · {doc.original_filename}
        </Text>
        {doc.status !== "active" && (
          <Text style={[styles.badge, { color: colors.warning }]}>{doc.status}</Text>
        )}
        {docTags.length > 0 && (
          <View style={styles.tagsRow}>
            {docTags.map((t) => (
              <TagChip key={t.id} name={t.name} color={t.color} />
            ))}
          </View>
        )}
      </View>

      {pageCount > 0 && (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.thumbs}>
          {Array.from({ length: Math.min(pageCount, 12) }, (_, i) => (
            <AuthImage
              key={i}
              uri={documentPageThumbnailUrl(doc.id, i + 1)}
              style={styles.thumb}
              resizeMode="cover"
            />
          ))}
        </ScrollView>
      )}
      {pageCount === 0 && token && (
        <AuthImage uri={documentThumbnailUrl(doc.id)} style={styles.thumbSingle} resizeMode="contain" />
      )}

      <View style={styles.actions}>
        <TouchableOpacity
          style={styles.actionBtn}
          onPress={() => (onOpenPdf ? onOpenPdf("original", docVersion(doc)) : void sharePdf("original"))}
          disabled={sharing}
        >
          <Text style={styles.actionText}>{sharing ? "opening…" : "view PDF"}</Text>
        </TouchableOpacity>
        {(doc.metadata?.system_document as string | undefined) && (
          <TouchableOpacity
            style={styles.actionBtn}
            onPress={() =>
              onOpenPdf ? onOpenPdf("normalized", docVersion(doc)) : void sharePdf("normalized")
            }
            disabled={sharing}
          >
            <Text style={styles.actionText}>view searchable</Text>
          </TouchableOpacity>
        )}
        <TouchableOpacity style={styles.actionBtn} onPress={() => void sharePdf("original")} disabled={sharing}>
          <Text style={styles.actionText}>share</Text>
        </TouchableOpacity>
      </View>

      <View style={styles.tabBar}>
        {TABS.map((t) => (
          <TouchableOpacity key={t.id} onPress={() => setTab(t.id)} style={[styles.tab, tab === t.id && styles.tabActive]}>
            <Text style={[styles.tabText, tab === t.id && styles.tabTextActive]}>{t.label}</Text>
          </TouchableOpacity>
        ))}
      </View>

      {tab === "content" && (
        <View>
          {contentError &&
            renderErrorWithRetry(contentError, () => void loadContent(), "retry content")}
          {!contentError && content === null ? (
            <ActivityIndicator color={colors.accent} style={styles.sectionSpinner} />
          ) : content !== null && content !== "" ? (
            <Markdown
              style={{ body: styles.md, heading3: styles.mdH, code_inline: styles.mdCode, fence: styles.mdCode }}
              rules={MD_RULES}
            >
              {content}
            </Markdown>
          ) : !contentError && content === "" ? (
            <Text style={typeScale.muted}>no extracted content yet</Text>
          ) : null}
        </View>
      )}

      {tab === "entities" && (
        <View>
          {entitiesError &&
            renderErrorWithRetry(entitiesError, () => void loadEntities(), "retry entities")}
          {!entitiesError && entities === null ? (
            <ActivityIndicator color={colors.accent} style={styles.sectionSpinner} />
          ) : entities && entities.length > 0 ? (
            entities.map((e, i) => (
              <View key={`${e.entity_type}-${e.normalized_value}-${i}`} style={styles.listRow}>
                <Text style={typeScale.body}>{e.normalized_value ?? "?"}</Text>
                <Text style={typeScale.small}>
                  {e.entity_type} · {e.frequency}×
                </Text>
              </View>
            ))
          ) : !entitiesError && entities ? (
            <Text style={typeScale.muted}>no entities extracted</Text>
          ) : null}
        </View>
      )}

      {tab === "activity" && (
        <View>
          {activityError &&
            renderErrorWithRetry(activityError, () => void loadActivity(), "retry activity")}
          {!activityError && activity === null ? (
            <ActivityIndicator color={colors.accent} style={styles.sectionSpinner} />
          ) : activity && activity.length > 0 ? (
            activity.map((ev) => (
              <View key={ev.id} style={styles.listRow}>
                <Text style={typeScale.body}>{ev.description || ev.event_type}</Text>
                <Text style={typeScale.small}>
                  {new Date(ev.timestamp).toLocaleString()} · {ev.actor}
                </Text>
              </View>
            ))
          ) : !activityError && activity ? (
            <Text style={typeScale.muted}>no activity yet</Text>
          ) : null}
        </View>
      )}

      {tab === "notes" && (
        <View>
          <View style={styles.noteAdd}>
            <TextInput
              style={styles.noteInput}
              value={newNote}
              onChangeText={setNewNote}
              placeholder="add a note…"
              placeholderTextColor={colors.muted}
              multiline
            />
            <TouchableOpacity
              style={[styles.noteBtn, (!newNote.trim() || noteBusy) && styles.noteBtnDisabled]}
              onPress={addNote}
              disabled={!newNote.trim() || noteBusy}
            >
              <Text style={styles.noteBtnText}>{noteBusy ? "adding…" : "add"}</Text>
            </TouchableOpacity>
          </View>
          {notesError && renderErrorWithRetry(notesError, () => void loadNotes(), "retry notes")}
          {!notesError && notes === null ? (
            <ActivityIndicator color={colors.accent} style={styles.sectionSpinner} />
          ) : notes && notes.length > 0 ? (
            notes.map((n) => (
              <TouchableOpacity
                key={n.id}
                style={styles.listRow}
                onLongPress={() => confirmDeleteNote(n)}
                activeOpacity={0.8}
              >
                <Text style={typeScale.body} selectable>
                  {n.body}
                </Text>
                <Text style={typeScale.small}>
                  {new Date(n.created_at).toLocaleString()} · {n.author_email}
                </Text>
              </TouchableOpacity>
            ))
          ) : !notesError && notes ? (
            <Text style={[typeScale.muted, styles.notesEmpty]}>no notes yet</Text>
          ) : null}
        </View>
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.bg },
  center: {
    flex: 1,
    backgroundColor: colors.bg,
    alignItems: "center",
    justifyContent: "center",
    padding: spacing.xl,
  },
  error: { color: colors.danger, padding: spacing.md, textAlign: "center" },
  initialButtons: { flexDirection: "row", gap: spacing.md, marginTop: spacing.lg },
  retryBtn: {
    backgroundColor: colors.surfaceAlt,
    borderColor: colors.accent,
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.sm,
  },
  backBtn: { borderColor: colors.borderStrong },
  retryBtnText: { ...typeScale.body, color: colors.accent },
  actionBanner: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.sm,
    backgroundColor: colors.surfaceAlt,
    borderColor: colors.danger,
    borderWidth: 1,
    borderRadius: 8,
    margin: spacing.md,
    marginBottom: 0,
    padding: spacing.sm + 2,
  },
  actionBannerText: { ...typeScale.small, color: colors.danger, flex: 1 },
  tabErrorBox: {
    marginHorizontal: spacing.md,
    marginTop: spacing.md,
    padding: spacing.md,
    borderColor: colors.danger,
    borderWidth: 1,
    borderRadius: 8,
    alignItems: "center",
    gap: spacing.sm,
  },
  tabErrorText: { ...typeScale.body, color: colors.danger, textAlign: "center" },
  retryLink: { ...typeScale.small, color: colors.accent, fontWeight: "700" },
  header: { padding: spacing.md, borderBottomColor: colors.border, borderBottomWidth: StyleSheet.hairlineWidth },
  badge: { ...typeScale.small, fontWeight: "700", textTransform: "uppercase", marginTop: spacing.xs },
  tagsRow: { flexDirection: "row", flexWrap: "wrap", gap: spacing.xs, marginTop: spacing.sm },
  thumbs: { paddingHorizontal: spacing.sm, marginTop: spacing.sm },
  thumb: { width: 120, height: 160, borderRadius: 6, marginHorizontal: spacing.xs, backgroundColor: colors.surfaceAlt },
  thumbSingle: { height: 200, margin: spacing.md, borderRadius: 8, backgroundColor: colors.surfaceAlt },
  actions: { flexDirection: "row", gap: spacing.sm, paddingHorizontal: spacing.md, marginTop: spacing.md },
  actionBtn: {
    backgroundColor: colors.surfaceAlt,
    borderColor: colors.borderStrong,
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  actionText: { ...typeScale.body, color: colors.accent },
  tabBar: { flexDirection: "row", borderBottomColor: colors.border, borderBottomWidth: 1, marginTop: spacing.md },
  tab: { flex: 1, alignItems: "center", paddingVertical: spacing.sm },
  tabActive: { borderBottomColor: colors.accent, borderBottomWidth: 2 },
  tabText: { ...typeScale.muted },
  tabTextActive: { color: colors.accent, fontWeight: "700" },
  sectionSpinner: { marginTop: spacing.xl },
  listRow: {
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm + 2,
    borderBottomColor: colors.border,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  md: { color: colors.text, paddingHorizontal: spacing.md, paddingTop: spacing.md },
  mdH: { color: colors.text, marginTop: spacing.md },
  mdCode: {
    color: colors.text,
    backgroundColor: colors.surfaceAlt,
    fontFamily: "Courier",
    borderColor: colors.border,
    borderWidth: 0,
  },
  noteAdd: {
    flexDirection: "row",
    alignItems: "flex-end",
    gap: spacing.sm,
    padding: spacing.md,
  },
  noteInput: {
    flex: 1,
    color: colors.text,
    backgroundColor: colors.surface,
    borderColor: colors.border,
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    maxHeight: 100,
    fontSize: 14,
  },
  noteBtn: {
    backgroundColor: colors.accent,
    borderRadius: 8,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.sm + 2,
  },
  noteBtnDisabled: { backgroundColor: colors.borderStrong },
  noteBtnText: { color: colors.bg, fontWeight: "700", fontSize: 14 },
  notesEmpty: { textAlign: "center", marginTop: spacing.lg },
});
