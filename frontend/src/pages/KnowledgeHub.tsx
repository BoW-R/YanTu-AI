/* 知识库中心页面：统一入口，包含“知识条目 / 导师评价 / 院校评价 / 经验分享”四个视图。
   - 知识条目：通知标题、摘要/正文与更新日期等管理信息；
   - 导师评价：与“寻找目标导师”同源的导师母表，展示学校、学院、导师、Title、研究方向、联系方式、
     公开主页与风评1/风评2…，支持顶部新增评价匹配归并与导师卡片一键评价；
   - 院校评价：按“学校 → 学院”两级查找既有院校强弱 com 评价，完整展示学校、院系、强弱 com 与备注；
   - 经验分享：外部经验分享链接。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiFetch, ApiError } from '../api/client';
import type {
  DepartmentFacets,
  DepartmentFacetSchool,
  DepartmentReviewItem,
  KnowledgeEntryItem,
  KnowledgeMeta,
  MentorCatalogItem,
  Paginated,
} from '../api/adminTypes';
import Pagination from '../components/Pagination';
import ExternalCardLink from '../components/ExternalCardLink';
import SafeLink from '../components/SafeLink';
import TeacherReviewForm, { type TeacherReviewSubmitResult } from '../components/TeacherReviewForm';
import { safeHttpUrl } from '../utils/url';
import { formatLocalDateTime } from '../utils/time';
import { isRealMentorTitle, resolveMentorHomepage } from '../utils/mentor';

const ENTRY_TYPES = [
  { value: '', label: '全部类型' },
  { value: 'camp', label: '院校推免通知' },
  { value: 'policy_link', label: '院校接收推免链接' },
  { value: 'general_link', label: '通用链接' },
  { value: 'suda_policy_link', label: '苏大政策咨询链接' },
  { value: 'baoyanwang_update', label: '保研网同步更新' },
  { value: 'manual', label: '人工录入条目' },
];

type HubTab = 'knowledge' | 'reviews' | 'departments' | 'experience';

const HUB_TABS: Array<{ value: HubTab; label: string }> = [
  { value: 'knowledge', label: '知识条目' },
  { value: 'reviews', label: '导师评价' },
  { value: 'departments', label: '院校评价' },
  { value: 'experience', label: '经验分享' },
];

interface ReviewFieldProps {
  label: string;
  value?: string | null;
  truncate?: boolean;
  review?: boolean;
  tooltip?: boolean;
}

/** 评价字段：紧凑布局，空字段不占位；长内容截断后悬停展示完整文本。 */
function ReviewField({
  label,
  value,
  truncate = false,
  review = false,
  tooltip = false,
}: ReviewFieldProps) {
  const text = value?.trim();
  if (!text) return null;
  const classes = ['detail-item'];
  if (truncate) classes.push('detail-item--truncate');
  if (review) classes.push('detail-item--review');
  const showTooltip = !review && (truncate || tooltip);
  return (
    <div className={classes.join(' ')} data-tooltip={showTooltip ? text : undefined}>
      <dt>{label}</dt>
      <dd>{text}</dd>
    </div>
  );
}

/** 将导师近期论文/成果转换为可读文本。 */
function publicationText(value: unknown): string {
  if (!Array.isArray(value)) return typeof value === 'string' ? value.trim() : '';
  return value
    .map((item) => {
      if (typeof item === 'string') return item.trim();
      if (!item || typeof item !== 'object') return '';
      const record = item as Record<string, unknown>;
      const title = String(record.title || '').trim();
      if (!title) return '';
      const meta = [record.venue, record.year].filter(Boolean).join(' · ');
      return meta ? `${title}（${meta}）` : title;
    })
    .filter(Boolean)
    .join('；');
}

interface MentorFilters {
  q: string;
  school: string;
  college: string;
  onlyReviewed: boolean;
}

const EMPTY_MENTOR_FILTERS: MentorFilters = { q: '', school: '', college: '', onlyReviewed: false };

function parseHubTab(value: string | null): HubTab {
  if (value === 'reviews' || value === 'departments' || value === 'experience') return value;
  return 'knowledge';
}

interface KnowledgeHubProps {
  initialTab?: HubTab;
}

/** 知识库中心页面组件：知识条目 / 导师评价 / 院校评价 / 经验分享统一入口。 */
export default function KnowledgeHub({ initialTab }: KnowledgeHubProps = {}) {
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get('tab');
  const schoolParam = searchParams.get('school');
  const collegeParam = searchParams.get('college');
  const queryTab: HubTab = parseHubTab(tabParam);
  const [tab, setTab] = useState<HubTab>(initialTab || queryTab);
  const initialTabRef = useRef(initialTab);

  // 知识条目状态
  const [items, setItems] = useState<KnowledgeEntryItem[]>([]);
  const [, setMeta] = useState<KnowledgeMeta>({});
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState('');
  const [entryType, setEntryType] = useState('');
  const [year, setYear] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const pageSize = 12;

  // 导师评价状态
  const [mentors, setMentors] = useState<MentorCatalogItem[]>([]);
  const [mentorTotal, setMentorTotal] = useState(0);
  const [mentorPage, setMentorPage] = useState(1);
  const [mentorQ, setMentorQ] = useState('');
  const [mentorSchool, setMentorSchool] = useState('');
  const [mentorCollege, setMentorCollege] = useState('');
  const [onlyReviewed, setOnlyReviewed] = useState(false);
  const [mentorLoading, setMentorLoading] = useState(false);
  const [mentorError, setMentorError] = useState('');
  const [latestSubmission, setLatestSubmission] = useState<TeacherReviewSubmitResult | null>(null);
  const [reviewNotice, setReviewNotice] = useState('');
  const [reviewDialogMentor, setReviewDialogMentor] = useState<MentorCatalogItem | null>(null);
  const dialogTriggerRef = useRef<HTMLElement | null>(null);
  const mentorFiltersRef = useRef<MentorFilters>({ ...EMPTY_MENTOR_FILTERS });
  const mentorRequestSeq = useRef(0);
  const mentorPageSize = 10;

  // 院校评价状态
  const [facets, setFacets] = useState<DepartmentFacets | null>(null);
  const [facetsLoading, setFacetsLoading] = useState(false);
  const [facetsError, setFacetsError] = useState('');
  const [schoolFilter, setSchoolFilter] = useState('');
  const [selectedSchool, setSelectedSchool] = useState(schoolParam || '');
  const [selectedCollege, setSelectedCollege] = useState(collegeParam || '');
  const [deptViewAll, setDeptViewAll] = useState(false);
  const [deptItems, setDeptItems] = useState<DepartmentReviewItem[]>([]);
  const [deptTotal, setDeptTotal] = useState(0);
  const [deptPage, setDeptPage] = useState(1);
  const [deptLoading, setDeptLoading] = useState(false);
  const [deptError, setDeptError] = useState('');
  const deptPageSize = 10;

  // 经验分享状态
  const [experienceLinks, setExperienceLinks] = useState<any[]>([]);
  const [experienceTotal, setExperienceTotal] = useState(0);
  const [experiencePage, setExperiencePage] = useState(1);
  const [experienceLoading, setExperienceLoading] = useState(false);
  const [experienceError, setExperienceError] = useState('');
  const [experienceQ, setExperienceQ] = useState('');
  const experiencePageSize = 12;

  const syncUrl = (nextTab: HubTab, school = '', college = '') => {
    try {
      const nextParams = new URLSearchParams(searchParams);
      if (nextTab === 'knowledge') {
        nextParams.delete('tab');
        nextParams.delete('school');
        nextParams.delete('college');
      } else if (nextTab === 'departments') {
        nextParams.set('tab', 'departments');
        if (school) nextParams.set('school', school);
        else nextParams.delete('school');
        if (college) nextParams.set('college', college);
        else nextParams.delete('college');
      } else {
        nextParams.set('tab', nextTab);
        nextParams.delete('school');
        nextParams.delete('college');
      }
      setSearchParams(nextParams, { replace: true });
    } catch {
      // 测试或受限环境下忽略 URL 同步异常
    }
  };

  const switchTab = (next: HubTab) => {
    setTab(next);
    if (next === 'departments') {
      syncUrl('departments', selectedSchool, selectedCollege);
    } else {
      syncUrl(next);
      setSelectedSchool('');
      setSelectedCollege('');
      setDeptViewAll(false);
    }
  };

  // 浏览器前进/后退或外部 URL 变化时同步页签与院校选择
  useEffect(() => {
    if (initialTabRef.current && !tabParam) return;
    setTab(queryTab);
    if (queryTab === 'departments') {
      setSelectedSchool(schoolParam || '');
      setSelectedCollege(collegeParam || '');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabParam, schoolParam, collegeParam]);

  useEffect(() => {
    document.title = '知识库中心 · 研途智策';
  }, []);

  // ---------- 知识条目 ----------
  const load = useCallback(async (nextPage = 1) => {
    setLoading(true);
    setError('');
    const params = new URLSearchParams();
    params.set('page', String(nextPage));
    params.set('page_size', String(pageSize));
    if (q.trim()) params.set('q', q.trim());
    if (entryType) params.set('entry_type', entryType);
    if (year.trim()) params.set('year', year.trim());
    try {
      const res = await apiFetch<Paginated<KnowledgeEntryItem>>(`/knowledge/entries?${params.toString()}`);
      setItems(res.items || []);
      setTotal(res.total || 0);
      setMeta((res.meta || {}) as KnowledgeMeta);
      setPage(nextPage);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '知识库加载失败，请稍后重试');
    } finally {
      setLoading(false);
    }
  }, [q, entryType, year]);

  // ---------- 导师评价 ----------
  const currentMentorFilters = useCallback((): MentorFilters => ({
    q: mentorQ,
    school: mentorSchool,
    college: mentorCollege,
    onlyReviewed,
  }), [mentorQ, mentorSchool, mentorCollege, onlyReviewed]);

  const loadMentors = useCallback(async (nextPage = 1, override?: MentorFilters) => {
    const filters: MentorFilters = override ? { ...override } : {
      q: mentorQ,
      school: mentorSchool,
      college: mentorCollege,
      onlyReviewed,
    };
    mentorFiltersRef.current = filters;
    const seq = ++mentorRequestSeq.current;
    setMentorLoading(true);
    setMentorError('');
    const params = new URLSearchParams({
      include_reviews: '1',
      limit: String(mentorPageSize),
      offset: String((nextPage - 1) * mentorPageSize),
    });
    if (filters.q.trim()) params.set('q', filters.q.trim());
    if (filters.school.trim()) params.set('school', filters.school.trim());
    if (filters.college.trim()) params.set('college', filters.college.trim());
    if (filters.onlyReviewed) params.set('has_reviews', '1');
    try {
      const res = await apiFetch<Paginated<MentorCatalogItem>>(`/knowledge/mentors?${params.toString()}`);
      if (seq !== mentorRequestSeq.current) return;
      setMentors(res.items || []);
      setMentorTotal(Number(res.total || 0));
      setMentorPage(nextPage);
    } catch (err) {
      if (seq !== mentorRequestSeq.current) return;
      setMentorError(err instanceof ApiError ? err.message : '导师评价加载失败，请稍后重试');
      setMentors([]);
      setMentorTotal(0);
    } finally {
      if (seq === mentorRequestSeq.current) setMentorLoading(false);
    }
  }, [mentorQ, mentorSchool, mentorCollege, onlyReviewed]);

  const applyMentorFilters = () => {
    const filters: MentorFilters = { ...currentMentorFilters() };
    void loadMentors(1, filters);
  };

  const resetMentorFilters = () => {
    const empty: MentorFilters = { ...EMPTY_MENTOR_FILTERS };
    setMentorQ('');
    setMentorSchool('');
    setMentorCollege('');
    setOnlyReviewed(false);
    setMentorError('');
    setReviewNotice('');
    setLatestSubmission(null);
    mentorFiltersRef.current = { ...empty };
    void loadMentors(1, empty);
  };

  const handleReviewSubmitted = (message: string, result?: TeacherReviewSubmitResult) => {
    setReviewNotice(message);
    if (result) setLatestSubmission(result);
    const filters = { ...mentorFiltersRef.current };
    void loadMentors(mentorPage, filters);
  };

  const closeReviewDialog = () => {
    setReviewDialogMentor(null);
    window.setTimeout(() => dialogTriggerRef.current?.focus(), 0);
  };

  useEffect(() => {
    if (!reviewDialogMentor) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setReviewDialogMentor(null);
        window.setTimeout(() => dialogTriggerRef.current?.focus(), 0);
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [reviewDialogMentor]);

  // ---------- 院校评价 ----------
  const loadFacets = useCallback(async () => {
    setFacetsLoading(true);
    setFacetsError('');
    try {
      const res = await apiFetch<DepartmentFacets>('/knowledge/department-reviews/facets');
      setFacets(res && Array.isArray(res.schools) ? res : { total: 0, school_count: 0, schools: [] });
    } catch (err) {
      setFacetsError(err instanceof ApiError ? err.message : '院校评价目录加载失败，请稍后重试');
      setFacets({ total: 0, school_count: 0, schools: [] });
    } finally {
      setFacetsLoading(false);
    }
  }, []);

  const loadDepartments = useCallback(async (nextPage = 1, school = selectedSchool, college = selectedCollege) => {
    if (!school) {
      setDeptItems([]);
      setDeptTotal(0);
      setDeptPage(1);
      return;
    }
    setDeptLoading(true);
    setDeptError('');
    const params = new URLSearchParams({
      school,
      page: String(nextPage),
      page_size: String(deptPageSize),
    });
    if (college) params.set('college', college);
    try {
      const res = await apiFetch<Paginated<DepartmentReviewItem>>(`/knowledge/department-reviews?${params.toString()}`);
      setDeptItems(res.items || []);
      setDeptTotal(Number(res.total || 0));
      setDeptPage(nextPage);
    } catch (err) {
      setDeptError(err instanceof ApiError ? err.message : '院校评价加载失败，请稍后重试');
      setDeptItems([]);
      setDeptTotal(0);
    } finally {
      setDeptLoading(false);
    }
  }, [selectedSchool, selectedCollege]);

  // ---------- 经验分享 ----------
  const loadExperience = useCallback(async (nextPage = 1) => {
    setExperienceLoading(true);
    setExperienceError('');
    const params = new URLSearchParams({ page: String(nextPage), page_size: String(experiencePageSize) });
    if (experienceQ.trim()) params.set('q', experienceQ.trim());
    try {
      const res = await apiFetch<Paginated<any>>(`/knowledge/experience-links?${params.toString()}`);
      setExperienceLinks(res.items || []);
      setExperienceTotal(Number(res.total || 0));
      setExperiencePage(nextPage);
    } catch (err) {
      setExperienceError(err instanceof ApiError ? err.message : '经验分享加载失败，请稍后重试');
    } finally {
      setExperienceLoading(false);
    }
  }, [experienceQ]);

  useEffect(() => {
    if (tab === 'knowledge') void load(1);
    else if (tab === 'reviews') {
      const filters = { ...mentorFiltersRef.current };
      void loadMentors(1, filters);
    } else if (tab === 'experience') void loadExperience(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab]);

  // 院校评价页签加载目录与当前选择；随学校/学院选择联动
  useEffect(() => {
    if (tab !== 'departments') return;
    void loadFacets();
    if (!selectedSchool) {
      setDeptItems([]);
      setDeptTotal(0);
      setDeptPage(1);
      return;
    }
    if (selectedCollege || deptViewAll) {
      void loadDepartments(1, selectedSchool, selectedCollege);
    } else {
      setDeptItems([]);
      setDeptTotal(0);
      setDeptPage(1);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, selectedSchool, selectedCollege, deptViewAll]);

  const selectSchool = (school: string) => {
    setSelectedSchool(school);
    setSelectedCollege('');
    setDeptViewAll(false);
    syncUrl('departments', school, '');
  };

  const selectCollege = (college: string) => {
    setDeptViewAll(false);
    setSelectedCollege(college);
    syncUrl('departments', selectedSchool, college);
  };

  const viewAllColleges = () => {
    setSelectedCollege('');
    setDeptViewAll(true);
    syncUrl('departments', selectedSchool, '');
  };

  const clearSchool = () => {
    setSelectedSchool('');
    setSelectedCollege('');
    setDeptViewAll(false);
    syncUrl('departments', '', '');
  };

  const selectedFacet: DepartmentFacetSchool | undefined = (facets?.schools || []).find(
    (school) => school.school === selectedSchool,
  );
  const schoolKeyword = schoolFilter.trim();
  const filteredSchools = (facets?.schools || []).filter((school) => {
    if (!schoolKeyword) return true;
    if (school.school.includes(schoolKeyword)) return true;
    return school.colleges.some((college) => college.college.includes(schoolKeyword));
  });
  const selectedColleges = selectedFacet?.colleges || [];

  return (
    <div className="page knowledge-hub-page">
      <div className="page-head">
        <div>
          <h1>知识库中心</h1>
          <p className="muted">统一查看知识条目、导师评价、院校评价与经验分享。</p>
        </div>
      </div>

      <div className="card filters knowledge-tabs" role="tablist" aria-label="知识库视图">
        {HUB_TABS.map((item) => (
          <button
            key={item.value}
            type="button"
            role="tab"
            aria-selected={tab === item.value}
            className={`btn ${tab === item.value ? 'btn-primary' : 'btn-ghost'}`}
            onClick={() => switchTab(item.value)}
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === 'knowledge' ? (
        <>
          <div className="card filters">
            <label className="field">
              <span>关键词</span>
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="标题、摘要、更新日期…" aria-label="关键词" />
            </label>
            <label className="field">
              <span>条目类型</span>
              <select value={entryType} onChange={(e) => setEntryType(e.target.value)} aria-label="条目类型">
                {ENTRY_TYPES.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>适用年份</span>
              <input value={year} onChange={(e) => setYear(e.target.value)} placeholder="例如 2026" aria-label="适用年份" />
            </label>
            <button className="btn btn-primary" onClick={() => load(1)} disabled={loading}>
              {loading ? '查询中…' : '查询'}
            </button>
          </div>

          {error && <div className="alert alert-error">{error}</div>}
          {loading && <div className="page-loading">正在加载知识库…</div>}

          {!loading && !error && items.length === 0 && (
            <div className="card empty-chat">
              <p>暂无符合条件的知识条目，请调整筛选条件后重试。</p>
            </div>
          )}

          <div className="knowledge-list">
            {items.map((entry) => (
              <ExternalCardLink
                key={entry.id}
                href={entry.source_url}
                mode="stretch"
                className="card knowledge-card"
                ariaLabel={`打开来源：${entry.title}`}
              >
                <div className="knowledge-head">
                  <h3>{entry.title}</h3>
                </div>
                {(entry.summary || entry.content) && (
                  <p className="knowledge-summary">{entry.summary || entry.content}</p>
                )}
                <div className="knowledge-meta">
                  <span>来源：{entry.source_name || '未注明'}</span>
                  <span>更新日期：{entry.source_updated_at || entry.updated_at ? formatLocalDateTime(entry.source_updated_at || entry.updated_at, { seconds: false }) : '未标注'}</span>
                </div>
                {entry.source_url && <span className="card-url-text">{entry.source_url}</span>}
              </ExternalCardLink>
            ))}
          </div>

          {!loading && !error && total > 0 && (
            <Pagination page={page} pageSize={pageSize} total={total} onChange={(next) => load(next)} />
          )}
        </>
      ) : tab === 'reviews' ? (
        <>
          <TeacherReviewForm onSubmitted={handleReviewSubmitted} />
          {reviewNotice && <div className="alert alert-success" role="status">{reviewNotice}</div>}
          {latestSubmission && (
            <section className="card latest-review-submission" aria-label="我刚刚发布的评价">
              <div className="section-head">
                <div>
                  <h2>我刚刚发布的评价</h2>
                  <p className="muted small">
                    {[
                      latestSubmission.matched_mentor?.name || latestSubmission.submitted?.teacher || '',
                      latestSubmission.submitted?.school || '',
                      latestSubmission.mentor_created
                        ? `已收录导师并发布${latestSubmission.review_no ? ` · 风评${latestSubmission.review_no}` : ''}`
                        : latestSubmission.match_status === 'matched'
                          ? (latestSubmission.merged_duplicate
                              ? `已发布 · 与已有相同风评合并为风评${latestSubmission.review_no ?? 1}`
                              : `已发布${latestSubmission.review_no ? ` · 风评${latestSubmission.review_no}` : ''}`)
                          : '已发布 · 已公开展示',
                    ].filter(Boolean).join(' · ')}
                  </p>
                </div>
              </div>
              {latestSubmission.submitted?.reputation && (
                <p className="knowledge-summary">{latestSubmission.submitted.reputation}</p>
              )}
            </section>
          )}

          <div className="card filters">
            <label className="field">
              <span>关键词</span>
              <input
                value={mentorQ}
                onChange={(e) => setMentorQ(e.target.value)}
                placeholder="导师姓名、研究方向、风评内容…"
                aria-label="导师评价关键词"
              />
            </label>
            <label className="field">
              <span>学校</span>
              <input
                value={mentorSchool}
                onChange={(e) => setMentorSchool(e.target.value)}
                placeholder="例如 南京大学"
                aria-label="评价学校"
              />
            </label>
            <label className="field">
              <span>学院</span>
              <input
                value={mentorCollege}
                onChange={(e) => setMentorCollege(e.target.value)}
                placeholder="例如 人工智能学院"
                aria-label="评价学院"
              />
            </label>
            <label className="field checkbox-field">
              <span>风评筛选</span>
              <span className="inline-check">
                <input
                  type="checkbox"
                  checked={onlyReviewed}
                  onChange={(e) => setOnlyReviewed(e.target.checked)}
                  aria-label="只看有风评"
                />
                只看有风评
              </span>
            </label>
            <button className="btn btn-primary" onClick={applyMentorFilters} disabled={mentorLoading}>
              {mentorLoading ? '查询中…' : '筛选'}
            </button>
            <button className="btn btn-ghost" type="button" onClick={resetMentorFilters}>
              重置
            </button>
          </div>

          {mentorError && <div className="alert alert-error">{mentorError}</div>}
          {mentorLoading && <div className="page-loading">正在加载导师评价…</div>}
          {!mentorLoading && !mentorError && mentors.length === 0 && (
            <div className="card empty-chat">
              <p>暂无导师评价记录。</p>
            </div>
          )}

          <div className="knowledge-list">
            {mentors.map((mentor) => {
              const data = mentor.data || { name: '', school: '' };
              const mentorTitle = [data.school, data.college, data.name].filter(Boolean).join('·');
              const homepage = resolveMentorHomepage({
                ...data,
                source: data.source || mentor.source,
              });
              const profileUrl = homepage.url || safeHttpUrl(data.profile_source || mentor.source?.url);
              const directionText =
                (data.research_interests || []).filter(Boolean).join('、') || data.direction || '';
              const reviews = mentor.reviews || [];
              const summaryText = typeof data.summary === 'string' ? data.summary : '';
              const labText = typeof data.lab === 'string' ? data.lab : '';
              const recentText = publicationText(data.recent_publications);
              const recruitmentText = typeof data.recruitment_info === 'string' ? data.recruitment_info : '';
              const yearText = mentor.applicable_year ? String(mentor.applicable_year) : '';
              const homepageStatusLabel =
                homepage.homepageStatus === 'official_verified'
                  ? '官方主页已核验'
                  : homepage.homepageStatus === 'provided_unverified'
                    ? '主页线索待核验'
                    : homepage.url
                      ? '公开主页'
                      : '主页待补充';
              const homepageStatusTone =
                homepage.homepageStatus === 'official_verified'
                  ? 'verified'
                  : homepage.homepageStatus === 'provided_unverified'
                    ? 'pending'
                    : 'missing';
              return (
                <article key={mentor.id} className="card link-card mentor-review-card">
                  <div className="knowledge-head mentor-review-head">
                    <div className="mentor-review-title">
                      <span className="mentor-review-avatar" aria-hidden="true">
                        {(data.name || '导').trim().slice(0, 1)}
                      </span>
                      <div className="mentor-review-heading">
                        <div className="mentor-review-eyebrow">
                          <span className={`mentor-homepage-badge is-${homepageStatusTone}`}>
                            {homepageStatusLabel}
                          </span>
                          {reviews.length > 0 && (
                            <span className="mentor-review-count">{reviews.length} 条风评</span>
                          )}
                        </div>
                        <h3>{mentorTitle}</h3>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      aria-label={`评价 ${data.name}`}
                      onClick={(event) => {
                        dialogTriggerRef.current = event.currentTarget;
                        setReviewDialogMentor(mentor);
                      }}
                    >
                      评价
                    </button>
                  </div>
                  <dl className="detail-grid teacher-review-facts mentor-review-facts">
                    <ReviewField label="学校" value={data.school} />
                    <ReviewField label="学院" value={data.college} />
                    <ReviewField label="导师" value={data.name} />
                    {isRealMentorTitle(data.title, data.school, data.name) && (
                      <ReviewField label="Title" value={data.title} />
                    )}
                    <ReviewField label="研究方向" value={directionText} tooltip />
                    <ReviewField label="联系方式" value={data.public_contact} tooltip />
                    <ReviewField label="导师简介 / 摘要" value={summaryText} tooltip />
                    <ReviewField label="实验室 / 课题组" value={labText} tooltip />
                    <ReviewField label="代表成果" value={recentText} truncate />
                    <ReviewField label="招生 / 联系说明" value={recruitmentText} tooltip />
                    <ReviewField label="适用年份" value={yearText} />
                    <div
                      className={`detail-item${profileUrl ? ' detail-item--truncate' : ''}`}
                      data-tooltip={profileUrl || homepage.sourceNote || undefined}
                    >
                      <dt>公开主页</dt>
                      <dd>
                        {profileUrl ? (
                          <>
                            <SafeLink href={profileUrl}>{profileUrl}</SafeLink>
                            {homepage.sourceNote && <span className="small muted"> · {homepage.sourceNote}</span>}
                          </>
                        ) : (
                          <span className="muted">暂无公开主页</span>
                        )}
                      </dd>
                    </div>
                  </dl>
                  {reviews.length > 0 && (
                    <section className="mentor-review-reviews" aria-label="学生风评">
                      <div className="mentor-review-reviews-head">
                        <h4>学生风评</h4>
                        <span>{reviews.length} 条</span>
                      </div>
                      <dl className="teacher-review-facts mentor-review-reviews-list">
                        {reviews.map((review) => (
                          <ReviewField
                            key={review.id}
                            label={`风评${review.review_no}`}
                            value={review.reputation}
                            review
                          />
                        ))}
                      </dl>
                    </section>
                  )}
                </article>
              );
            })}
          </div>

          {!mentorLoading && !mentorError && mentorTotal > 0 && (
            <Pagination
              page={mentorPage}
              pageSize={mentorPageSize}
              total={mentorTotal}
              onChange={(next) => void loadMentors(next, { ...mentorFiltersRef.current })}
            />
          )}

          {reviewDialogMentor && (
            <div
              className="modal-backdrop"
              role="presentation"
              onMouseDown={(event) => {
                if (event.target === event.currentTarget) closeReviewDialog();
              }}
            >
              <div
                className="modal-card review-dialog-card"
                role="dialog"
                aria-modal="true"
                aria-labelledby="teacher-review-dialog-title"
              >
                <div className="section-head">
                  <h2 id="teacher-review-dialog-title">为 {reviewDialogMentor.data?.name} 补充评价</h2>
                  <button type="button" className="btn btn-ghost btn-sm" onClick={closeReviewDialog} aria-label="关闭评价弹窗">
                    关闭
                  </button>
                </div>
                <TeacherReviewForm
                  variant="dialog"
                  identity={{
                    mentorId: reviewDialogMentor.mentor_id || reviewDialogMentor.id,
                    name: reviewDialogMentor.data?.name || '',
                    school: reviewDialogMentor.data?.school || '',
                    college: reviewDialogMentor.data?.college,
                    title: reviewDialogMentor.data?.title,
                  }}
                  initial={{
                    teacherTitle:
                      isRealMentorTitle(
                        reviewDialogMentor.data?.title,
                        reviewDialogMentor.data?.school,
                        reviewDialogMentor.data?.name,
                      )
                        ? reviewDialogMentor.data?.title || ''
                        : '',
                    direction:
                      (reviewDialogMentor.data?.research_interests || []).filter(Boolean).join('、') ||
                      reviewDialogMentor.data?.direction ||
                      '',
                    publicContact: reviewDialogMentor.data?.public_contact || '',
                    profileSource: reviewDialogMentor.data?.profile_source || '',
                    summary: reviewDialogMentor.data?.summary || '',
                    lab: reviewDialogMentor.data?.lab || '',
                    recruitmentInfo: reviewDialogMentor.data?.recruitment_info || '',
                    recentPublications: publicationText(reviewDialogMentor.data?.recent_publications).replace(/；/g, '\n'),
                    applicableYear: reviewDialogMentor.applicable_year ? String(reviewDialogMentor.applicable_year) : '',
                    tags: (reviewDialogMentor.tags || []).join('，'),
                  }}
                  onCancel={closeReviewDialog}
                  onSubmitted={(message, result) => {
                    handleReviewSubmitted(message, result);
                    closeReviewDialog();
                  }}
                />
              </div>
            </div>
          )}
        </>
      ) : tab === 'departments' ? (
        <div className="department-browser">
          <nav className="department-breadcrumb muted small" aria-label="院校评价路径">
            <span>院校评价</span>
            {selectedSchool && (
              <>
                <span aria-hidden="true"> / </span>
                <button type="button" className="btn-link" onClick={() => selectSchool(selectedSchool)}>
                  {selectedSchool}
                </button>
              </>
            )}
            {selectedSchool && selectedCollege && (
              <>
                <span aria-hidden="true"> / </span>
                <span>{selectedCollege}</span>
              </>
            )}
            {selectedSchool && deptViewAll && (
              <>
                <span aria-hidden="true"> / </span>
                <span>全部学院</span>
              </>
            )}
          </nav>

          <div className="department-columns">
            <aside className="card department-schools" aria-label="学校列表">
              <div className="section-head">
                <h2>学校</h2>
                <span className="muted small">
                  {facets ? `共 ${facets.school_count} 所 · ${facets.total} 条` : ''}
                </span>
              </div>
              <label className="field">
                <span>筛选学校</span>
                <input
                  value={schoolFilter}
                  onChange={(e) => setSchoolFilter(e.target.value)}
                  placeholder="输入学校或学院名称筛选"
                  aria-label="筛选学校"
                />
              </label>
              {facetsLoading && <div className="page-loading">正在加载学校目录…</div>}
              {facetsError && <div className="alert alert-error">{facetsError}</div>}
              {!facetsLoading && !facetsError && filteredSchools.length === 0 && (
                <p className="muted">暂无匹配的学校。</p>
              )}
              <div className="department-option-list">
                {filteredSchools.map((school) => (
                  <button
                    key={school.school}
                    type="button"
                    className={`department-option ${selectedSchool === school.school ? 'is-active' : ''}`}
                    aria-pressed={selectedSchool === school.school}
                    onClick={() => selectSchool(school.school)}
                  >
                    <span>{school.school}</span>
                    <span className="muted small">共 {school.total} 条</span>
                  </button>
                ))}
              </div>
            </aside>

            <section className="card department-colleges" aria-label="学院列表">
              <div className="section-head">
                <h2>学院</h2>
              </div>
              {!selectedSchool ? (
                <p className="muted">选择学校后查看学院列表</p>
              ) : (
                <>
                  <div className="inline-actions">
                    <button
                      type="button"
                      className={`btn btn-sm ${deptViewAll ? 'btn-primary' : 'btn-ghost'}`}
                      onClick={viewAllColleges}
                    >
                      查看该校全部学院评价
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={clearSchool}>
                      返回学校列表
                    </button>
                  </div>
                  {selectedColleges.length === 0 && <p className="muted">该校暂无院校评价</p>}
                  <div className="department-option-list">
                    {selectedColleges.map((college) => (
                      <button
                        key={college.college}
                        type="button"
                        className={`department-option ${selectedCollege === college.college && !deptViewAll ? 'is-active' : ''}`}
                        aria-pressed={selectedCollege === college.college && !deptViewAll}
                        onClick={() => selectCollege(college.college)}
                      >
                        <span>{college.college}</span>
                        <span className="flag-row">
                          {college.com_values.map((value) => (
                            <span className="chip" key={value}>{value}</span>
                          ))}
                        </span>
                        <span className="muted small">共 {college.total} 条</span>
                      </button>
                    ))}
                  </div>
                </>
              )}
            </section>

            <section className="department-reviews" aria-label="院校评价列表">
              {!selectedSchool ? (
                <div className="card empty-chat">
                  <p>请选择学校查看院校评价</p>
                </div>
              ) : !selectedCollege && !deptViewAll ? (
                <div className="card empty-chat">
                  <p>请选择学院查看该学院的院校评价，或查看该校全部学院评价。</p>
                </div>
              ) : deptLoading ? (
                <div className="page-loading">正在加载院校评价…</div>
              ) : deptError ? (
                <div className="alert alert-error">{deptError}</div>
              ) : deptItems.length === 0 ? (
                <div className="card empty-chat">
                  <p>该校暂无院校评价</p>
                </div>
              ) : (
                <>
                  <div className="knowledge-list">
                    {deptItems.map((item) => {
                      const payload = item.review_payload || {};
                      const com = typeof payload['强弱com'] === 'string' ? payload['强弱com'] : '';
                      return (
                        <article key={item.id} className="card link-card department-review-card">
                          <div className="knowledge-head">
                            <h3>{item.title}</h3>
                          </div>
                          <dl className="detail-grid teacher-review-facts">
                            <ReviewField label="学校" value={item.school} />
                            <ReviewField label="院系" value={item.college} />
                            <ReviewField label="强弱 com" value={com} />
                            <div className="detail-item">
                              <dt>备注</dt>
                              <dd>{item.note?.trim() || '暂无备注'}</dd>
                            </div>
                          </dl>
                        </article>
                      );
                    })}
                  </div>
                  {deptTotal > 0 && (
                    <Pagination
                      page={deptPage}
                      pageSize={deptPageSize}
                      total={deptTotal}
                      onChange={(next) => void loadDepartments(next, selectedSchool, selectedCollege)}
                    />
                  )}
                </>
              )}
            </section>
          </div>
        </div>
      ) : (
        <>
          <div className="card filters">
            <label className="field">
              <span>关键词</span>
              <input value={experienceQ} onChange={(e) => setExperienceQ(e.target.value)} placeholder="搜索经验分享标题或内容…" aria-label="经验分享关键词" />
            </label>
            <button className="btn btn-primary" onClick={() => void loadExperience(1)} disabled={experienceLoading}>
              {experienceLoading ? '查询中…' : '查询'}
            </button>
          </div>
          {experienceError && <div className="alert alert-error">{experienceError}</div>}
          {experienceLoading && <div className="page-loading">正在加载经验分享…</div>}
          {!experienceLoading && !experienceError && experienceLinks.length === 0 && (
            <div className="card empty-chat"><p>暂无经验分享条目。</p></div>
          )}
          <div className="knowledge-list">
            {experienceLinks.map((item) => (
              <ExternalCardLink
                key={item.id}
                href={item.url}
                mode="stretch"
                className="card knowledge-card"
                ariaLabel={`打开经验分享：${item.title}`}
              >
                <div className="knowledge-head"><h3>{item.title}</h3></div>
                {item.summary && <p className="knowledge-summary">{item.summary}</p>}
                <div className="knowledge-meta">
                  <span>来源：{item.source_name || '外部来源'}</span>
                  {item.discovered_via && <span>发现来源：{item.discovered_via}</span>}
                  <span>更新日期：{item.updated_date || '未标注'}</span>
                </div>
                {Array.isArray(item.tags) && item.tags.length > 0 && (
                  <div className="flag-row">
                    {item.tags.filter((tag: unknown) => tag && String(tag) !== '经验分享').slice(0, 4).map((tag: unknown) => (
                      <span className="chip" key={String(tag)}>{String(tag)}</span>
                    ))}
                  </div>
                )}
                {item.url && <span className="card-url-text">{item.url}</span>}
              </ExternalCardLink>
            ))}
          </div>
          {!experienceLoading && !experienceError && experienceTotal > 0 && (
            <Pagination
              page={experiencePage}
              pageSize={experiencePageSize}
              total={experienceTotal}
              onChange={(next) => void loadExperience(next)}
            />
          )}
        </>
      )}
    </div>
  );
}
