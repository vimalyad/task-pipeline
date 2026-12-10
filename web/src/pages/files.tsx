import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { ArrowUp, Copy, File, Folder, FolderOpen, House } from "lucide-react";
import { filesLink, fmtBytes, parentDir, Row } from "@/lib/api";
import { useFiles } from "@/lib/query";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/basic";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/common";

const ROOT = "/home/coder/pipeline/data";

export default function Files() {
  const [params] = useSearchParams();
  const path = params.get("path") || ROOT;
  const q = useFiles(path);
  const data = q.data;
  const parts = path.split("/").filter(Boolean);
  const entries: Row[] = data?.dir && Array.isArray(data.d) ? [...data.d].sort((a, b) => Number(b.dir) - Number(a.dir) || String(a.name).localeCompare(String(b.name))) : [];
  let text = data && !data.dir && typeof data.d === "string" ? data.d : "";
  if (text && /\.json$/i.test(path)) {
    try {
      text = JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      /* not valid JSON; show as is */
    }
  }
  return (
    <div>
      <PageHeader
        title="Files"
        description="A read-only view of the pipeline's data folder and test runs."
        actions={
          <>
            <Button variant="outline" asChild>
              <Link to={filesLink(parentDir(path))}>
                <ArrowUp /> Up
              </Link>
            </Button>
            <Button variant="ghost" asChild>
              <Link to={filesLink(ROOT)}>
                <House /> Data folder
              </Link>
            </Button>
          </>
        }
      />
      <nav aria-label="Folder path" className="mb-4 flex flex-wrap items-center gap-1 font-mono text-xs text-muted-foreground">
        {parts.map((p, i) => {
          const to = "/" + parts.slice(0, i + 1).join("/");
          return (
            <span key={to} className="flex items-center gap-1">
              <span className="text-subtle">/</span>
              {i === parts.length - 1 ? (
                <span aria-current="page" className="text-foreground">
                  {p}
                </span>
              ) : (
                <Link to={filesLink(to)} className="hover:text-foreground hover:underline">
                  {p}
                </Link>
              )}
            </span>
          );
        })}
      </nav>
      {q.isLoading ? (
        <LoadingRows rows={8} />
      ) : q.error && !data ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} what="this file or folder" />
      ) : data?.dir ? (
        entries.length ? (
          <Card className="divide-y overflow-hidden">
            {entries.map((e) => (
              <Link key={e.path} to={filesLink(e.path)} className="flex items-center gap-3 px-4 py-2.5 text-sm transition-colors hover:bg-muted/50">
                {e.dir ? <Folder className="size-4 shrink-0 text-muted-foreground" /> : <File className="size-4 shrink-0 text-subtle" />}
                <span className="min-w-0 flex-1 truncate">{e.name}</span>
                {!e.dir && <span className="text-[13px] text-muted-foreground tabular-nums">{fmtBytes(e.size)}</span>}
              </Link>
            ))}
          </Card>
        ) : (
          <EmptyState title="This folder is empty" icon={<FolderOpen />} />
        )
      ) : data ? (
        <div className="grid gap-2">
          <div className="flex justify-end">
            <Button
              variant="ghost"
              size="sm"
              disabled={!text}
              onClick={() =>
                navigator.clipboard?.writeText(text).then(
                  () => toast.success("Copied the file's contents"),
                  () => toast.error("Couldn't copy. Select the text and copy it by hand."),
                )
              }
            >
              <Copy /> Copy contents
            </Button>
          </div>
          <pre className="max-h-[75vh] overflow-auto rounded-xl border bg-card p-4 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">{text || "(empty file)"}</pre>
        </div>
      ) : null}
    </div>
  );
}
