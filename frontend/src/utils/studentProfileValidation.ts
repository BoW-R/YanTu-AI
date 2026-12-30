/** 学籍四字段（学号、学院、专业、姓名）前端必填校验：与后端校验规则保持中文提示一致。 */

export interface StudentProfileFields {
  student_no: string;
  college: string;
  major: string;
  full_name: string;
}

export const STUDENT_NO_PATTERN = /^[A-Za-z0-9]{4,24}$/;

/** 校验学籍四字段，返回首条中文错误提示；全部合法时返回空字符串。 */
export function validateStudentProfileFields(fields: StudentProfileFields): string {
  const studentNo = fields.student_no.trim();
  if (!STUDENT_NO_PATTERN.test(studentNo)) {
    return '请填写 4-24 位字母或数字的学号';
  }
  const college = fields.college.trim();
  if (college.length < 2 || college.length > 64) {
    return '学院需为 2-64 个字符';
  }
  const major = fields.major.trim();
  if (major.length < 2 || major.length > 64) {
    return '专业需为 2-64 个字符';
  }
  const fullName = fields.full_name.trim();
  if (fullName.length < 2 || fullName.length > 32) {
    return '姓名需为 2-32 个字符';
  }
  return '';
}

/** 学籍字段 key 到中文名映射（缺失字段提示与补录页标签使用）。 */
export const STUDENT_FIELD_LABELS: Record<string, string> = {
  student_no: '学号',
  college: '学院',
  major: '专业',
  full_name: '姓名',
};
