// Files tab: a draft's files as a tree, a viewer, a plain code editor with a diff preview, and per-file history.
// GET .../versions/{v}/tree, GET/PUT .../file, GET .../file-history. Saving a draft that already has test results
// makes a new draft; the server answers 409 if the file changed meanwhile (or for instruction.md).
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ChevronRight, File, Folder, FolderOpen, History, Lock, PenLine, RefreshCw, TriangleAlert } from "lucide-react";
import { api, ApiError, enc, errorText, filesLink, fmtBytes, fmtTime, isConflict, notAvailable, plural, Row } from "@/lib/api";
import { actorName, draftName } from "@/lib/glossary";
import { act, keys, queryClient, useDraftFile, useFileHistory, useTree } from "@/lib/query";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card, Field, Input } from "@/components/ui/basic";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle, Select } from "@/components/ui/overlay";
import { Details, EmptyState, ErrorState, LoadingRows, NotAvailable } from "@/components/common";
import { CopyButton } from "./family-parts";

// GET .../tree -> {family_id, version, root, files: [{path, size, editable, edit_via?, warning?: true}], truncated, edits_create_version}.
type Entry = { path: string; size?: number; private?: boolean; warning?: boolean; editable?: boolean };
type Node = { name: string; path: string; dirs: Map<string, Node>; files: Entry[] };

function entriesOf(d: unknown): Entry[] {
  const raw: unknown[] = Array.isArray(d) ? d : d && typeof d === "object" ? ((d as Row).files || (d as Row).entries || (d as Row).tree || []) : [];
  const out: Entry[] = [];
  const walk = (xs: unknown[], prefix: string) => {
    for (const x of xs) {
      if (typeof x === "string") {
        if (!x.endsWith("/")) out.push({ path: prefix + x });
        continue;
      }
      const r = (x || {}) as Row;
      const p = String(r.path || (r.name ? prefix + r.name : ""));
      if (Array.isArray(r.children)) walk(r.children, p.endsWith("/") ? p : `${p}/`);
      else if (p && !r.dir && r.type !== "dir") out.push({ path: p.replace(/^\.\//, ""), size: r.size, private: r.private, warning: r.warning === true, editable: r.editable });
    }
  };
  walk(raw, "");
  return out.sort((a, b) => a.path.localeCompare(b.path));
}
function buildTree(es: Entry[]): Node {
  const root: Node = { name: "", path: "", dirs: new Map(), files: [] };
  for (const e of es) {
    const parts = e.path.split("/");
    let n = root;
    for (const part of parts.slice(0, -1)) {
      if (!n.dirs.has(part)) n.dirs.set(part, { name: part, path: n.path ? `${n.path}/${part}` : part, dirs: new Map(), files: [] });
      n = n.dirs.get(part)!;
    }
    n.files.push(e);
  }
  return root;
}
const isInstruction = (p: string) => p === "instruction.md";
/** Hidden test cases and truth (tests/private/**): the server flags them with `warning`; editing them changes the grading. */
const isPrivate = (p: string, e?: Entry) => !!(e?.warning || e?.private) || /^tests\/private\//.test(p);

// ---------------------------------------------------------------- tab section
export function DraftFiles({ id, versions, trials, runs, initial, onInstruction }: { id: string; versions: Row[]; trials: Row[]; runs: Row[]; initial: number | null; onInstruction: () => void }) {
  const nums = versions.map((v) => Number(v.version));
  const [version, setVersion] = useState<number | null>(initial ?? nums[nums.length - 1] ?? null);
  const [path, setPath] = useState<string | null>(null);
  const [saved, setSaved] = useState<Row | null>(null);
  useEffect(() => {
    if (version == null && nums.length) setVersion(initial ?? nums[nums.length - 1]);
  }, [nums, initial, version]);
  const tree = useTree(id, version);
  const entries = useMemo(() => entriesOf(tree.data), [tree.data]);
  const root = useMemo(() => buildTree(entries), [entries]);
  if (!nums.length) return null;
  // The server decides whether an edit makes a new draft (`edits_create_version`); test results are only the fallback.
  const treeData: Row = tree.data && typeof tree.data === "object" && !Array.isArray(tree.data) ? (tree.data as Row) : {};
  const hasResults = (v: number) => (typeof treeData.edits_create_version === "boolean" && Number(treeData.version) === v ? treeData.edits_create_version : trials.some((t) => Number(t.version) === v) || runs.some((r) => Number(r.version) === v));
  const next = Math.max(...nums) + 1;
  const vRow = versions.find((v) => Number(v.version) === version);
  return (
    <section aria-labelledby="df-h" className="grid gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="df-h" className="text-[15px] font-semibold tracking-tight">
          Draft files
        </h2>
        <Select
          value={String(version ?? "")}
          onValueChange={(v) => {
            setVersion(Number(v));
            setPath(null);
          }}
          label="Draft"
          className="w-40"
          options={[...nums].reverse().map((v) => ({ value: String(v), label: `${draftName(v)}${versions.find((x) => Number(x.version) === v)?.mode === "manual" ? " · edited by you" : ""}` }))}
        />
      </div>
      {version != null && treeData.edits_create_version === true && Number(treeData.version) === version && (
        <p className="text-[13px] text-muted-foreground">
          {draftName(version)} already has test results or a package (or lives outside the pipeline), so saving an edit makes a new draft and leaves {draftName(version)} as it is.
        </p>
      )}
      {saved?.created_version && (
        <p role="status" className="rounded-lg bg-primary-soft px-4 py-3 text-sm">
          <b className="font-medium">Saved as {draftName(saved.version)}</b>, made from {draftName(saved.from_version)}. Nothing runs by itself: use “Continue with this draft” (Drafts tab or More menu) when you want the checks, review and model tests to run on it.
        </p>
      )}
      {treeData.truncated && <p className="text-[13px] text-warning">This draft has more than 5,000 files; only the first 5,000 are listed.</p>}
      {tree.isLoading ? (
        <LoadingRows rows={6} />
      ) : tree.error && !tree.data ? (
        notAvailable(tree.error) ? (
          <NotAvailable what="Viewing and editing a draft's files" onRetry={() => tree.refetch()} />
        ) : (
          <ErrorState error={tree.error} onRetry={() => tree.refetch()} what="this draft's files" />
        )
      ) : !entries.length ? (
        <EmptyState title={`${draftName(version)} has no files to show`} icon={<FolderOpen />}>
          {vRow?.path ? (
            <Link to={filesLink(vRow.path)} className="text-primary hover:underline">
              Open its folder
            </Link>
          ) : null}
        </EmptyState>
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-[17rem_minmax(0,1fr)]">
          <Card className="max-h-[70vh] overflow-auto p-2">
            <nav aria-label={`Files in ${draftName(version)}`}>
              <TreeView node={root} selected={path} onSelect={setPath} depth={0} />
            </nav>
          </Card>
          <div className="min-w-0">
            {path && version != null ? (
              <FileView
                key={`${version}:${path}`}
                id={id}
                version={version}
                path={path}
                entry={entries.find((e) => e.path === path)}
                hasResults={hasResults(version)}
                next={next}
                folder={vRow?.path}
                onInstruction={onInstruction}
                onSaved={(v, info) => {
                  setSaved(info?.created_version ? info : null);
                  if (v !== version) setVersion(v);
                }}
              />
            ) : (
              <EmptyState title="Choose a file" icon={<File />}>
                Pick a file on the left to read it. Files you can change have an Edit button.
              </EmptyState>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

function TreeView({ node, selected, onSelect, depth }: { node: Node; selected: string | null; onSelect: (p: string) => void; depth: number }) {
  const dirs = [...node.dirs.values()].sort((a, b) => a.name.localeCompare(b.name));
  return (
    <ul className="grid gap-px">
      {dirs.map((d) => (
        <DirItem key={d.path} d={d} selected={selected} onSelect={onSelect} depth={depth} />
      ))}
      {node.files.map((f) => {
        const name = f.path.split("/").pop() || f.path;
        const on = selected === f.path;
        return (
          <li key={f.path}>
            <button
              type="button"
              aria-current={on ? "true" : undefined}
              onClick={() => onSelect(f.path)}
              className={cn("flex w-full min-w-0 items-center gap-1.5 rounded-md py-1 pr-2 text-left text-[13px] transition-colors", on ? "bg-accent font-medium" : "hover:bg-muted/60")}
              style={{ paddingLeft: `${depth * 14 + 22}px` }}
            >
              <File className="size-3.5 shrink-0 text-subtle" />
              <span className="min-w-0 flex-1 truncate">{name}</span>
              {isPrivate(f.path, f) && <Lock className="size-3 shrink-0 text-warning" aria-label="private test file" />}
            </button>
          </li>
        );
      })}
    </ul>
  );
}
function DirItem({ d, selected, onSelect, depth }: { d: Node; selected: string | null; onSelect: (p: string) => void; depth: number }) {
  const [open, setOpen] = useState(depth === 0 || !!selected?.startsWith(`${d.path}/`));
  return (
    <li>
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex w-full items-center gap-1.5 rounded-md py-1 pr-2 text-left text-[13px] hover:bg-muted/60" style={{ paddingLeft: `${depth * 14 + 4}px` }}>
        <ChevronRight className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
        {open ? <FolderOpen className="size-3.5 shrink-0 text-muted-foreground" /> : <Folder className="size-3.5 shrink-0 text-muted-foreground" />}
        <span className="truncate">{d.name}</span>
      </button>
      {open && <TreeView node={d} selected={selected} onSelect={onSelect} depth={depth + 1} />}
    </li>
  );
}

// ---------------------------------------------------------------- one file
function FileView({
  id,
  version,
  path,
  entry,
  hasResults,
  next,
  folder,
  onInstruction,
  onSaved,
}: {
  id: string;
  version: number;
  path: string;
  entry?: Entry;
  hasResults: boolean;
  next: number;
  folder?: string;
  onInstruction: () => void;
  onSaved: (v: number, info?: Row) => void;
}) {
  // GET .../file -> {path, version, size, sha256, content, binary, too_large, editable, edit_via?, warning, edits_create_version, note}.
  const q = useDraftFile(id, version, path);
  const f: Row = q.data || {};
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [review, setReview] = useState(false);
  const [conflict, setConflict] = useState("");
  const [busy, setBusy] = useState(false);
  // What you started editing from: the diff and the conflict check use this, even if the file refreshes meanwhile.
  const [base, setBase] = useState<{ content: string; sha?: string }>({ content: "" });
  const content = typeof f.content === "string" ? f.content : "";
  const priv = isPrivate(path, entry) || !!f.warning;
  const instr = isInstruction(path) || !!f.edit_via;
  const editable = f.editable !== false && entry?.editable !== false && !f.binary && !f.too_large && !instr;
  const makesDraft = typeof f.edits_create_version === "boolean" ? f.edits_create_version : hasResults;

  const start = () => {
    setBase({ content, sha: f.sha256 });
    setText(content);
    setNote("");
    setConflict("");
    setEditing(true);
  };
  const reload = async () => {
    const r = await q.refetch();
    const c = typeof r.data?.content === "string" ? r.data.content : "";
    setBase({ content: c, sha: r.data?.sha256 });
    setText(c);
    setConflict("");
  };
  const save = async () => {
    setBusy(true);
    setConflict("");
    // PUT -> {version, sha256, path, from_version, created_version, warning, next?} (or {unchanged: true}).
    // 409: {current_sha256} when the file changed meanwhile, {edit_via} for instruction.md, or a reason (an agent is working in it).
    const r = await act(() => api.put(`/api/families/${enc(id)}/versions/${version}/file`, { path, content: text, note: note.trim(), base_sha256: base.sha }) as Promise<Row>, {
      loading: "Saving…",
      success: (d: Row) => (d?.unchanged ? "Nothing changed, so nothing was saved" : d?.created_version || (d?.version != null && Number(d.version) !== version) ? `Saved as ${draftName(d.version)}. Nothing runs until you continue with it.` : `Saved ${path}`),
      error: (e) =>
        isConflict(e)
          ? (e as ApiError).body?.edit_via
            ? "instruction.md can only be changed in the Instruction tab."
            : (e as ApiError).body?.current_sha256
              ? "The file changed meanwhile — reload it, then make your change again."
              : `Not saved: ${(e as ApiError).message || "the server refused the edit"}.`
          : errorText(e),
      invalidate: [keys.family(id), ["family", id, "tree"], ["family", id, "file-history"], keys.events(id)],
    });
    setBusy(false);
    if (r.ok) {
      const nv = r.data?.version != null ? Number(r.data.version) : version;
      queryClient.invalidateQueries({ queryKey: ["family", id, "file"] });
      setReview(false);
      setEditing(false);
      onSaved(nv, r.data || undefined);
    } else if (isConflict(r.error)) {
      const err = r.error as ApiError;
      setReview(false);
      if (err.body?.edit_via) onInstruction();
      else setConflict(err.body?.current_sha256 ? `${err.message || "The file changed since you loaded it"} (now ${String(err.body.current_sha256).slice(0, 10)})` : `!${err.message || "The server refused the edit"}`);
    }
  };

  if (q.isLoading) return <LoadingRows rows={8} />;
  if (q.error && !q.data) return notAvailable(q.error) ? <NotAvailable what="Opening a draft's files" onRetry={() => q.refetch()} /> : <ErrorState error={q.error} onRetry={() => q.refetch()} what="this file" />;
  const changed = editing && text !== base.content;
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 font-mono text-[13px] break-all">
          {path}
          <span className="ml-2 font-sans text-xs text-muted-foreground">
            {draftName(version)}
            {entry?.size != null ? ` · ${fmtBytes(entry.size)}` : ""}
            {f.size != null && entry?.size == null ? ` · ${fmtBytes(f.size)}` : ""}
            {f.sha256 ? ` · ${String(f.sha256).slice(0, 10)}` : ""}
          </span>
        </p>
        <div className="flex flex-wrap gap-2">
          {instr ? (
            <Button variant="outline" size="sm" onClick={onInstruction}>
              <PenLine /> Edit in the Instruction tab
            </Button>
          ) : editing ? (
            <Button variant="ghost" size="sm" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          ) : editable ? (
            <Button variant="outline" size="sm" onClick={start}>
              <PenLine /> Edit
            </Button>
          ) : null}
          {!editing && content && <CopyButton text={content} label="Copy the file's contents" />}
        </div>
      </div>
      {priv && (
        <p className="flex items-start gap-2 rounded-lg bg-warning-soft px-3 py-2 text-[13px]">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" />
          <span>
            <b className="font-medium">Private test file.</b> The models being tested never see it, and it decides how every attempt is graded. A change here changes every result, so the draft's checks and model tests need to run again.
            {f.warning && <span className="mt-1 block text-muted-foreground">Server: {String(f.warning)}.</span>}
          </span>
        </p>
      )}
      {conflict && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-danger-soft px-4 py-3 text-sm">
          {conflict.startsWith("!") ? (
            <span>
              <b className="font-medium">Not saved.</b> <span className="text-muted-foreground">{conflict.slice(1).replace(/\.$/, "")}. Your edits are kept below the message; copy them if you need them.</span>
            </span>
          ) : (
            <span>
              <b className="font-medium">The file changed meanwhile — reload.</b> <span className="text-muted-foreground">{`${conflict.replace(/\.$/, "")}. `}Reloading replaces your edits, so copy them first if you need them.</span>
            </span>
          )}
          <span className="flex gap-2">
            <CopyButton text={text} label="Copy your edits" />
            <Button variant="outline" size="sm" onClick={reload}>
              <RefreshCw /> Reload
            </Button>
          </span>
        </div>
      )}
      {f.too_large ? (
        <EmptyState title="This file is too large to show here" icon={<File />}>
          Files over 2 MB can't be shown or edited here.{" "}
          {folder && (
            <Link to={filesLink(`${folder}/${path}`)} className="text-primary hover:underline">
              Open it in Files
            </Link>
          )}
        </EmptyState>
      ) : f.binary ? (
        <EmptyState title="This is a binary file" icon={<File />}>
          It can't be shown or edited here.{" "}
          {folder && (
            <Link to={filesLink(`${folder}/${path}`)} className="text-primary hover:underline">
              Open it in Files
            </Link>
          )}
        </EmptyState>
      ) : editing ? (
        <div className="grid gap-3">
          <CodeEditor value={text} onChange={setText} label={`Edit ${path}`} />
          <div className="flex flex-wrap items-end gap-3">
            <Field label="What did you change and why? (required)" htmlFor="fe-note" className="min-w-0 flex-1 basis-72">
              <Input id="fe-note" value={note} onChange={(e) => setNote(e.target.value)} placeholder="For example: fix the off-by-one in the window size" />
            </Field>
            <Button disabled={!changed || !note.trim()} onClick={() => setReview(true)}>
              Review and save…
            </Button>
          </div>
          {!changed && <p className="text-xs text-muted-foreground">No changes yet.</p>}
        </div>
      ) : (
        <CodeView text={content} />
      )}
      {!editable && !instr && !f.binary && !f.too_large && <p className="text-xs text-muted-foreground">This file can't be edited here.</p>}
      <Details label={<span className="inline-flex items-center gap-1">
            <History className="size-3.5" /> History of this file
          </span>}>
        <FileHistory id={id} version={version} path={path} />
      </Details>

      <Dialog open={review} onOpenChange={setReview}>
        <DialogContent className="max-w-3xl" aria-describedby="fr-desc">
          <DialogTitle>Save {path}?</DialogTitle>
          <DialogDescription id="fr-desc" asChild>
            <div className="grid gap-2">
              {makesDraft ? (
                <>
                  <p>
                    <b className="text-foreground">This creates {draftName(next)}</b> because {draftName(version)} already has test results. {draftName(version)} stays exactly as it was; {draftName(next)} gets your change (its instruction.md is reset, so you write the instruction again at the gate).
                  </p>
                  <p>Nothing runs by itself. To check and test {draftName(next)}, use “Continue with this draft” afterwards.</p>
                </>
              ) : (
                <p>This changes {draftName(version)} in place. It has no test results yet, so nothing needs to run again.</p>
              )}
              {priv && <p className="text-warning">This is a private test file: it changes how every attempt is graded.</p>}
              <p>
                Your note: <span className="text-foreground">“{note.trim()}”</span>
              </p>
            </div>
          </DialogDescription>
          <DiffView a={base.content} b={text} />
          <DialogFooter>
            <Button variant="outline" onClick={() => setReview(false)}>
              Keep editing
            </Button>
            <Button disabled={busy} onClick={save}>
              {busy ? "Saving…" : makesDraft ? `Save as ${draftName(next)}` : "Save"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function FileHistory({ id, version, path }: { id: string; version: number; path: string }) {
  const q = useFileHistory(id, version, path);
  if (q.isLoading) return <LoadingRows rows={3} />;
  if (q.error && !q.data) return notAvailable(q.error) ? <NotAvailable what="File history" onRetry={() => q.refetch()} /> : <ErrorState error={q.error} onRetry={() => q.refetch()} what="the history" />;
  const rows = [...(q.data || [])].sort((a, b) => String(b.ts || "").localeCompare(String(a.ts || "")));
  if (!rows.length) return <p className="text-sm text-muted-foreground">No edits yet. This file is as the pipeline built it.</p>;
  return (
    <ol className="grid gap-2">
      {rows.map((h, i) => (
        <li key={i} className="grid gap-0.5 text-sm">
          <span className="text-[13px] text-muted-foreground">
            {fmtTime(h.ts)} · {h.actor === "operator" || h.actor === "you" ? "You" : h.actor ? actorName(h.actor) : "Pipeline"}
            {h.created_version ? ` · saved as ${draftName(h.version)} from ${draftName(h.from_version)}` : h.version != null ? ` · ${draftName(h.version)}` : ""}
            {h.diff && typeof h.diff === "object" && (h.diff.added != null || h.diff.removed != null) ? ` · +${h.diff.added ?? 0} −${h.diff.removed ?? 0} lines${h.diff.created ? " (new file)" : ""}` : ""}
            {h.sha256 && (
              <span className="font-mono text-xs" title={`SHA-256 ${h.sha256}`}>
                {" "}
                · {String(h.sha256).slice(0, 10)}
              </span>
            )}
          </span>
          {h.note && <span>{h.note}</span>}
        </li>
      ))}
    </ol>
  );
}

// ---------------------------------------------------------------- viewer and editor
const LINE = "leading-5";
function CodeView({ text }: { text: string }) {
  const ls = text.split("\n");
  if (!text) return <p className="rounded-xl border bg-card p-4 text-sm text-muted-foreground">(empty file)</p>;
  return (
    <div className="max-h-[70vh] overflow-auto rounded-xl border bg-card">
      <table className="w-full font-mono text-xs">
        <tbody>
          {ls.map((l, i) => (
            <tr key={i}>
              <td className={cn("w-1 border-r bg-muted/40 px-2 text-right align-top text-subtle tabular-nums select-none", LINE)}>{i + 1}</td>
              <td className={cn("px-3 align-top whitespace-pre-wrap break-all", LINE)}>{l || " "}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CodeEditor({ value, onChange, label }: { value: string; onChange: (v: string) => void; label: string }) {
  const gutter = useRef<HTMLDivElement>(null);
  const n = value.split("\n").length;
  const nums = useMemo(() => Array.from({ length: n }, (_, i) => i + 1).join("\n"), [n]);
  return (
    <div className="flex h-[60vh] min-h-72 overflow-hidden rounded-xl border bg-card focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/25">
      <div ref={gutter} aria-hidden="true" className={cn("shrink-0 overflow-hidden border-r bg-muted/40 px-2 py-3 text-right font-mono text-xs whitespace-pre text-subtle tabular-nums select-none", LINE)}>
        {nums}
      </div>
      <textarea
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onScroll={(e) => {
          if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop;
        }}
        spellCheck={false}
        autoComplete="off"
        autoCapitalize="off"
        wrap="off"
        className={cn("min-w-0 flex-1 resize-none bg-transparent px-3 py-3 font-mono text-xs whitespace-pre outline-none", LINE)}
      />
    </div>
  );
}

// ---------------------------------------------------------------- line diff (LCS, trimmed to the changed middle)
type DLine = { t: " " | "+" | "-"; s: string; a?: number; b?: number };
function diffLines(a: string, b: string): DLine[] | null {
  const A = a.split("\n");
  const B = b.split("\n");
  let p = 0;
  while (p < A.length && p < B.length && A[p] === B[p]) p++;
  let ea = A.length;
  let eb = B.length;
  while (ea > p && eb > p && A[ea - 1] === B[eb - 1]) {
    ea--;
    eb--;
  }
  const X = A.slice(p, ea);
  const Y = B.slice(p, eb);
  const n = X.length;
  const m = Y.length;
  if ((n + 1) * (m + 1) > 6_000_000) return null;
  const w = m + 1;
  const dp = new Uint32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i * w + j] = X[i] === Y[j] ? dp[(i + 1) * w + j + 1] + 1 : Math.max(dp[(i + 1) * w + j], dp[i * w + j + 1]);
  const out: DLine[] = [];
  for (let k = 0; k < p; k++) out.push({ t: " ", s: A[k], a: k + 1, b: k + 1 });
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && X[i] === Y[j]) {
      out.push({ t: " ", s: X[i], a: p + i + 1, b: p + j + 1 });
      i++;
      j++;
    } else if (j < m && (i >= n || dp[i * w + j + 1] >= dp[(i + 1) * w + j])) {
      out.push({ t: "+", s: Y[j], b: p + j + 1 });
      j++;
    } else {
      out.push({ t: "-", s: X[i], a: p + i + 1 });
      i++;
    }
  }
  for (let k = ea; k < A.length; k++) out.push({ t: " ", s: A[k], a: k + 1, b: k - ea + eb + 1 });
  return out;
}

function DiffView({ a, b }: { a: string; b: string }) {
  const d = useMemo(() => diffLines(a, b), [a, b]);
  if (!d) return <p className="text-sm text-muted-foreground">The file is too large to compare line by line here. Check your change carefully before saving.</p>;
  const add = d.filter((x) => x.t === "+").length;
  const del = d.filter((x) => x.t === "-").length;
  // Keep 3 lines of context around each change; fold the rest.
  const keep = d.map(() => false);
  d.forEach((x, i) => {
    if (x.t !== " ") for (let k = Math.max(0, i - 3); k <= Math.min(d.length - 1, i + 3); k++) keep[k] = true;
  });
  const blocks: ({ fold: number } | DLine)[] = [];
  let folded = 0;
  d.forEach((x, i) => {
    if (keep[i]) {
      if (folded) blocks.push({ fold: folded });
      folded = 0;
      blocks.push(x);
    } else folded++;
  });
  if (folded) blocks.push({ fold: folded });
  return (
    <div className="grid gap-2">
      <p className="text-[13px] text-muted-foreground">
        <span className="text-success">{plural(add, "line")} added</span> · <span className="text-danger">{plural(del, "line")} removed</span>
      </p>
      <div className="max-h-[45vh] overflow-auto rounded-lg border bg-card font-mono text-xs">
        <table className="w-full">
          <tbody>
            {blocks.map((x, i) =>
              "fold" in x ? (
                <tr key={i}>
                  <td colSpan={3} className="bg-muted/50 px-3 py-1 font-sans text-[11px] text-muted-foreground">
                    {plural(x.fold, "unchanged line")}
                  </td>
                </tr>
              ) : (
                <Fragment key={i}>
                  <tr className={cn(x.t === "+" ? "bg-success-soft" : x.t === "-" ? "bg-danger-soft" : undefined)}>
                    <td className="w-1 px-2 text-right text-subtle tabular-nums select-none">{x.a ?? ""}</td>
                    <td className="w-1 px-2 text-right text-subtle tabular-nums select-none">{x.b ?? ""}</td>
                    <td className="px-2 whitespace-pre-wrap break-all">
                      <span aria-hidden="true" className="mr-2 select-none text-muted-foreground">
                        {x.t}
                      </span>
                      <span className="sr-only">{x.t === "+" ? "added: " : x.t === "-" ? "removed: " : ""}</span>
                      {x.s || " "}
                    </td>
                  </tr>
                </Fragment>
              ),
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
