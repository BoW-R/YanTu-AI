/* 个人背景档案页：12 项画像字段表单（含四类动态经历列表）、完整度进度条与缺失项提示、
   保存后展示同步进度，并提供背景评估结果（六维度、优势/短板、建议、下一步行动、引用来源）。 */
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiFetch, ApiError, postJson, putJson } from '../api/client';
import type { Citation, Meta, ProfileData, ProfileResponse } from '../api/types';
import MarkdownView from '../components/MarkdownView';
import AssessmentRadar, { type RadarPoint } from '../components/AssessmentRadar';
import { DimensionBars, ScoreRing } from '../components/AssessmentCharts';
import DegradedBanner, { CitationsList } from '../components/MetaViews';
import { useAuth } from '../context/AuthContext';
import { resolveLevelLabel } from '../utils/assessment';
import { formatLocalDateTime } from '../utils/time';

type ListKey = 'research_experiences' | 'competitions' | 'projects_internships';

interface ProfileForm {
  undergrad_school: string;
  college: string;
  major: string;
  grade: string;
  enrollment_year: string;
  gpa: string;
  gpa_scale: string;
  rank_percent: string;
  rank_text: string;
  cet4: string;
  cet6: string;
  research_experiences: Array<Record<string, string>>;
  publications: Array<Record<string, string>>;
  competitions: Array<Record<string, string>>;
  projects_internships: Array<Record<string, string>>;
  interests: string;
  target_schools: string;
  target_regions: string;
  extra_notes: string;
}

const EMPTY_FORM: ProfileForm = {
  undergrad_school: '',
  college: '',
  major: '',
  grade: '',
  enrollment_year: '',
  gpa: '',
  gpa_scale: '4.0',
  rank_percent: '',
  rank_text: '',
  cet4: '',
  cet6: '',
  research_experiences: [],
  publications: [],
  competitions: [],
  projects_internships: [],
  interests: '',
  target_schools: '',
  target_regions: '',
  extra_notes: '',
};

type ListColumn = {
  key: string;
  label: string;
  placeholder: string;
  type?: 'text' | 'textarea' | 'select';
  options?: string[];
};

type ListFieldConfig = { title: string; columns: ListColumn[] };

const RESEARCH_SECTION_TITLE = '科研经历与论文发表';
const PROJECT_CATEGORY_OPTIONS = ['科研项目', '课程项目', '实习', '竞赛项目', '创新创业', '其他'];
const PROJECT_DEPTH_OPTIONS = ['探索性', '常规', '深入'];
const PUBLICATION_TIER_OPTIONS = [
  'SCI 一区',
  'SCI 二区',
  'SCI 三区',
  'SCI 四区',
  'CCF A',
  'CCF B',
  'CCF C',
  'EI 会议/期刊',
  '中文核心',
  '中文普刊/其他',
  '未标注',
];
const DEFAULT_ASSESSMENT_WEIGHTS: Record<string, number> = {
  academic: 0.3,
  research: 0.3,
  major_fit: 0.2,
  english: 0.1,
  competition: 0.1,
};

const RESEARCH_FIELDS: ListColumn[] = [
  { key: 'title', label: '项目/课题名称', placeholder: '例如：基于对比学习的心电信号诊断研究' },
  { key: 'role', label: '角色', placeholder: '负责人/成员' },
  { key: 'period', label: '时间', placeholder: '例如：2026 春' },
  { key: 'contribution', label: '贡献', placeholder: '例如：算法设计、数据收集、模型训练、实验分析' },
  { key: 'project_intro', label: '项目介绍', placeholder: '具体介绍项目目标、数据、方法或应用场景', type: 'textarea' },
  { key: 'depth', label: '项目深度', placeholder: '请选择', type: 'select', options: PROJECT_DEPTH_OPTIONS },
];

const PUBLICATION_FIELDS: ListColumn[] = [
  { key: 'title', label: '论文/成果标题', placeholder: '没有可留空' },
  { key: 'venue', label: '期刊/会议', placeholder: '例如：课程论文/会议' },
  { key: 'tier', label: '期刊/会议级别', placeholder: '未标注', type: 'select', options: PUBLICATION_TIER_OPTIONS },
  { key: 'status', label: '状态', placeholder: '已发表/在投/撰写中' },
  { key: 'authorship', label: '作者排序', placeholder: '第一作者/参与作者' },
];

const PROJECT_META_FIELDS: ListColumn[] = [
  { key: 'name', label: '项目/实习名称', placeholder: '例如：校内科研助手' },
  { key: 'category', label: '经历类型', placeholder: '请选择', type: 'select', options: PROJECT_CATEGORY_OPTIONS },
  { key: 'role', label: '角色', placeholder: '成员/实习生' },
  { key: 'period', label: '时间', placeholder: '例如：2026 夏' },
];

const PROJECT_INTRO_FIELD: ListColumn = {
  key: 'project_intro',
  label: '项目介绍',
  placeholder: '具体介绍项目内容、你的具体工作、贡献与产出',
  type: 'textarea',
};

const LIST_FIELDS: Record<ListKey, ListFieldConfig> = {
  research_experiences: { title: RESEARCH_SECTION_TITLE, columns: RESEARCH_FIELDS },
  competitions: {
    title: '学科竞赛及获奖',
    columns: [
      { key: 'name', label: '竞赛名称', placeholder: '例如：蓝桥杯' },
      { key: 'level', label: '级别', placeholder: '国家级/省级/校级' },
      { key: 'award', label: '获奖等级', placeholder: '一等奖/二等奖' },
      { key: 'year', label: '年份', placeholder: '例如：2026' },
    ],
  },
  projects_internships: {
    title: '项目、实习及其他经历',
    columns: [...PROJECT_META_FIELDS, PROJECT_INTRO_FIELD],
  },
};

/** 将后端档案对象转换为受控表单字符串字段；科研经历内的论文记录按 linked_research_index 融合回对应科研行。 */
function profileToForm(profile: ProfileData | null): ProfileForm {
  if (!profile) return { ...EMPTY_FORM };
  const str = (value: unknown) => (value === null || value === undefined ? '' : String(value));
  const researchRows = (profile.research_experiences || []).map((item) => {
    const raw = item as Record<string, unknown>;
    const row: Record<string, string> = {};
    RESEARCH_FIELDS.forEach((column) => (row[column.key] = str(raw[column.key])));
    row.project_intro = str(raw.project_intro ?? raw.project_description ?? raw.intro ?? '');
    row.contribution = str(raw.contribution ?? raw.description ?? '');
    row.enable_publication = '0';
    PUBLICATION_FIELDS.forEach((column) => (row[`publication_${column.key}`] = ''));
    return row;
  });
  const publicationRows = profile.publications || [];
  const otherPublications: Array<Record<string, string>> = [];
  publicationRows.forEach((item) => {
    const raw = item as Record<string, unknown>;
    const linkedIndex = Number(raw.linked_research_index);
    const linkedTitle = str(raw.linked_research_title);
    const linkedRow = Number.isInteger(linkedIndex) && linkedIndex >= 0 && linkedIndex < researchRows.length
      ? researchRows[linkedIndex]
      : (linkedTitle ? researchRows.find((row) => row.title === linkedTitle) : undefined);
    if (linkedRow) {
      linkedRow.enable_publication = '1';
      PUBLICATION_FIELDS.forEach((column) => (linkedRow[`publication_${column.key}`] = str(raw[column.key])));
      return;
    }
    const row: Record<string, string> = {};
    PUBLICATION_FIELDS.forEach((column) => (row[column.key] = str(raw[column.key])));
    otherPublications.push(row);
  });
  return {
    undergrad_school: str(profile.undergrad_school),
    college: str(profile.college),
    major: str(profile.major),
    grade: str(profile.grade),
    enrollment_year: str(profile.enrollment_year),
    gpa: str(profile.gpa),
    gpa_scale: profile.gpa_scale !== null && profile.gpa_scale !== undefined ? String(profile.gpa_scale) : '4.0',
    rank_percent: str(profile.rank_percent),
    rank_text: str(profile.rank_text),
    cet4: str(profile.cet4),
    cet6: str(profile.cet6),
    research_experiences: researchRows,
    publications: otherPublications,
    competitions: (profile.competitions || []).map((item) => {
      const row: Record<string, string> = {};
      LIST_FIELDS.competitions.columns.forEach((c) => (row[c.key] = str(item[c.key])));
      return row;
    }),
    projects_internships: (profile.projects_internships || []).map((item) => {
      const raw = item as Record<string, unknown>;
      const row: Record<string, string> = {};
      LIST_FIELDS.projects_internships.columns.forEach((c) => (row[c.key] = str(raw[c.key])));
      const intro = str(raw.project_intro ?? raw.project_description ?? raw.intro ?? raw.description ?? '');
      const oldContribution = str(raw.contribution ?? '');
      row.project_intro = intro && oldContribution && !intro.includes(oldContribution)
        ? `${intro}；${oldContribution}`
        : (intro || oldContribution);
      return row;
    }),
    interests: (profile.interests || []).join('，'),
    target_schools: (profile.target_schools || []).join('，'),
    target_regions: (profile.target_regions || []).join('，'),
    extra_notes: str(profile.extra_notes),
  };
}

/** 将逗号/顿号/分号分隔的文本拆分为去空字符串数组（用于兴趣、目标院校、地域）。 */
function splitList(value: string): string[] {
  return value
    .split(/[,，、;；]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/** 空串转 null，其余解析为有限数值（非法输入返回 null）。 */
function numOrNull(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

/** 去空白后空串转 null，保证显式清空语义。 */
function strOrNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

/** 个人背景档案页面组件：
 * - 加载 GET /api/profile 并回填 12 项画像字段与四类动态经历列表；
 * - 保存 PUT /api/profile 后刷新完整度/缺失项并提示进度已同步；
 * - 点击“开始背景评估”调用 POST /api/services/profile/assess 展示六维度结果、建议、
 *   下一步行动、降级横幅与引用来源。
 */
export default function Profile() {
  const { refreshUser } = useAuth();
  const [form, setForm] = useState<ProfileForm>({ ...EMPTY_FORM });
  const [completeness, setCompleteness] = useState(0);
  const [missing, setMissing] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [assessing, setAssessing] = useState(false);
  const [assessment, setAssessment] = useState<any | null>(null);
  const [assessMeta, setAssessMeta] = useState<Meta | null>(null);
  const [assessCitations, setAssessCitations] = useState<Citation[]>([]);
  const [assessSavedAt, setAssessSavedAt] = useState<string | null>(null);

  const applyAssessment = (payload: any) => {
    if (!payload || !payload.assessment || Object.keys(payload.assessment).length === 0) return;
    setAssessment(payload.assessment);
    setAssessMeta(payload.meta || null);
    setAssessCitations(payload.citations || []);
    setAssessSavedAt(payload.updated_at || payload.created_at || null);
  };

  const applyResponse = (res: ProfileResponse) => {
    setCompleteness(res.completeness);
    setMissing(res.missing_fields || []);
    if (res.profile) {
      setForm(profileToForm(res.profile));
    }
  };

  useEffect(() => {
    document.title = '个人背景档案 · 研途智策';
    apiFetch<ProfileResponse>('/profile')
      .then((res) => {
        applyResponse(res);
      })
      .catch((err) => setError(err instanceof ApiError ? err.message : '加载档案失败'))
      .finally(() => setLoading(false));
    // 只读取数据库里最近一次评估，不重新发起 POST，避免重复消耗模型 token。
    apiFetch<any>('/services/profile/assessment')
      .then((res) => applyAssessment(res))
      .catch(() => undefined);
  }, []);

  const setField = (key: keyof ProfileForm, value: string) => {
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const addRow = (key: ListKey) => {
    setForm((prev) => ({ ...prev, [key]: [...prev[key], {}] }));
  };

  const removeRow = (key: ListKey, index: number) => {
    setForm((prev) => ({ ...prev, [key]: prev[key].filter((_, idx) => idx !== index) }));
  };

  const updateRow = (key: ListKey, index: number, column: string, value: string) => {
    setForm((prev) => ({
      ...prev,
      [key]: prev[key].map((row, idx) => (idx === index ? { ...row, [column]: value } : row)),
    }));
  };

  const handleSave = async () => {
    setError('');
    setMessage('');
    if (!form.college.trim()) {
      setError('学院不能为空');
      return;
    }
    if (!form.major.trim()) {
      setError('专业不能为空');
      return;
    }
    setSaving(true);
    const researchIndexMap = new Map<number, number>();
    const researchPayload: Array<Record<string, string>> = [];
    form.research_experiences.forEach((row, originalIndex) => {
      if (!RESEARCH_FIELDS.some((column) => (row[column.key] || '').trim())) return;
      researchIndexMap.set(originalIndex, researchPayload.length);
      researchPayload.push({
        title: (row.title || '').trim(),
        role: (row.role || '').trim(),
        period: (row.period || '').trim(),
        project_intro: (row.project_intro || '').trim(),
        contribution: (row.contribution || '').trim(),
        depth: (row.depth || '').trim(),
        // 兼容旧版只读取 description 的服务与历史数据
        description: (row.contribution || row.project_intro || '').trim(),
      });
    });
    const linkedPublications = form.research_experiences.flatMap((row, originalIndex) => {
      if (row.enable_publication !== '1') return [];
      const savedIndex = researchIndexMap.get(originalIndex);
      if (savedIndex === undefined) return [];
      const values = Object.fromEntries(PUBLICATION_FIELDS.map((column) => [column.key, (row[`publication_${column.key}`] || '').trim()]));
      if (!Object.values(values).some(Boolean)) return [];
      return [{
        ...values,
        linked_research_index: String(savedIndex),
        linked_research_title: (row.title || '').trim(),
      }];
    });
    const otherPublications = form.publications
      .filter((row) => PUBLICATION_FIELDS.some((column) => (row[column.key] || '').trim()))
      .map((row) => Object.fromEntries(PUBLICATION_FIELDS.map((column) => [column.key, (row[column.key] || '').trim()])));
    const projectsPayload = form.projects_internships
      .filter((row) => ['name', 'category', 'role', 'period', 'project_intro'].some((key) => (row[key] || '').trim()))
      .map((row) => ({
        name: (row.name || '').trim(),
        category: (row.category || '').trim(),
        role: (row.role || '').trim(),
        period: (row.period || '').trim(),
        project_intro: (row.project_intro || '').trim(),
        description: (row.project_intro || '').trim(),
      }));
    const payload = {
      undergrad_school: strOrNull(form.undergrad_school),
      college: strOrNull(form.college),
      major: strOrNull(form.major),
      grade: strOrNull(form.grade),
      enrollment_year: numOrNull(form.enrollment_year),
      gpa: numOrNull(form.gpa),
      gpa_scale: numOrNull(form.gpa_scale),
      rank_percent: numOrNull(form.rank_percent),
      rank_text: strOrNull(form.rank_text),
      cet4: numOrNull(form.cet4),
      cet6: numOrNull(form.cet6),
      research_experiences: researchPayload,
      publications: [...linkedPublications, ...otherPublications],
      competitions: form.competitions.filter((row) => Object.values(row).some((v) => v && v.trim())),
      projects_internships: projectsPayload,
      interests: splitList(form.interests),
      target_schools: splitList(form.target_schools),
      target_regions: splitList(form.target_regions),
      extra_notes: strOrNull(form.extra_notes),
    };
    try {
      // 提交全部字段（空值提交为 null）实现显式清空/合并；后端按完整度自动联动保研进度
      const res = await putJson<ProfileResponse>('/profile', payload);
      applyResponse(res);
      setMessage('档案已保存，完整度与保研进度已同步更新。');
      try {
        await refreshUser();
      } catch {
        // 档案已保存成功，登录态刷新失败不误报保存失败，下次加载自动校正
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const handleAssess = async () => {
    setAssessing(true);
    setError('');
    try {
      // 背景评估不传 profile_override，后端使用已保存的当前用户档案计算；无模型时返回本地知识库生成结果
      const res = await postJson<any>('/services/profile/assess', { message: '请根据我的档案评估保研背景与竞争力' });
      applyAssessment(res);
      if (res.updated_at || res.created_at) setAssessSavedAt(res.updated_at || res.created_at);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '评估失败');
    } finally {
      setAssessing(false);
    }
  };

  if (loading) return <div className="page-loading">正在加载个人档案…</div>;

  const levelLabels: Record<string, string> = { strong: '强', medium: '中等', weak: '偏弱', unknown: '待补充' };
  const displayLevelLabel = (raw?: any): string => {
    return resolveLevelLabel(raw?.level, raw?.level_label) || levelLabels[raw?.level] || (raw?.level ? String(raw.level) : '');
  };
  const assessmentWeights: Record<string, number> = (() => {
    const raw = assessment?.weights;
    if (!raw || typeof raw !== 'object') return DEFAULT_ASSESSMENT_WEIGHTS;
    const merged: Record<string, number> = { ...DEFAULT_ASSESSMENT_WEIGHTS };
    for (const key of Object.keys(DEFAULT_ASSESSMENT_WEIGHTS)) {
      const value = Number((raw as Record<string, unknown>)[key]);
      if (Number.isFinite(value)) merged[key] = value;
    }
    return merged;
  })();
  const weightSummary = `权重：学业 ${Math.round(assessmentWeights.academic * 100)}% · 科研 ${Math.round(assessmentWeights.research * 100)}% · 专业匹配 ${Math.round(assessmentWeights.major_fit * 100)}% · 英语 ${Math.round(assessmentWeights.english * 100)}% · 竞赛 ${Math.round(assessmentWeights.competition * 100)}%`;
  const dimensionLabels: Record<string, string> = {
    academic: '学业竞争力',
    research: '科研竞争力',
    competition: '竞赛竞争力',
    english: '英语能力',
    major_fit: '专业背景匹配度',
    overall: '综合申请竞争力',
  };

  const renderColumnInput = (listKey: ListKey, index: number, row: Record<string, string>, column: ListColumn) => {
    const value = row[column.key] || '';
    if (column.type === 'select') {
      return (
        <select value={value} onChange={(e) => updateRow(listKey, index, column.key, e.target.value)}>
          <option value="">请选择</option>
          {(column.options || []).map((option) => (
            <option key={option} value={option}>{option}</option>
          ))}
        </select>
      );
    }
    if (column.type === 'textarea') {
      return (
        <textarea
          rows={3}
          value={value}
          placeholder={column.placeholder}
          onChange={(e) => updateRow(listKey, index, column.key, e.target.value)}
        />
      );
    }
    return (
      <input
        value={value}
        placeholder={column.placeholder}
        onChange={(e) => updateRow(listKey, index, column.key, e.target.value)}
      />
    );
  };

  const radarPoints: RadarPoint[] = (() => {
    if (!assessment) return [];
    if (Array.isArray(assessment.radar) && assessment.radar.length > 0) {
      return assessment.radar.map((item: any) => {
        const raw = (assessment.dimensions || {})[item.key] || {};
        return {
          key: item.key,
          label: item.label || dimensionLabels[item.key] || item.key,
          score: Number(item.score) || 0,
          level: item.level,
          band: item.band ?? raw.band,
          level_label: item.level_label ?? raw.level_label,
        };
      });
    }
    return Object.entries(assessment.dimensions || {})
      .filter(([key]) => key !== "overall")
      .map(([key, raw]: [string, any]) => ({
        key,
        label: dimensionLabels[key] || key,
        score: Number(raw.score) || 0,
        level: raw.level,
        band: raw.band,
        level_label: raw.level_label,
      }));
  })();

  const assessmentDetails = radarPoints.map((point) => {
    const key = point.key || point.label;
    const raw = (assessment?.dimensions || {})[key] || {};
    return {
      key,
      label: point.label,
      score: point.score,
      level: point.level,
      band: point.band ?? raw.band,
      level_label: point.level_label ?? raw.level_label,
      summary: raw.summary || '',
      evidence: Array.isArray(raw.evidence) ? raw.evidence : [],
    };
  });
  const overallScore = Number(assessment?.summary?.overall_score ?? assessment?.dimensions?.overall?.score);


  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>个人背景档案</h1>
          <p className="muted">档案仅当前登录账号可见，用于个性化背景评估、政策对照、院校定位与套磁邮件草稿。</p>
        </div>
        <div className="page-head-actions">
          <Link to="/progress" className="btn btn-secondary btn-sm">查看保研进度</Link>
          <button className="btn btn-primary btn-sm" onClick={handleSave} disabled={saving}>
            {saving ? '保存中…' : '保存档案'}
          </button>
        </div>
      </div>

      <div className="card completeness-card">
        <div className="progress-bar">
          <div className="progress-fill" style={{ width: `${Math.round(completeness * 100)}%` }} />
        </div>
        <div className="completeness-row">
          <strong>档案完整度：{Math.round(completeness * 100)}%</strong>
          {missing.length === 0 ? (
            <span className="muted">档案信息已完整填写</span>
          ) : (
            <div className="missing-chips">
              {missing.map((item) => (
                <span className="chip" key={item}>待补充：{item}</span>
              ))}
            </div>
          )}
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {message && <div className="alert alert-success">{message}</div>}

      <section className="card form-section">
        <h2>基本信息</h2>
        <div className="form-grid">
          <label className="field">
            <span>本科院校</span>
            <input value={form.undergrad_school} onChange={(e) => setField('undergrad_school', e.target.value)} placeholder="例如：苏州大学" />
          </label>
          <label className="field">
            <span>所属学院</span>
            <input value={form.college} onChange={(e) => setField('college', e.target.value)} placeholder="例如：计算机科学与技术学院" />
          </label>
          <label className="field">
            <span>本科专业</span>
            <input value={form.major} onChange={(e) => setField('major', e.target.value)} placeholder="例如：计算机科学与技术" />
          </label>
          <label className="field">
            <span>当前年级</span>
            <select value={form.grade} onChange={(e) => setField('grade', e.target.value)}>
              <option value="">请选择</option>
              <option value="大一">大一</option>
              <option value="大二">大二</option>
              <option value="大三">大三</option>
              <option value="大四">大四</option>
              <option value="已毕业">已毕业</option>
            </select>
          </label>
          <label className="field">
            <span>入学年份（可选）</span>
            <input type="number" value={form.enrollment_year} onChange={(e) => setField('enrollment_year', e.target.value)} placeholder="例如：2024" />
          </label>
        </div>
      </section>

      <section className="card form-section">
        <h2>学业成绩与英语能力</h2>
        <div className="form-grid">
          <label className="field">
            <span>GPA</span>
            <input type="number" step="0.01" value={form.gpa} onChange={(e) => setField('gpa', e.target.value)} placeholder="例如：3.6" />
          </label>
          <label className="field">
            <span>GPA 满分制</span>
            <input type="number" step="0.1" value={form.gpa_scale} onChange={(e) => setField('gpa_scale', e.target.value)} placeholder="4.0 或 5.0" />
          </label>
          <label className="field">
            <span>专业排名百分比（前 %）</span>
            <input type="number" step="0.1" value={form.rank_percent} onChange={(e) => setField('rank_percent', e.target.value)} placeholder="例如：20 表示前 20%" />
          </label>
          <label className="field">
            <span>排名补充描述</span>
            <input value={form.rank_text} onChange={(e) => setField('rank_text', e.target.value)} placeholder="可选" />
          </label>
          <label className="field">
            <span>CET-4 分数</span>
            <input type="number" value={form.cet4} onChange={(e) => setField('cet4', e.target.value)} placeholder="例如：580" />
          </label>
          <label className="field">
            <span>CET-6 分数</span>
            <input type="number" value={form.cet6} onChange={(e) => setField('cet6', e.target.value)} placeholder="例如：520" />
          </label>
        </div>
      </section>

      <section className="card form-section">
        <div className="form-section-head">
          <div>
            <h2>{RESEARCH_SECTION_TITLE}</h2>
            <p className="muted small">每段科研经历可勾选“同时填写论文发表情况”，将论文/成果直接关联到该项目。</p>
          </div>
          <button className="btn btn-secondary btn-sm" onClick={() => addRow('research_experiences')}>
            + 添加一项
          </button>
        </div>
        {form.research_experiences.length === 0 && <p className="muted small">暂无记录，点击“添加一项”填写真实经历；没有可留空。</p>}
        {form.research_experiences.map((row, index) => (
          <div className="list-row research-row" key={`research-${index}`}>
            <div className="form-grid">
              {RESEARCH_FIELDS.filter((column) => column.key !== 'project_intro').map((column) => (
                <label className="field" key={column.key}>
                  <span>{column.label}</span>
                  {renderColumnInput('research_experiences', index, row, column)}
                </label>
              ))}
            </div>
            <label className="field field-wide project-intro-field">
              <span>{RESEARCH_FIELDS.find((column) => column.key === 'project_intro')?.label}</span>
              {renderColumnInput('research_experiences', index, row, RESEARCH_FIELDS.find((column) => column.key === 'project_intro')!)}
            </label>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={row.enable_publication === '1'}
                onChange={(e) => updateRow('research_experiences', index, 'enable_publication', e.target.checked ? '1' : '0')}
              />
              <span>同时填写论文发表情况</span>
            </label>
            {row.enable_publication === '1' && (
              <div className="nested-publication-grid form-grid">
                {PUBLICATION_FIELDS.map((column) => (
                  <label className="field" key={`publication-${column.key}`}>
                    <span>{column.label}</span>
                    {column.type === 'select' ? (
                      <select
                        value={row[`publication_${column.key}`] || ''}
                        onChange={(e) => updateRow('research_experiences', index, `publication_${column.key}`, e.target.value)}
                      >
                        <option value="">未标注</option>
                        {(column.options || []).map((option) => (
                          <option key={option} value={option}>{option}</option>
                        ))}
                      </select>
                    ) : (
                      <input
                        value={row[`publication_${column.key}`] || ''}
                        placeholder={column.placeholder}
                        onChange={(e) => updateRow('research_experiences', index, `publication_${column.key}`, e.target.value)}
                      />
                    )}
                  </label>
                ))}
              </div>
            )}
            <button className="btn btn-ghost btn-sm remove-row" onClick={() => removeRow('research_experiences', index)}>
              删除
            </button>
          </div>
        ))}
      </section>

      {(Object.keys(LIST_FIELDS) as ListKey[])
        .filter((listKey) => listKey !== 'research_experiences')
        .map((listKey) => {
          const config = LIST_FIELDS[listKey];
          const isProject = listKey === 'projects_internships';
          const metaColumns = isProject
            ? config.columns.filter((column) => column.key !== 'project_intro')
            : config.columns;
          const introColumn = isProject ? config.columns.find((column) => column.key === 'project_intro') : undefined;
          return (
            <section className="card form-section" key={listKey}>
              <div className="form-section-head">
                <h2>{config.title}</h2>
                <button className="btn btn-secondary btn-sm" onClick={() => addRow(listKey)}>
                  + 添加一项
                </button>
              </div>
              {form[listKey].length === 0 && <p className="muted small">暂无记录，点击“添加一项”填写真实经历；没有可留空。</p>}
              {form[listKey].map((row, index) => (
                <div className={`list-row ${isProject ? 'project-row' : ''}`} key={`${listKey}-${index}`}>
                  <div className="form-grid">
                    {metaColumns.map((column) => (
                      <label className="field" key={column.key}>
                        <span>{column.label}</span>
                        {renderColumnInput(listKey, index, row, column)}
                      </label>
                    ))}
                  </div>
                  {introColumn && (
                    <label className="field field-wide project-intro-field">
                      <span>{introColumn.label}</span>
                      {renderColumnInput(listKey, index, row, introColumn)}
                    </label>
                  )}
                  <button className="btn btn-ghost btn-sm remove-row" onClick={() => removeRow(listKey, index)}>
                    删除
                  </button>
                </div>
              ))}
            </section>
          );
        })}

      <section className="card form-section">
        <h2>研究方向与目标</h2>
        <div className="form-grid">
          <label className="field field-wide">
            <span>感兴趣的研究方向（逗号分隔）</span>
            <input value={form.interests} onChange={(e) => setField('interests', e.target.value)} placeholder="例如：人工智能，机器学习" />
          </label>
          <label className="field field-wide">
            <span>目标院校（逗号分隔）</span>
            <input value={form.target_schools} onChange={(e) => setField('target_schools', e.target.value)} placeholder="例如：南京大学，浙江大学" />
          </label>
          <label className="field field-wide">
            <span>目标地域（逗号分隔）</span>
            <input value={form.target_regions} onChange={(e) => setField('target_regions', e.target.value)} placeholder="例如：江苏，上海" />
          </label>
          <label className="field field-wide">
            <span>其他补充</span>
            <textarea rows={3} value={form.extra_notes} onChange={(e) => setField('extra_notes', e.target.value)} placeholder="例如：希望重点提升科研经历或英语成绩" />
          </label>
        </div>
      </section>

      <div className="sticky-actions card">
        <div>
          <strong>保存后可进行个人保研画像评估</strong>
          <p className="muted small">评估结果区分学业、科研、竞赛、英语、专业匹配与综合竞争力。</p>
        </div>
        <div className="page-head-actions">
          <button className="btn btn-secondary" onClick={handleSave} disabled={saving}>
            {saving ? '保存中…' : '保存档案'}
          </button>
          <button className="btn btn-primary" onClick={handleAssess} disabled={assessing}>
            {assessing ? '评估中…' : '开始背景评估'}
          </button>
        </div>
      </div>

      {assessMeta && <DegradedBanner meta={assessMeta} />}
      {assessment && (
        <section className="card result-card">
          <h2>保研背景评估结果</h2>
          {assessSavedAt && (
            <p className="muted small result-saved-note">
              已保留最近一次评估结果（{formatLocalDateTime(assessSavedAt, { seconds: false })}），重新打开页面不会重复调用模型。
            </p>
          )}
          {radarPoints.length > 0 && (
            <>
              <div className="assessment-visual-grid assessment-visual-grid-aligned">
                <div className="assessment-radar-card">
                  <h3>能力雷达图</h3>
                  <AssessmentRadar points={radarPoints} />
                </div>
                <div className="assessment-score-card">
                  <div className="assessment-score-top">
                    <h3>维度评分</h3>
                    <ScoreRing score={Number.isFinite(overallScore) ? overallScore : undefined} />
                  </div>
                  <DimensionBars points={radarPoints} details={assessmentDetails} />
                  {assessment.summary?.overall_score !== undefined && (
                    <p className="muted small assessment-overall-note">综合评分：{assessment.summary.overall_score} / 100（定性参考，不代表录取概率）</p>
                  )}
                  <p className="muted small assessment-weights-note">{weightSummary}</p>
                </div>
              </div>
            </>
          )}
          <div className="dimension-grid">
            {Object.entries(assessment.dimensions || {}).map(([key, raw]: [string, any]) => (
              <div className="dimension-card" key={key}>
                <div className="dimension-head">
                  <h3>{dimensionLabels[key] || key}</h3>
                  <span className={`level-badge level-${raw.band || raw.level}`}>{displayLevelLabel(raw)}</span>
                </div>
                <p>{raw.summary}</p>
                {raw.evidence && raw.evidence.length > 0 && (
                  <ul className="small-list">
                    {raw.evidence.map((line: string, idx: number) => (
                      <li key={idx}>{line}</li>
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </div>
          <div className="result-columns">
            <div>
              <h3>优势</h3>
              <ul className="small-list">{assessment.strengths?.map((item: string, idx: number) => <li key={idx}>{item}</li>)}</ul>
            </div>
            <div>
              <h3>待补充 / 短板</h3>
              <ul className="small-list">{assessment.gaps?.map((item: string, idx: number) => <li key={idx}>{item}</li>)}</ul>
            </div>
          </div>
          <h3>具体建议</h3>
          <ul className="small-list">{assessment.recommendations?.map((item: string, idx: number) => <li key={idx}>{item}</li>)}</ul>
          {assessment.next_actions && assessment.next_actions.length > 0 && (
            <>
              <h3>下一步行动</h3>
              <div className="action-list">
                {assessment.next_actions.map((action: any, idx: number) => (
                  <div className="action-item" key={idx}>
                    <strong>{action.task}</strong>
                    <span className="muted small">建议时间：{action.suggested_time} · 参考：{action.reference}</span>
                  </div>
                ))}
              </div>
            </>
          )}
          {assessment.narrative && (
            <details className="citation-details" open>
              <summary>完整评估说明</summary>
              <MarkdownView content={assessment.narrative} />
            </details>
          )}
          <CitationsList citations={assessCitations} />
        </section>
      )}
    </div>
  );
}
