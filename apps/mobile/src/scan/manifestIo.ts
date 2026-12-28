import * as FileSystem from "expo-file-system/legacy";

import { SCAN_MANIFEST_FILENAME, type ManifestIo } from "./manifest";

export const manifestIo: ManifestIo = {
  read(uri) {
    return FileSystem.readAsStringAsync(uri, { encoding: FileSystem.EncodingType.UTF8 });
  },
  write(uri, text) {
    return FileSystem.writeAsStringAsync(uri, text, { encoding: FileSystem.EncodingType.UTF8 });
  },
  move(from, to) {
    return FileSystem.moveAsync({ from, to });
  },
  delete(uri) {
    return FileSystem.deleteAsync(uri, { idempotent: true });
  },
  async exists(uri) {
    return (await FileSystem.getInfoAsync(uri)).exists;
  },
};

export const scanManifestUri: string | null = FileSystem.documentDirectory
  ? `${FileSystem.documentDirectory}${SCAN_MANIFEST_FILENAME}`
  : null;
