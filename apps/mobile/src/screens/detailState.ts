export interface AsyncSlice<T> {
  data: T | null;
  error: string | null;
}

export function idleSlice<T>(): AsyncSlice<T> {
  return { data: null, error: null };
}

export function sliceLoaded<T>(data: T): AsyncSlice<T> {
  return { data, error: null };
}

export function sliceFailed<T>(prev: AsyncSlice<T>, message: string): AsyncSlice<T> {
  return { data: prev.data, error: message };
}
