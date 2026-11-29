import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { api, ApiError } from "../api/client.ts";
import type { ArticleView } from "../api/types.ts";

/** Minimal markdown: headings, bullet lists, bold, paragraphs. Help-center text is data, so
 * everything is rendered as React text nodes (never as HTML). */
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : part,
  );
}

function renderMarkdown(body: string, title: string): ReactNode[] {
  const out: ReactNode[] = [];
  let list: string[] = [];
  let paragraph: string[] = [];
  const flushList = () => {
    if (list.length) {
      out.push(
        <ul key={out.length}>
          {list.map((item, i) => (
            <li key={i}>{inline(item)}</li>
          ))}
        </ul>,
      );
      list = [];
    }
  };
  const flushParagraph = () => {
    if (paragraph.length) {
      out.push(<p key={out.length}>{inline(paragraph.join(" "))}</p>);
      paragraph = [];
    }
  };
  // The page already shows the title as its h1, so drop a leading "# Title" from the body.
  const lines = body.split("\n");
  const first = lines.findIndex((l) => l.trim() !== "");
  if (first !== -1) {
    const lead = /^#\s+(.*?)\s*$/.exec(lines[first]);
    if (lead && lead[1].trim().toLowerCase() === title.trim().toLowerCase()) lines.splice(first, 1);
  }
  for (const line of lines) {
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
    if (heading) {
      flushList();
      flushParagraph();
      // "##" is a section (h2), "###" and deeper are subsections (h3); the h1 is the title.
      const Tag = heading[1].length <= 2 ? "h2" : "h3";
      out.push(<Tag key={out.length}>{heading[2]}</Tag>);
    } else if (bullet) {
      flushParagraph();
      list.push(bullet[1]);
    } else if (line.trim() === "") {
      flushList();
      flushParagraph();
    } else {
      flushList();
      paragraph.push(line.trim());
    }
  }
  flushList();
  flushParagraph();
  return out;
}

export default function Article({ id, back = "/" }: { id: string; back?: string }) {
  const [article, setArticle] = useState<ArticleView | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<ArticleView>(`/help-center/articles/${id}`)
      .then(setArticle)
      .catch((e: unknown) =>
        setError(e instanceof ApiError && e.status === 404 ? "This article does not exist." : (e as Error).message),
      );
  }, [id]);

  if (error) {
    return (
      <section className="page narrow">
        <p className="error" role="alert">
          {error}
        </p>
      </section>
    );
  }
  if (!article) {
    return (
      <section className="page narrow">
        <p className="muted">Loading...</p>
      </section>
    );
  }
  return (
    <article className="page narrow article">
      <p className="back">
        <a href={`#${back}`}>Back</a>
      </p>
      <p className="meta">
        <span className="tag">{article.category}</span>
        <span>{article.id}</span>
        <span>Updated {article.updated_at}</span>
      </p>
      <h1>{article.title}</h1>
      {renderMarkdown(article.body, article.title)}
    </article>
  );
}
