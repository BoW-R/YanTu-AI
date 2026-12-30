/* 轻量 Markdown 渲染器：支持标题、段落、无序/有序列表、引用、分隔线、GFM 管道表格、
   粗体与 http(s) 链接，不引入第三方依赖，也不渲染任意 HTML，避免 XSS 风险。 */
import type { CSSProperties, ReactNode } from 'react';
import { safeHttpUrl } from '../utils/url';

interface Props {
  content: string;
  className?: string;
}

type TableAlignment = 'left' | 'center' | 'right' | undefined;

/** 解析行内 Markdown：仅识别 http(s) 链接与 **粗体**，其余按纯文本渲染。 */
function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /\[([^\]]+)\]\((https?:\/\/[^)\s"'<>\\]+)\)|\*\*([^*]+)\*\*/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let index = 0;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    if (match[1] && match[2]) {
      const href = safeHttpUrl(match[2]);
      if (href) {
        nodes.push(
          <a key={`${keyPrefix}-a-${index}`} href={href} target="_blank" rel="noopener noreferrer">
            {match[1]}
          </a>,
        );
      } else {
        nodes.push(match[1]);
      }
    } else if (match[3]) {
      nodes.push(<strong key={`${keyPrefix}-b-${index}`}>{match[3]}</strong>);
    }
    lastIndex = match.index + match[0].length;
    index += 1;
  }
  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

/** 将一行管道表格拆分为单元格，支持转义竖线 `\|`，并忽略首尾包围竖线。 */
function splitTableRow(line: string): string[] {
  let value = line.trim();
  if (value.startsWith('|')) value = value.slice(1);
  if (value.endsWith('|')) value = value.slice(0, -1);
  const cells: string[] = [];
  let current = '';
  for (let index = 0; index < value.length; index += 1) {
    const char = value[index];
    if (char === '\\' && value[index + 1] === '|') {
      current += '|';
      index += 1;
      continue;
    }
    if (char === '|') {
      cells.push(current.trim());
      current = '';
    } else {
      current += char;
    }
  }
  cells.push(current.trim());
  return cells;
}

/** 解析 GFM 表格分隔行（如 `|---|:---:|---:|`），返回各列对齐方式；不是分隔行时返回 null。 */
function parseTableAlignments(line: string): TableAlignment[] | null {
  const trimmed = line.trim();
  if (!trimmed.includes('|')) return null;
  const cells = splitTableRow(trimmed);
  if (!cells.length) return null;
  const alignments: TableAlignment[] = [];
  for (const cell of cells) {
    const value = cell.trim();
    if (!/^:?-{3,}:?$/.test(value)) return null;
    if (value.startsWith(':') && value.endsWith(':')) alignments.push('center');
    else if (value.endsWith(':')) alignments.push('right');
    else if (value.startsWith(':')) alignments.push('left');
    else alignments.push(undefined);
  }
  return alignments;
}

/** 判断一行是否开启新的 Markdown 块，避免表格吞并后续标题/列表/引用。 */
function startsMarkdownBlock(line: string): boolean {
  return (
    /^#{1,6}\s+/.test(line) ||
    line.startsWith('>') ||
    /^[-*]\s+/.test(line) ||
    /^\d+[.、)]\s+/.test(line) ||
    /^---+$/.test(line) ||
    line.startsWith('```')
  );
}

/** 轻量 Markdown 渲染：标题、列表、引用、分隔线、表格、粗体与链接。 */
export default function MarkdownView({ content, className = '' }: Props) {
  const lines = (content || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let listItems: string[] = [];
  let listType: 'ul' | 'ol' | null = null;
  let paragraph: string[] = [];

  const flushParagraph = () => {
    if (paragraph.length) {
      const text = paragraph.join(' ');
      blocks.push(<p key={`p-${blocks.length}`}>{renderInline(text, `p-${blocks.length}`)}</p>);
      paragraph = [];
    }
  };
  const flushList = () => {
    if (listItems.length && listType) {
      const items = listItems.map((item, idx) => <li key={idx}>{renderInline(item, `li-${blocks.length}-${idx}`)}</li>);
      blocks.push(listType === 'ul' ? <ul key={`ul-${blocks.length}`}>{items}</ul> : <ol key={`ol-${blocks.length}`}>{items}</ol>);
    }
    listItems = [];
    listType = null;
  };

  for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
    const line = lines[lineIndex].trimEnd();
    const trimmed = line.trim();
    if (!trimmed) {
      flushParagraph();
      flushList();
      continue;
    }

    // GFM 管道表格：表头行 + 分隔行，随后连续读取含竖线的表体行。
    if (trimmed.includes('|') && lineIndex + 1 < lines.length) {
      const alignments = parseTableAlignments(lines[lineIndex + 1]);
      if (alignments) {
        const headerCells = splitTableRow(trimmed);
        if (headerCells.length === alignments.length) {
          flushParagraph();
          flushList();
          const tableRows: string[][] = [];
          let cursor = lineIndex + 2;
          while (cursor < lines.length) {
            const rowLine = lines[cursor].trim();
            if (!rowLine || !rowLine.includes('|') || startsMarkdownBlock(rowLine)) break;
            tableRows.push(splitTableRow(rowLine));
            cursor += 1;
          }
          const key = `table-${blocks.length}`;
          // 表体列数按表头对齐；多出的列保留为额外单元格，缺失列留空，避免静默丢失单元格内容。
          const bodyColumnCount = Math.max(headerCells.length, ...tableRows.map((row) => row.length));
          blocks.push(
            <div className="markdown-table-wrap" key={key}>
              <table>
                <thead>
                  <tr>
                    {headerCells.map((cell, cellIndex) => (
                      <th
                        key={`${key}-h-${cellIndex}`}
                        style={alignments[cellIndex] ? ({ textAlign: alignments[cellIndex] } as CSSProperties) : undefined}
                      >
                        {renderInline(cell, `${key}-h-${cellIndex}`)}
                      </th>
                    ))}
                  </tr>
                </thead>
                {tableRows.length > 0 && (
                  <tbody>
                    {tableRows.map((row, rowIndex) => (
                      <tr key={`${key}-r-${rowIndex}`}>
                        {Array.from({ length: bodyColumnCount }, (_unused, cellIndex) => (
                          <td
                            key={`${key}-r-${rowIndex}-c-${cellIndex}`}
                            style={alignments[cellIndex] ? ({ textAlign: alignments[cellIndex] } as CSSProperties) : undefined}
                          >
                            {renderInline(row[cellIndex] ?? '', `${key}-r-${rowIndex}-c-${cellIndex}`)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                )}
              </table>
            </div>,
          );
          lineIndex = cursor - 1;
          continue;
        }
      }
    }

    if (/^---+$/.test(trimmed)) {
      flushParagraph();
      flushList();
      blocks.push(<hr key={`hr-${blocks.length}`} />);
      continue;
    }
    const heading = /^(#{1,4})\s+(.*)$/.exec(trimmed);
    if (heading) {
      flushParagraph();
      flushList();
      const level = heading[1].length;
      const contentNode = renderInline(heading[2], `h-${blocks.length}`);
      if (level <= 2) blocks.push(<h3 key={`h-${blocks.length}`}>{contentNode}</h3>);
      else if (level === 3) blocks.push(<h4 key={`h-${blocks.length}`}>{contentNode}</h4>);
      else blocks.push(<h5 key={`h-${blocks.length}`}>{contentNode}</h5>);
      continue;
    }
    const ul = /^[-*]\s+(.*)$/.exec(trimmed);
    if (ul) {
      flushParagraph();
      if (listType && listType !== 'ul') flushList();
      listType = 'ul';
      listItems.push(ul[1]);
      continue;
    }
    const ol = /^\d+[.、)]\s+(.*)$/.exec(trimmed);
    if (ol) {
      flushParagraph();
      if (listType && listType !== 'ol') flushList();
      listType = 'ol';
      listItems.push(ol[1]);
      continue;
    }
    if (trimmed.startsWith('>')) {
      flushParagraph();
      flushList();
      blocks.push(<blockquote key={`q-${blocks.length}`}>{renderInline(trimmed.replace(/^>\s?/, ''), `q-${blocks.length}`)}</blockquote>);
      continue;
    }
    flushList();
    paragraph.push(trimmed);
  }
  flushParagraph();
  flushList();

  return <div className={`markdown ${className}`.trim()}>{blocks}</div>;
}
