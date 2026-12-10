import React, { FormEvent, useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "sonner";
import "@fontsource-variable/inter";
import "./styles.css";
import { api, ApiError, AUTH_EVENT, errorText } from "@/lib/api";
import { startLive } from "@/lib/live";
import { keys, queryClient } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/basic";
import { TooltipProvider } from "@/components/ui/overlay";
import { Shell } from "@/shell/shell";

function Login({ onDone }: { onDone: () => void }) {
  const [user, setUser] = useState("");
  const [pw, setPw] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr("");
    api
      .post("/api/login", { username: user, password: pw })
      .then(onDone)
      .catch((x) => setErr(x instanceof ApiError && x.status === 401 ? "That username and password don't match. Check them and try again." : errorText(x)))
      .finally(() => setBusy(false));
  };
  return (
    <main className="flex min-h-dvh items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex items-center gap-2 text-sm font-semibold">
          <span aria-hidden="true" className="inline-block size-5 rounded-md bg-foreground" />
          Task pipeline
        </div>
        <h1 className="text-2xl font-semibold tracking-tight">Sign in</h1>
        <p className="mt-1 text-muted-foreground">Use the dashboard username and password.</p>
        <form className="mt-8 grid gap-4" onSubmit={submit}>
          <Field label="Username" htmlFor="user">
            <Input id="user" name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} value={user} onChange={(e) => setUser(e.target.value)} autoFocus />
          </Field>
          <Field label="Password" htmlFor="pw">
            <Input id="pw" type="password" name="password" autoComplete="current-password" value={pw} onChange={(e) => setPw(e.target.value)} aria-invalid={!!err || undefined} />
          </Field>
          {err && (
            <p className="text-sm text-danger" role="alert">
              {err}
            </p>
          )}
          <Button type="submit" className="mt-2 w-full" disabled={busy || !user || !pw}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>
        </form>
      </div>
    </main>
  );
}

function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  useEffect(() => {
    api
      .get("/api/meta")
      .then((m) => {
        queryClient.setQueryData(keys.meta, m);
        setAuthed(true);
      })
      .catch((e) => setAuthed(!(e instanceof ApiError && e.status === 401)));
    const onAuth = () => {
      setAuthed(false);
      queryClient.clear();
    };
    window.addEventListener(AUTH_EVENT, onAuth);
    return () => window.removeEventListener(AUTH_EVENT, onAuth);
  }, []);
  useEffect(() => {
    if (authed) startLive();
  }, [authed]);
  if (authed === null) return <div className="min-h-dvh" aria-busy="true" />;
  if (!authed) return <Login onDone={() => setAuthed(true)} />;
  return (
    <BrowserRouter>
      <Shell />
    </BrowserRouter>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <TooltipProvider delayDuration={300}>
        <App />
        <Toaster theme="system" position="bottom-right" closeButton richColors={false} visibleToasts={4} toastOptions={{ duration: 6000, className: "font-sans" }} />
      </TooltipProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
