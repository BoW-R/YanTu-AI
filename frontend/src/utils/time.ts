/* 统一时间展示工具：后端时间均为 UTC ISO 字符串，前端按浏览器本地时区展示。
   兼容后端 SQLite 读出的无时区时间（按 UTC 处理）与来源中的纯日期字段。 */

const DATE_ONLY_RE = /^\d{4}-\d{2}-\d{2}$/;
const NAIVE_DATETIME_RE = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;

export interface LocalTimeOptions {
  /** 是否显示秒，默认 true。 */
  seconds?: boolean;
  /** 测试或特殊场景可指定 IANA 时区；默认使用浏览器本地时区。 */
  timeZone?: string;
}

function parseApiDate(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === '') return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === 'number') {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const text = String(value).trim();
  if (!text || DATE_ONLY_RE.test(text)) return null;
  // 后端历史 datetime 可能是无时区的 UTC 字符串；JS 会把无时区时间当本地时间，需显式补 Z。
  const normalized = NAIVE_DATETIME_RE.test(text) ? `${text.replace(' ', 'T')}Z` : text;
  const date = new Date(normalized);
  return Number.isNaN(date.getTime()) ? null : date;
}

function formatParts(
  date: Date,
  options: LocalTimeOptions,
  includeDate: boolean,
): { date: string; time: string; clock: string } {
  const formatter = new Intl.DateTimeFormat('en-GB', {
    timeZone: options.timeZone,
    ...(includeDate ? { year: 'numeric', month: '2-digit', day: '2-digit' } : {}),
    hour: '2-digit',
    minute: '2-digit',
    ...(options.seconds ? { second: '2-digit' } : {}),
    hourCycle: 'h23',
  });
  const parts = formatter.formatToParts(date);
  const get = (type: Intl.DateTimeFormatPartTypes): string => parts.find((part) => part.type === type)?.value || '';
  const dateText = includeDate ? `${get('year')}-${get('month')}-${get('day')}` : '';
  const clockText = `${get('hour')}:${get('minute')}${options.seconds ? `:${get('second')}` : ''}`;
  return { date: dateText, time: clockText, clock: `${get('hour')}:${get('minute')}` };
}

/** 将 ISO/UTC 时间转换为本地时间，默认格式 YYYY-MM-DD HH:mm:ss。 */
export function formatLocalDateTime(
  value: string | number | Date | null | undefined,
  options: LocalTimeOptions = {},
): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'string' && DATE_ONLY_RE.test(value.trim())) return value.trim();
  const date = parseApiDate(value);
  if (!date) return typeof value === 'string' ? value : '—';
  const parts = formatParts(date, { seconds: true, ...options }, true);
  return `${parts.date} ${parts.time}`;
}

/** 将 ISO/UTC 时间转换为本地日期 YYYY-MM-DD；纯日期原样保留。 */
export function formatLocalDate(
  value: string | number | Date | null | undefined,
  options: LocalTimeOptions = {},
): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'string' && DATE_ONLY_RE.test(value.trim())) return value.trim();
  const date = parseApiDate(value);
  if (!date) return typeof value === 'string' ? value : '—';
  return formatParts(date, options, true).date;
}

/** 将 ISO/UTC 时间转换为本地时钟 HH:mm。 */
export function formatLocalClock(
  value: string | number | Date | null | undefined,
  options: LocalTimeOptions = {},
): string {
  if (value === null || value === undefined || value === '') return '—';
  const date = parseApiDate(value);
  if (!date) return typeof value === 'string' ? value : '—';
  return formatParts(date, options, false).clock;
}
