/** 背景评估等级展示映射：优先使用后端 level_label（如“较高”），旧数据回退到兼容枚举。 */
export function resolveLevelLabel(level?: string, levelLabel?: string | null): string {
  if (typeof levelLabel === 'string' && levelLabel.trim()) return levelLabel.trim();
  if (level === 'strong') return '强';
  if (level === 'medium') return '中等';
  if (level === 'weak') return '偏弱';
  if (level === 'unknown') return '待补充';
  return '';
}
