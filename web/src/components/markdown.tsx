// Safe markdown for untrusted text (briefs, notes, specs). react-markdown builds React elements, so
// nothing is injected as HTML: raw HTML in the source is dropped (skipHtml), link URLs go through
// react-markdown's default transform (javascript:, data: and similar are removed), and images are shown
// as links so untrusted text can't make the browser fetch anything.
import type { ComponentPropsWithoutRef } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { cn } from "@/lib/utils";

const components: Components = {
  h1: ({ node: _n, ...p }) => <h3 className="mt-3 text-[15px] font-semibold text-foreground first:mt-0" {...p} />,
  h2: ({ node: _n, ...p }) => <h3 className="mt-3 text-[15px] font-semibold text-foreground first:mt-0" {...p} />,
  h3: ({ node: _n, ...p }) => <h4 className="mt-2 text-sm font-semibold text-foreground first:mt-0" {...p} />,
  h4: ({ node: _n, ...p }) => <h4 className="mt-2 text-sm font-semibold text-foreground first:mt-0" {...p} />,
  h5: ({ node: _n, ...p }) => <h4 className="mt-2 text-sm font-semibold text-foreground first:mt-0" {...p} />,
  h6: ({ node: _n, ...p }) => <h4 className="mt-2 text-sm font-semibold text-foreground first:mt-0" {...p} />,
  p: ({ node: _n, ...p }) => <p {...p} />,
  ul: ({ node: _n, className, ...p }) => <ul className={cn("ml-5 list-disc space-y-1", className?.includes("contains-task-list") && "ml-0 list-none")} {...p} />,
  ol: ({ node: _n, ...p }) => <ol className="ml-5 list-decimal space-y-1" {...p} />,
  li: ({ node: _n, ...p }) => <li className="pl-0.5" {...p} />,
  strong: ({ node: _n, ...p }) => <strong className="font-semibold text-foreground" {...p} />,
  a: ({ node: _n, href, ...p }) => <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="text-primary underline-offset-2 hover:underline" {...p} />,
  blockquote: ({ node: _n, ...p }) => <blockquote className="border-l-2 pl-3" {...p} />,
  hr: () => <hr className="my-1" />,
  pre: ({ node: _n, ...p }) => <pre className="max-h-96 overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-relaxed text-foreground [&_code]:bg-transparent [&_code]:p-0" {...p} />,
  code: ({ node: _n, ...p }) => <code className="rounded bg-muted px-1 py-px font-mono text-[0.85em] text-foreground" {...p} />,
  table: ({ node: _n, ...p }) => (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left text-[13px] [&_td]:border-t [&_td]:px-2 [&_td]:py-1 [&_td]:align-top [&_th]:px-2 [&_th]:py-1 [&_th]:font-semibold" {...p} />
    </div>
  ),
  img: ({ src, alt }) =>
    src ? (
      <a href={String(src)} target="_blank" rel="noopener noreferrer nofollow" className="text-primary hover:underline">
        {alt || "image"}
      </a>
    ) : null,
  input: ({ node: _n, ...p }) => <input {...p} disabled className="mr-1.5 align-middle" />,
};

/** Renders untrusted markdown as plain React elements. Long words and URLs wrap; code blocks scroll. */
export function Markdown({ text, className, ...rest }: { text: string } & Omit<ComponentPropsWithoutRef<"div">, "children">) {
  return (
    <div className={cn("grid min-w-0 gap-2 text-sm leading-relaxed [overflow-wrap:anywhere]", className)} {...rest}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={components}>
        {String(text || "")}
      </ReactMarkdown>
    </div>
  );
}
