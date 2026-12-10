export type Row = Record<string, any>;

/** Fired on any 401 so the app can drop back to the sign-in screen mid-session. */
export const AUTH_EVENT = "pipeline:auth-required";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    /** The parsed JSON error body, when there was one (e.g. `current_sha256`, `edit_via`, `holds`). */
    public body: Row = {},
  ) {
    super(message);
  }
}

async function handle(r: Response) {
  if (r.status === 401) {
    window.dispatchEvent(new Event(AUTH_EVENT));
    throw new ApiError(401, "Your session has ended. Sign in again.");
  }
  const ct = r.headers.get("content-type") || "";
  if (!r.ok) {
    const t = await r.text().catch(() => "");
    let msg = "";
    let body: Row = {};
    try {
      const j = JSON.parse(t);
      if (j && typeof j === "object") body = j;
      msg = String(j.error && j.error !== "Not Found" ? j.error : j.message || j.detail || "");
    } catch {
      msg = ct.includes("html") ? "" : t.slice(0, 240);
    }
    throw new ApiError(r.status, msg, body);
  }
  // An HTML page where JSON was expected means the server doesn't have this endpoint (SPA fallback).
  if (ct.includes("text/html")) throw new ApiError(404, "");
  return ct.includes("json") ? r.json() : r.text();
}

const json = (method: string) => (path: string, body?: unknown) =>
  fetch(path, {
    method,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  }).then(handle);

export const api = {
  get: (path: string) => fetch(path, { credentials: "same-origin" }).then(handle),
  post: json("POST"),
  put: json("PUT"),
  form: (path: string, form: FormData) => fetch(path, { method: "POST", credentials: "same-origin", body: form }).then(handle),
};

/** The server doesn't offer this endpoint yet (the backend is still being built). */
export const notAvailable = (e: unknown) => e instanceof ApiError && [404, 405, 501].includes(e.status);
export const isConflict = (e: unknown) => e instanceof ApiError && e.status === 409;

/** A sentence that says what happened and what to do next. */
export function errorText(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 401) return e.message;
    if (notAvailable(e)) return "This isn't available on the server yet. Try again later.";
    if (e.status === 409) return e.message ? `${cap(e.message)}. Refresh to see the latest state.` : "Someone or something changed this first. Refresh to see the latest state.";
    if (e.status === 400) return e.message ? `${cap(e.message)}.` : "The server didn't accept this. Check the values and try again.";
    if (e.status >= 500) return `The server had a problem${e.message ? ` (${e.message})` : ""}. Try again in a moment.`;
    return e.message ? cap(e.message) : `The request failed (code ${e.status}). Try again.`;
  }
  if (e instanceof TypeError) return "Couldn't reach the server. Check your connection and try again.";
  return e instanceof Error ? e.message : String(e);
}
const cap = (s: string) => (s ? s[0].toUpperCase() + s.slice(1).replace(/\.$/, "") : s);

export function parseJson(v: any) {
  if (v == null) return null;
  if (typeof v === "object") return "value" in v && typeof v.value === "string" ? safe(v.value) : v;
  return typeof v === "string" ? safe(v) : v;
}
function safe(s: string) {
  try {
    return JSON.parse(s);
  } catch {
    return s;
  }
}

// ---------------------------------------------------------------- formatting
export function toMs(t: any): number | null {
  if (!t) return null;
  const d = new Date(t).getTime();
  return isNaN(d) ? null : d;
}
export function fmtTime(t: any) {
  const ms = toMs(t);
  return ms == null ? "" : new Date(ms).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
export function fmtDate(t: any) {
  const ms = toMs(t);
  return ms == null ? "" : new Date(ms).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
/** "3 min ago", "in 2 h", "just now". */
export function relTime(t: any, now = Date.now()) {
  const ms = toMs(t);
  if (ms == null) return "";
  const diff = ms - now;
  const a = Math.abs(diff) / 1000;
  if (a < 45) return "just now";
  const f = a < 3600 ? `${Math.round(a / 60)} min` : a < 86400 ? `${Math.round(a / 3600)} h` : `${Math.round(a / 86400)} d`;
  return diff < 0 ? `${f} ago` : `in ${f}`;
}
export function usd(n: any) {
  const x = Number(n || 0);
  if (x > 0 && x < 0.01) return "<$0.01";
  return `$${x.toFixed(x < 100 ? 2 : 0)}`;
}
export function usd2(n: any) {
  const x = Number(n || 0);
  if (x > 0 && x < 0.01) return "<$0.01";
  return `$${x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
export const fmtNum = (n: any) => Number(n || 0).toLocaleString();
export function fmtBytes(n: any) {
  const x = Number(n || 0);
  if (x < 1024) return `${x} B`;
  if (x < 1024 ** 2) return `${(x / 1024).toFixed(1)} KB`;
  if (x < 1024 ** 3) return `${(x / 1024 ** 2).toFixed(1)} MB`;
  return `${(x / 1024 ** 3).toFixed(2)} GB`;
}
export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export const enc = encodeURIComponent;
export const filesLink = (path: string) => `/files?path=${enc(path)}`;
export const familyLink = (id: string, tab?: string) => `/families/${enc(id)}${tab ? `?tab=${tab}` : ""}`;
export const parentDir = (p: string) => p.replace(/\/[^/]+\/?$/, "") || "/";
