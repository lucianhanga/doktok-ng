import * as FileSystem from "expo-file-system/legacy";

import type { PdfCacheFs } from "./pdfCache";

export const legacyPdfCacheFs: PdfCacheFs = {
  cacheDir: FileSystem.cacheDirectory ?? "",
  async getInfo(uri) {
    const info = await FileSystem.getInfoAsync(uri);
    return info.exists ? { exists: true, size: info.size } : { exists: false };
  },
  readBase64(uri, position, length) {
    return FileSystem.readAsStringAsync(uri, {
      encoding: FileSystem.EncodingType.Base64,
      position,
      length,
    });
  },
  readText(uri) {
    return FileSystem.readAsStringAsync(uri, { encoding: FileSystem.EncodingType.UTF8 });
  },
  download(url, dest, headers) {
    return FileSystem.downloadAsync(url, dest, { headers });
  },
  move(from, to) {
    return FileSystem.moveAsync({ from, to });
  },
  delete(uri) {
    return FileSystem.deleteAsync(uri, { idempotent: true });
  },
  list(dir) {
    return FileSystem.readDirectoryAsync(dir);
  },
};
