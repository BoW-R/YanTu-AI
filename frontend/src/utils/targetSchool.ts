/* 保研定位目标院校信息解析：兼容后端归一化结果与旧版/上游对象、JSON 文本、普通文本形态，
   输出中文标签所需字段与标签化学校名称；全部为纯函数，不做 HTML 渲染、不翻译缩写、不编造字段。 */

export type VoteTargetSchoolStatus = 'structured' | 'text' | 'invalid' | 'empty';

export interface TargetSchoolInfoModel {
  status: VoteTargetSchoolStatus;
  names: string[];
  tier: string;
  direction: string;
  advisor: string;
  degree: string;
  extraNameCount: number;
  notice?: string;
}

export interface TargetSchoolRawInput {
  targetSchool?: unknown;
  targetSchools?: unknown;
  status?: unknown;
}

interface TargetSchoolFields {
  tier: string;
  advisor: string;
  direction: string;
  degree: string;
  name: string;
}

interface ParsedSource {
  fields: TargetSchoolFields;
  hasStructured: boolean;
  plainText: string;
  names: string[];
  invalid: boolean;
}

const FIELD_LIMITS: Record<keyof TargetSchoolFields, number> = {
  tier: 100,
  advisor: 200,
  direction: 300,
  degree: 100,
  name: 300,
};
const PARSE_LIMIT = 5000;
const LIST_MAX = 100;
const NAME_FRAGMENT_LIMIT = 120;
const MAX_NAME_LABELS = 20;
const INVALID_NOTICE = '目标院校信息格式异常，暂无法展示';
const NAME_SPLIT_RE = /[,，、;；\/|\r\n]+/;
const KNOWN_STATUSES: VoteTargetSchoolStatus[] = ['structured', 'text', 'invalid', 'empty'];

function emptyFields(): TargetSchoolFields {
  return { tier: '', advisor: '', direction: '', degree: '', name: '' };
}

/** 仅接受标量字符串/数字/布尔并 trim，对象/数组/null 一律返回空串，避免出现 [object Object]。 */
function safeText(value: unknown, maxLength: number): string {
  if (typeof value === 'string') return value.trim().slice(0, maxLength);
  if (typeof value === 'number' && Number.isFinite(value)) return String(value).slice(0, maxLength);
  if (typeof value === 'boolean') return String(value);
  return '';
}

function extractFields(value: Record<string, unknown>): TargetSchoolFields {
  return {
    tier: safeText(value.tier, FIELD_LIMITS.tier),
    advisor: safeText(value.advisor, FIELD_LIMITS.advisor),
    direction: safeText(value.direction, FIELD_LIMITS.direction),
    degree: safeText(value.degree, FIELD_LIMITS.degree),
    name: safeText(value.name, FIELD_LIMITS.name),
  };
}

function hasStructuredFields(fields: TargetSchoolFields): boolean {
  return Boolean(fields.tier || fields.advisor || fields.direction || fields.degree || fields.name);
}

/** 数组形态仅收集学校名称：字符串元素或对象元素的 name 白名单字段。 */
function collectNames(value: unknown[]): string[] {
  const names: string[] = [];
  for (const entry of value.slice(0, LIST_MAX)) {
    let name = '';
    if (typeof entry === 'string') {
      name = safeText(entry, FIELD_LIMITS.name);
    } else if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
      name = safeText((entry as Record<string, unknown>).name, FIELD_LIMITS.name);
    }
    if (name) names.push(name);
  }
  return names;
}

function parseListSource(value: unknown[]): ParsedSource {
  const names = collectNames(value);
  const fields = emptyFields();
  if (names.length > 0) fields.name = names.join('、').slice(0, FIELD_LIMITS.name);
  return { fields, hasStructured: names.length > 0, plainText: '', names, invalid: false };
}

function parseSource(value: unknown): ParsedSource {
  if (Array.isArray(value)) return parseListSource(value);
  if (value && typeof value === 'object') {
    const fields = extractFields(value as Record<string, unknown>);
    return { fields, hasStructured: hasStructuredFields(fields), plainText: '', names: [], invalid: false };
  }
  const empty = emptyFields();
  if (typeof value !== 'string') {
    return { fields: empty, hasStructured: false, plainText: '', names: [], invalid: false };
  }
  const text = value.slice(0, PARSE_LIMIT).trim();
  if (!text) {
    return { fields: empty, hasStructured: false, plainText: '', names: [], invalid: false };
  }
  if (text[0] === '{' || text[0] === '[') {
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      return { fields: empty, hasStructured: false, plainText: '', names: [], invalid: true };
    }
    if (Array.isArray(parsed)) return parseListSource(parsed);
    if (parsed && typeof parsed === 'object') {
      const fields = extractFields(parsed as Record<string, unknown>);
      return { fields, hasStructured: hasStructuredFields(fields), plainText: '', names: [], invalid: false };
    }
    return { fields: empty, hasStructured: false, plainText: '', names: [], invalid: true };
  }
  return { fields: empty, hasStructured: false, plainText: text, names: [], invalid: false };
}

/** 按中英文逗号、顿号、中英文分号、斜杠、竖线与换行拆分学校名称；不按空格拆分，不翻译缩写。 */
export function splitSchoolNames(text: string): string[] {
  if (typeof text !== 'string') return [];
  const result: string[] = [];
  const seen = new Set<string>();
  for (const raw of text.split(NAME_SPLIT_RE)) {
    let part = raw.trim();
    if (!part) continue;
    if (part.length > NAME_FRAGMENT_LIMIT) part = `${part.slice(0, NAME_FRAGMENT_LIMIT)}…`;
    if (seen.has(part)) continue;
    seen.add(part);
    result.push(part);
  }
  return result;
}

/** 解析目标院校信息：合并两个来源、拆分去重学校名称、判定状态并给出中文降级提示。 */
export function resolveTargetSchoolInfo(input: TargetSchoolRawInput = {}): TargetSchoolInfoModel {
  const schoolSource = parseSource(input.targetSchool);
  const schoolsSource = parseSource(input.targetSchools);

  const tier = schoolSource.fields.tier || schoolsSource.fields.tier;
  const direction = schoolSource.fields.direction || schoolsSource.fields.direction;
  const advisor = schoolSource.fields.advisor || schoolsSource.fields.advisor;
  const degree = schoolSource.fields.degree || schoolsSource.fields.degree;

  const nameInputs: string[] = [];
  if (schoolSource.fields.name) nameInputs.push(schoolSource.fields.name);
  if (schoolsSource.hasStructured) {
    if (schoolsSource.names.length > 0) nameInputs.push(...schoolsSource.names);
    else if (schoolsSource.fields.name) nameInputs.push(schoolsSource.fields.name);
  } else if (schoolsSource.plainText) {
    nameInputs.push(schoolsSource.plainText);
  }
  const schoolsHasName = nameInputs.length > (schoolSource.fields.name ? 1 : 0);
  if (!schoolsHasName && schoolSource.plainText) nameInputs.push(schoolSource.plainText);

  const seen = new Set<string>();
  const allNames: string[] = [];
  for (const candidate of nameInputs) {
    for (const part of splitSchoolNames(candidate)) {
      if (seen.has(part)) continue;
      seen.add(part);
      allNames.push(part);
    }
  }
  const names = allNames.slice(0, MAX_NAME_LABELS);
  const extraNameCount = Math.max(0, allNames.length - MAX_NAME_LABELS);

  let status: VoteTargetSchoolStatus;
  if (schoolSource.hasStructured || schoolsSource.hasStructured) {
    status = 'structured';
  } else if (schoolSource.plainText || schoolsSource.plainText) {
    status = 'text';
  } else if (schoolSource.invalid || schoolsSource.invalid) {
    status = 'invalid';
  } else {
    status = 'empty';
  }
  const providedStatus =
    typeof input.status === 'string' && (KNOWN_STATUSES as string[]).includes(input.status)
      ? (input.status as VoteTargetSchoolStatus)
      : null;
  if (status === 'empty' && providedStatus === 'invalid') status = 'invalid';

  const hasUsable = names.length > 0 || Boolean(tier || direction || advisor || degree);
  if (!hasUsable) {
    const finalStatus: VoteTargetSchoolStatus = status === 'invalid' ? 'invalid' : 'empty';
    return {
      status: finalStatus,
      names: [],
      tier: '',
      direction: '',
      advisor: '',
      degree: '',
      extraNameCount: 0,
      ...(finalStatus === 'invalid' ? { notice: INVALID_NOTICE } : {}),
    };
  }

  return {
    status,
    names,
    tier,
    direction,
    advisor,
    degree,
    extraNameCount,
  };
}
