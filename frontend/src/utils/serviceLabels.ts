/* 运营控制台服务英文键到中文展示名的统一映射。
   后端 ServiceRun.service 字段保持稳定英文键，便于数据库查询与统计；前端仅做中文展示。 */

export const SERVICE_LABELS: Record<string, string> = {
  positioning: '院校智能定位',
  admissions_search: '夏令营/预推免检索',
  profile_assess: '背景评估',
  email_draft: '套磁邮件生成',
  mentor_match: '导师匹配',
  policy_analysis: '推免政策分析',
  planning: '保研规划',
  unknown: '未知功能',
};

/** 根据后端服务键返回中文功能名；未知键保留原值，避免新服务被静默隐藏。 */
export function serviceLabel(service: string): string {
  return SERVICE_LABELS[service] || service;
}
