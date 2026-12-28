import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { AppState } from "react-native";
import * as SecureStore from "expo-secure-store";
import AsyncStorage from "@react-native-async-storage/async-storage";

import { login as apiLogin, me as apiMe, type AuthUser } from "../api/auth";
import { ApiError, setAuthInterceptors } from "../api/client";
import {
  createSingleFlight,
  parseSavedCredentials,
  runColdStart,
  shouldRefreshToken,
  type ColdStartResult,
  type SavedCredentials,
} from "./authLogic";

export type { SavedCredentials } from "./authLogic";

const TOKEN_KEY = "doktok.auth.token";
const CREDS_KEY = "doktok.auth.creds";

async function kvGet(key: string): Promise<string | null> {
  try {
    const v = await SecureStore.getItemAsync(key);
    if (v !== null) return v;
  } catch {
    // keystore unavailable (emulator without a lock screen) -> fall through
  }
  return AsyncStorage.getItem(key);
}

async function kvSet(key: string, value: string): Promise<void> {
  try {
    await SecureStore.setItemAsync(key, value);
    return;
  } catch {
    // keystore unavailable -> AsyncStorage below
  }
  await AsyncStorage.setItem(key, value);
}

async function kvDelete(key: string): Promise<void> {
  try {
    await SecureStore.deleteItemAsync(key);
  } catch {
    // ignore - remove the fallback too
  }
  await AsyncStorage.removeItem(key);
}

interface AuthState {
  status: "loading" | "signedOut" | "signedIn";
  token: string | null;
  user: AuthUser | null;
  savedCredentials: SavedCredentials | null;
  offlineWarning: boolean;
  sessionMessage: string | null;
  signIn: (creds: SavedCredentials, opts?: { remember?: boolean }) => Promise<void>;
  signOut: () => Promise<void>;
  refreshSession: () => Promise<string>;
  retryConnection: () => Promise<void>;
}

const AuthContext = createContext<AuthState>({
  status: "loading",
  token: null,
  user: null,
  savedCredentials: null,
  offlineWarning: false,
  sessionMessage: null,
  signIn: async () => {},
  signOut: async () => {},
  refreshSession: async () => {
    throw new ApiError(401, "Session expired — sign in again");
  },
  retryConnection: async () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<AuthState["status"]>("loading");
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [savedCredentials, setSavedCredentials] = useState<SavedCredentials | null>(null);
  const [offlineWarning, setOfflineWarning] = useState(false);
  const [sessionMessage, setSessionMessage] = useState<string | null>(null);

  const tokenRef = useRef<string | null>(null);
  const credsRef = useRef<SavedCredentials | null>(null);
  const statusRef = useRef(status);
  statusRef.current = status;
  const loginAtRef = useRef<number | null>(null);

  const applyBootstrapResult = useCallback((r: ColdStartResult) => {
    tokenRef.current = r.token;
    credsRef.current = r.savedCredentials;
    loginAtRef.current = r.token ? Date.now() : null;
    setSavedCredentials(r.savedCredentials);
    setToken(r.token);
    setUser(r.user);
    setOfflineWarning(r.offlineWarning);
    setStatus(r.status);
  }, []);

  const runBootstrap = useCallback(
    () =>
      runColdStart({
        getCredsRaw: () => kvGet(CREDS_KEY),
        deleteCreds: () => kvDelete(CREDS_KEY),
        deleteToken: () => kvDelete(TOKEN_KEY),
        getSavedToken: () => kvGet(TOKEN_KEY),
        saveToken: (t) => kvSet(TOKEN_KEY, t),
        login: (c) => apiLogin(c.tenantId, c.email, c.password),
        me: (t) => apiMe(t),
      }),
    [],
  );

  useEffect(() => {
    let alive = true;
    void runBootstrap().then((r) => {
      if (alive) applyBootstrapResult(r);
    });
    return () => {
      alive = false;
    };
  }, [runBootstrap, applyBootstrapResult]);

  const clearSession = useCallback(async (message: string | null) => {
    tokenRef.current = null;
    credsRef.current = null;
    loginAtRef.current = null;
    await kvDelete(TOKEN_KEY).catch(() => {});
    await kvDelete(CREDS_KEY).catch(() => {});
    setToken(null);
    setUser(null);
    setSavedCredentials(null);
    setOfflineWarning(false);
    setSessionMessage(message);
    setStatus("signedOut");
  }, []);

  const refreshSession = useMemo(
    () =>
      createSingleFlight(async () => {
        const creds =
          credsRef.current ?? parseSavedCredentials(await kvGet(CREDS_KEY).catch(() => null));
        if (!creds) {
          await clearSession("Session expired — sign in again");
          throw new ApiError(401, "Session expired — sign in again");
        }
        try {
          const res = await apiLogin(creds.tenantId, creds.email, creds.password);
          tokenRef.current = res.access_token;
          loginAtRef.current = Date.now();
          await kvSet(TOKEN_KEY, res.access_token);
          setToken(res.access_token);
          setUser(res.user);
          setOfflineWarning(false);
          setStatus("signedIn");
          return res.access_token;
        } catch (e) {
          if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
            await clearSession("Session expired — sign in again");
          } else {
            setOfflineWarning(true);
          }
          throw e;
        }
      }),
    [clearSession],
  );

  useEffect(() => {
    setAuthInterceptors({ refreshSession, getCurrentToken: () => tokenRef.current });
    return () => setAuthInterceptors(null);
  }, [refreshSession]);

  useEffect(() => {
    const sub = AppState.addEventListener("change", (next) => {
      if (next !== "active" || statusRef.current !== "signedIn") return;
      if (shouldRefreshToken(tokenRef.current, Date.now(), 2 * 60 * 1000, loginAtRef.current)) {
        void refreshSession().catch(() => {});
      }
    });
    return () => sub.remove();
  }, [refreshSession]);

  const signIn = useCallback(async (creds: SavedCredentials, opts?: { remember?: boolean }) => {
    const clean: SavedCredentials = {
      tenantId: creds.tenantId.trim(),
      email: creds.email.trim(),
      password: creds.password,
    };
    const res = await apiLogin(clean.tenantId, clean.email, clean.password);
    await kvSet(TOKEN_KEY, res.access_token);
    if (opts?.remember !== false) {
      await kvSet(CREDS_KEY, JSON.stringify(clean));
      credsRef.current = clean;
      setSavedCredentials(clean);
    } else {
      await kvDelete(CREDS_KEY);
      credsRef.current = null;
      setSavedCredentials(null);
    }
    tokenRef.current = res.access_token;
    loginAtRef.current = Date.now();
    setToken(res.access_token);
    setUser(res.user);
    setOfflineWarning(false);
    setSessionMessage(null);
    setStatus("signedIn");
  }, []);

  const signOut = useCallback(async () => {
    await clearSession(null);
  }, [clearSession]);

  const retryConnection = useCallback(async () => {
    const r = await runBootstrap();
    applyBootstrapResult(r);
  }, [runBootstrap, applyBootstrapResult]);

  const value = useMemo(
    () => ({
      status,
      token,
      user,
      savedCredentials,
      offlineWarning,
      sessionMessage,
      signIn,
      signOut,
      refreshSession,
      retryConnection,
    }),
    [
      status,
      token,
      user,
      savedCredentials,
      offlineWarning,
      sessionMessage,
      signIn,
      signOut,
      refreshSession,
      retryConnection,
    ],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  return useContext(AuthContext);
}
