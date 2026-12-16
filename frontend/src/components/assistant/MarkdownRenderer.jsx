import { useState } from 'react';

const INLINE_TOKEN_PATTERN =
  '(<[bB][rR]\\s*\\/?>|\\*\\*[^*\\n]+?\\*\\*|`[^`\\n]+?`|\\[[^\\]\\n]+?\\]\\(https?:\\/\\/[^)\\s]+?\\)|[\\[【]C\\d+[\\]】]|https?:\\/\\/[^\\s<>\\])]+|\\*[^*\\n]+?\\*)';

function normalizeCitationTag(raw) {
  const match = raw.match(/^[\[【](C\d+)[\]】]$/);
  return match ? match[1] : null;
}

function unescapeMarkdown(str) {
  return String(str || '').replace(/\\([<>_*[\]])/g, '$1');
}

function renderInlineTokens(text, citationByLabel = {}, keyPrefix = 'in', depth = 0) {
  if (!text) return null;
  if (depth > 4) return unescapeMarkdown(text);
  const parts = [];
  const regex = new RegExp(INLINE_TOKEN_PATTERN, 'g');
  let lastIndex = 0;
  let match;

  while ((match = regex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(unescapeMarkdown(text.slice(lastIndex, match.index)));
    }
    const token = match[0];
    const key = `${keyPrefix}-${match.index}`;

    if (/^<[bB][rR]\s*\/?>$/.test(token)) {
      parts.push(<br key={key} />);
    } else if (token.startsWith('**') && token.endsWith('**') && token.length > 4) {
      parts.push(
        <strong key={key} className="font-semibold text-white">
          {renderInlineTokens(token.slice(2, -2), citationByLabel, `${key}-b`, depth + 1)}
        </strong>
      );
    } else if (token.startsWith('`') && token.endsWith('`') && token.length > 2) {
      parts.push(
        <code
          key={key}
          className="break-words rounded-md border border-slate-700/80 bg-slate-950/90 px-1.5 py-0.5 font-mono text-[12px] text-indigo-200"
        >
          {unescapeMarkdown(token.slice(1, -1))}
        </code>
      );
    } else if (token.startsWith('[') && token.includes('](') && token.endsWith(')')) {
      const linkMatch = token.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
      if (linkMatch) {
        parts.push(
          <a
            key={key}
            href={linkMatch[2]}
            target="_blank"
            rel="noopener noreferrer"
            className="text-indigo-300 underline decoration-indigo-500/40 underline-offset-2 hover:text-indigo-200"
          >
            {linkMatch[1]}
          </a>
        );
      } else {
        parts.push(token);
      }
    } else if (normalizeCitationTag(token)) {
      const label = normalizeCitationTag(token);
      const cite = citationByLabel[label];
      const href = cite?.github_url || cite?.source_url || '';
      const tip = cite
        ? `${cite.file_path}:${cite.start_line}-${cite.end_line}`
        : label;
      if (href) {
        parts.push(
          <a
            key={key}
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            title={`Open ${tip} on GitHub`}
            className="mx-0.5 inline-flex items-center rounded border border-indigo-500/40 bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-indigo-300 hover:border-indigo-400 hover:bg-indigo-500/25 transition"
          >
            [{label}]
          </a>
        );
      } else {
        parts.push(
          <span
            key={key}
            title={tip}
            className="mx-0.5 inline-flex items-center rounded border border-indigo-500/35 bg-indigo-500/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-indigo-300"
          >
            [{label}]
          </span>
        );
      }
    } else if (token.startsWith('http://') || token.startsWith('https://')) {
      parts.push(
        <a
          key={key}
          href={token}
          target="_blank"
          rel="noopener noreferrer"
          className="break-all text-indigo-300 underline decoration-indigo-500/40 underline-offset-2 hover:text-indigo-200"
        >
          {token}
        </a>
      );
    } else if (token.startsWith('*') && token.endsWith('*') && token.length > 2) {
      parts.push(
        <em key={key} className="italic text-slate-200">
          {token.slice(1, -1)}
        </em>
      );
    } else {
      parts.push(unescapeMarkdown(token));
    }

    lastIndex = regex.lastIndex;
  }

  if (lastIndex < text.length) {
    parts.push(unescapeMarkdown(text.slice(lastIndex)));
  }
  return parts;
}

function CodeBlock({ language, code }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);

  async function handleCopy() {
    try {
      await navigator.clipboard?.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts
    }
  }

  return (
    <div className="my-3 min-w-0 overflow-hidden rounded-2xl border border-slate-700/80 bg-slate-950/95 shadow-md">
      <div className="flex items-center justify-between border-b border-slate-800/90 bg-slate-900/95 px-4 py-2 text-[11px] text-slate-400">
        <span className="flex items-center gap-2 font-mono uppercase tracking-wider text-slate-300">
          <span className="text-slate-500">&lt;/&gt;</span>
          <span>{language || 'code'}</span>
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="rounded px-2 py-0.5 text-[11px] font-medium text-slate-300 hover:bg-slate-800 hover:text-white transition"
          >
            {expanded ? 'Collapse' : 'Expand'}
          </button>
          <button
            type="button"
            onClick={handleCopy}
            className="rounded px-2 py-0.5 text-[11px] font-medium text-slate-300 hover:bg-slate-800 hover:text-white transition"
          >
            {copied ? 'Copied' : 'Copy'}
          </button>
        </div>
      </div>
      <pre
        className={`code-scroll overflow-y-auto overflow-x-auto p-4 font-mono text-xs leading-relaxed text-slate-200 ${
          expanded ? 'max-h-[75vh]' : 'max-h-[360px]'
        }`}
      >
        <code>{code}</code>
      </pre>
    </div>
  );
}

function splitTableRow(line) {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => cell.trim());
}

function isTableSeparator(line) {
  return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line);
}

function parseMarkdownBlocks(content) {
  const lines = String(content || '').replace(/\r\n/g, '\n').split('\n');
  const blocks = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block
    const fenceMatch = trimmed.match(/^```([\w.+-]*)\s*$/);
    if (fenceMatch) {
      const language = fenceMatch[1] || '';
      const codeLines = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push({ type: 'code', language, code: codeLines.join('\n') });
      continue;
    }

    // Horizontal rule
    if (/^([-*_]){3,}\s*$/.test(trimmed)) {
      blocks.push({ type: 'hr' });
      i += 1;
      continue;
    }

    // ATX Headings (# ... ####)
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length,
        text: headingMatch[2].trim(),
      });
      i += 1;
      continue;
    }

    // Standalone bold line used as a section title (e.g. "**Top contributors**" or "**Observed in [C1]:**")
    const boldTitleMatch = trimmed.match(/^\*\*([^*\n]{2,140})\*\*:?\s*$/);
    if (boldTitleMatch) {
      blocks.push({
        type: 'heading',
        level: 3,
        text: boldTitleMatch[1].trim(),
      });
      i += 1;
      continue;
    }

    // Markdown table
    if (trimmed.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim() !== '') {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      blocks.push({ type: 'table', headers, rows });
      continue;
    }

    // Blockquote
    if (trimmed.startsWith('>')) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i += 1;
      }
      blocks.push({ type: 'blockquote', text: quoteLines.join('\n') });
      continue;
    }

    // Unordered list
    if (/^\s*[-*•]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*•]\s+/, '').trim());
        i += 1;
      }
      blocks.push({ type: 'ul', items });
      continue;
    }

    // Ordered list
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+[.)]\s+/, '').trim());
        i += 1;
      }
      blocks.push({ type: 'ol', items });
      continue;
    }

    // Paragraph (collect contiguous plain lines)
    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].trim().startsWith('```') &&
      !/^#{1,4}\s+/.test(lines[i].trim()) &&
      !/^\*\*[^*\n]{2,140}\*\*:?\s*$/.test(lines[i].trim()) &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !lines[i].trim().startsWith('>') &&
      !/^([-*_]){3,}\s*$/.test(lines[i].trim()) &&
      !(lines[i].trim().includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      paraLines.push(lines[i].trim());
      i += 1;
    }
    if (paraLines.length > 0) {
      blocks.push({ type: 'paragraph', text: paraLines.join(' ') });
    }
  }

  return blocks;
}

export function MarkdownRenderer({ content, citations = [] }) {
  const citationByLabel = {};
  for (const cite of citations || []) {
    if (cite?.label) {
      citationByLabel[cite.label] = cite;
    }
  }

  const blocks = parseMarkdownBlocks(content);

  return (
    <div className="min-w-0 space-y-3 break-words text-sm leading-relaxed text-slate-200">
      {blocks.map((block, idx) => {
        if (block.type === 'code') {
          return <CodeBlock key={idx} language={block.language} code={block.code} />;
        }

        if (block.type === 'hr') {
          return <hr key={idx} className="my-3 border-slate-800" />;
        }

        if (block.type === 'heading') {
          const headingClasses =
            block.level <= 2
              ? 'text-base font-semibold text-white tracking-tight pt-1'
              : 'text-sm font-semibold text-indigo-200 tracking-tight pt-0.5';
          return (
            <h4 key={idx} className={headingClasses}>
              {renderInlineTokens(block.text, citationByLabel, `h-${idx}`)}
            </h4>
          );
        }

        if (block.type === 'blockquote') {
          return (
            <blockquote
              key={idx}
              className="rounded-r-lg border-l-2 border-indigo-500/70 bg-slate-950/60 px-3.5 py-2 text-xs text-slate-300"
            >
              {renderInlineTokens(block.text, citationByLabel, `q-${idx}`)}
            </blockquote>
          );
        }

        if (block.type === 'table') {
          return (
            <div
              key={idx}
              className="code-scroll my-2 min-w-0 max-w-full overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/60"
            >
              <table className="w-full table-auto divide-y divide-slate-800 text-left text-xs">
                <thead className="bg-slate-900/90 text-slate-200">
                  <tr>
                    {block.headers.map((header, hIdx) => (
                      <th key={hIdx} className="px-3.5 py-2.5 font-semibold">
                        {renderInlineTokens(header, citationByLabel, `th-${idx}-${hIdx}`)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70 text-slate-300">
                  {block.rows.map((row, rIdx) => (
                    <tr key={rIdx} className="hover:bg-slate-900/40">
                      {block.headers.map((_, cIdx) => (
                        <td key={cIdx} className="min-w-0 break-words px-3.5 py-2 align-top">
                          {renderInlineTokens(row[cIdx] || '', citationByLabel, `td-${idx}-${rIdx}-${cIdx}`)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }

        if (block.type === 'ul') {
          return (
            <ul key={idx} className="space-y-1.5 pl-4 text-sm text-slate-200">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx} className="flex items-start gap-2.5">
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-indigo-400/80" />
                  <span className="min-w-0 flex-1">
                    {renderInlineTokens(item, citationByLabel, `ul-${idx}-${itemIdx}`)}
                  </span>
                </li>
              ))}
            </ul>
          );
        }

        if (block.type === 'ol') {
          return (
            <ol key={idx} className="space-y-1.5 pl-1 text-sm text-slate-200">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx} className="flex items-start gap-2.5">
                  <span className="mt-0.5 inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-md bg-slate-800/90 px-1 font-mono text-[11px] font-semibold text-indigo-300">
                    {itemIdx + 1}
                  </span>
                  <span className="min-w-0 flex-1">
                    {renderInlineTokens(item, citationByLabel, `ol-${idx}-${itemIdx}`)}
                  </span>
                </li>
              ))}
            </ol>
          );
        }

        return (
          <p key={idx} className="text-sm leading-relaxed text-slate-200">
            {renderInlineTokens(block.text, citationByLabel, `p-${idx}`)}
          </p>
        );
      })}
    </div>
  );
}
