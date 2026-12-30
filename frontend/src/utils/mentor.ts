import { safeHttpUrl } from './url';

/* 导师字段展示辅助：与后端 backend/app/knowledge/mentor_title.py 保持同一判别口径。
   - isRealMentorTitle：区分真实职称/职务与“XX大学XX导师公开信息”“导师公开信息（用户附件整理）”等抓取说明；
   - cleanMentorTitle：非真实职称返回 null，供卡片/表单/下拉统一省略占位字段。 */

const PLACEHOLDER_MARKERS = ['导师公开信息', '用户附件整理', '附件整理'];
const TITLE_KEYWORDS = [
  '教授', '副教授', '讲师', '助教', '研究员', '副研究员', '助理研究员',
  '博导', '博士生导师', '硕士生导师', '院士', '主任', '院长', '副院长', '书记',
  '处长', '部长', '校长', '所长', '副所长', '工程师', '实验师', '高级实验师',
  '博士后', '特聘', '长聘', '讲席', '杰青', '优青', '长江', '青年', '杰出',
  '荣誉', '顾问', '主席', '首席', '教师', '专家',
];

export function normalizeMentorTitleText(value?: string | null): string {
  if (value === null || value === undefined) return '';
  const text = String(value)
    .normalize('NFKC')
    .replace(/[​‌‍﻿]/g, '')
    .replace(/ /g, ' ')
    .replace(/　/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return text;
}

export function isRealMentorTitle(
  value?: string | null,
  school?: string | null,
  name?: string | null,
): boolean {
  const text = normalizeMentorTitleText(value);
  if (!text) return false;
  const compact = text.replace(/\s+/g, '');
  if (PLACEHOLDER_MARKERS.some((marker) => compact.includes(marker))) return false;
  if (/^.{0,80}公开信息(?:[（(][^)）]*[)）])?$/.test(compact)) return false;
  const schoolText = normalizeMentorTitleText(school).replace(/\s+/g, '');
  const nameText = normalizeMentorTitleText(name).replace(/\s+/g, '');
  if (schoolText && nameText && compact === `${schoolText}${nameText}导师公开信息`) return false;
  if (['导师公开信息', '公开信息', '暂无公开信息'].includes(compact)) return false;
  if (compact.includes('公开信息')) {
    let remainder = compact.replace(/公开信息/g, '');
    if (schoolText) remainder = remainder.split(schoolText).join('');
    if (nameText) remainder = remainder.split(nameText).join('');
    if (!TITLE_KEYWORDS.some((keyword) => remainder.includes(keyword))) return false;
    if (compact.length > 40) return false;
  }
  if (compact.length > 120) return false;
  return true;
}

export function cleanMentorTitle(
  value?: string | null,
  school?: string | null,
  name?: string | null,
): string | null {
  const text = normalizeMentorTitleText(value);
  return isRealMentorTitle(text, school, name) ? text : null;
}



export type MentorHomepageKind = 'official_profile' | 'source_page' | 'none';

export interface MentorHomepageInfo {
  /** 校验后的可展示/可跳转链接；无合法链接时为 null */
  url: string | null;
  /** official_profile=官方个人主页；source_page=来源页面（不冒充个人主页）；none=暂无 */
  kind: MentorHomepageKind;
  /** 中性展示标签：官方个人主页 / 来源页面 / 暂无公开主页 */
  label: string;
  /** 主页来源说明（无则不展示） */
  sourceNote: string | null;
  homepageStatus: string | null;
}

export interface MentorHomepageInput {
  profile_source?: string | null;
  source?: { url?: string | null; name?: string | null } | null;
  source_url?: string | null;
  homepage_status?: string | null;
  homepage_source?: string | null;
  homepage_note?: string | null;
}

/** 统一解析导师主页链接：优先官方个人主页 profile_source，其次来源页面 source.url，否则中性缺口。
 *  仅接受 http/https；非官方/非法链接不渲染为可点击外链。 */
export function resolveMentorHomepage(input?: MentorHomepageInput | null): MentorHomepageInfo {
  const data = input || {};
  const status = normalizeMentorTitleText(data.homepage_status) || null;
  const profilesSource = normalizeMentorTitleText(data.profile_source);
  const official = safeHttpUrl(profilesSource);
  if (official) {
    const noteText = normalizeMentorTitleText(data.homepage_source);
    return {
      url: official,
      kind: 'official_profile',
      label: '官方个人主页',
      sourceNote: noteText || (status === 'provided_unverified' ? '用户提供主页线索' : '官方公开页面'),
      homepageStatus: status,
    };
  }
  const sourceUrl = safeHttpUrl(data.source?.url || data.source_url || '');
  if (sourceUrl) {
    const noteText = normalizeMentorTitleText(data.homepage_source);
    return {
      url: sourceUrl,
      kind: 'source_page',
      label: '来源页面',
      sourceNote: noteText || normalizeMentorTitleText(data.source?.name) || '公开来源页面',
      homepageStatus: status,
    };
  }
  return {
    url: null,
    kind: 'none',
    label: '暂无公开主页',
    sourceNote: null,
    homepageStatus: status,
  };
}
