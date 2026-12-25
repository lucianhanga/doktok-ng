import { vi } from "vitest";

export interface FakeProgressEvent {
  lengthComputable: boolean;
  loaded: number;
  total: number;
}

export class FakeXMLHttpRequest {
  static instances: FakeXMLHttpRequest[] = [];
  static onSend: ((xhr: FakeXMLHttpRequest) => void) | null = null;

  method = "";
  url = "";
  body: FormData | null = null;
  timeout = 0;
  status = 0;
  responseText = "";
  aborted = false;
  sent = false;
  headers: Record<string, string> = {};
  upload: {
    onprogress: ((e: FakeProgressEvent) => void) | null;
  } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;

  constructor() {
    FakeXMLHttpRequest.instances.push(this);
  }

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string): void {
    this.headers[name] = value;
  }

  send(body: FormData): void {
    this.body = body;
    this.sent = true;
    FakeXMLHttpRequest.onSend?.(this);
  }

  abort(): void {
    if (this.aborted) return;
    this.aborted = true;
    this.onabort?.();
  }

  progress(loaded: number, total: number): void {
    this.upload.onprogress?.({ lengthComputable: true, loaded, total });
  }

  respond(status: number, body: unknown): void {
    this.status = status;
    this.responseText = typeof body === "string" ? body : JSON.stringify(body);
    this.onload?.();
  }

  failNetwork(): void {
    this.onerror?.();
  }

  failTimeout(): void {
    this.ontimeout?.();
  }

  fileNames(): string[] {
    return (this.body?.getAll("files") ?? []).map((f) => (f as File).name);
  }

  static reset(): void {
    FakeXMLHttpRequest.instances = [];
    FakeXMLHttpRequest.onSend = null;
  }

  static last(): FakeXMLHttpRequest {
    return FakeXMLHttpRequest.instances[FakeXMLHttpRequest.instances.length - 1];
  }
}

export function stubFakeXhr(): typeof FakeXMLHttpRequest {
  FakeXMLHttpRequest.reset();
  vi.stubGlobal("XMLHttpRequest", FakeXMLHttpRequest);
  return FakeXMLHttpRequest;
}
