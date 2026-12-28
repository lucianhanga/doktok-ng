import { Platform } from "react-native";
import Constants from "expo-constants";

import { resolveBackendUrl } from "./backendUrl";

const hostUri =
  Constants.expoConfig?.hostUri ??
  (Constants as unknown as { manifest?: { debuggerHost?: string } }).manifest?.debuggerHost ??
  null;

export const BACKEND_URL = resolveBackendUrl({
  envUrl: process.env.EXPO_PUBLIC_BACKEND_URL,
  configBackendUrl: Constants.expoConfig?.extra?.backendUrl,
  hostUri,
  platform: Platform.OS,
});
