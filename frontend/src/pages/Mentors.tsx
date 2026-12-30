/* 导师匹配页：选择具体导师或按条件匹配，展示匹配分、研究方向匹配点、可介绍经历、
   补充了解信息、公开联系方式/招生信息、联系注意事项与跳转套磁邮件入口。 */
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiFetch, ApiError, postJson } from '../api/client';
import type { Citation, KnowledgeItem, ListResponse } from '../api/types';
import MarkdownView from '../components/MarkdownView';
import { CitationsList } from '../components/MetaViews';
import ExternalCardLink from '../components/ExternalCardLink';
import Pagination from '../components/Pagination';
import SafeLink from '../components/SafeLink';
import { isRealMentorTitle, resolveMentorHomepage } from '../utils/mentor';

/** 将逗号/顿号/分号分隔输入拆分为去空数组。 */
function splitList(value: string): string[] {
  return value.split(/[,，、;；]/).map((s) => s.trim()).filter(Boolean);
}

/** 将导师匹配结果编码为套磁页草稿参数，跳转后无需再次手动填写导师信息。 */
function buildMentorEmailLink(match: any): string {
  const params = new URLSearchParams();
  const mentor = match?.mentor || {};
  const homepage = resolveMentorHomepage({ ...mentor, source: mentor.source || match?.source }).url || '';
  if (mentor.id) params.set('mentor_id', String(mentor.id));
  if (mentor.name) params.set('mentor_name', String(mentor.name));
  if (homepage) params.set('mentor_homepage', String(homepage));
  if (mentor.college) params.set('mentor_college', String(mentor.college));
  if (mentor.school) params.set('mentor_school', String(mentor.school));
  if (mentor.research_interests?.length) {
    params.set('mentor_research', mentor.research_interests.join('，'));
  }
  return `/email?${params.toString()}`;
}

const CATALOG_PAGE_SIZE = 20;

/** 导师匹配页面组件：支持选择具体导师或按学校/学院/兴趣条件匹配；
 * 展示匹配分、匹配点、可介绍经历、补充了解信息、公开联系方式/招生信息与联系注意事项，
 * 并可从卡片跳转到套磁邮件页（携带 mentor_id）。
 */
export default function Mentors() {
  const [searchParams] = useSearchParams();
  const promptHint = searchParams.get('prompt');
  const [mentors, setMentors] = useState<KnowledgeItem[]>([]);
  const [mentorOptions, setMentorOptions] = useState<Array<{ id: string; name: string; school: string; college?: string | null; title?: string | null }>>([]);
  const [catalogTotal, setCatalogTotal] = useState(0);
  const [catalogPage, setCatalogPage] = useState(1);
  const [catalogSchool, setCatalogSchool] = useState('');
  const [catalogCollege, setCatalogCollege] = useState('');
  const [catalogQuery, setCatalogQuery] = useState('');
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [school, setSchool] = useState('南京大学');
  const [college, setCollege] = useState('');
  const [interests, setInterests] = useState('机器学习');
  const [mentorId, setMentorId] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<any | null>(null);
  const [citations, setCitations] = useState<Citation[]>([]);
  const catalogRequestSeq = useRef(0);

  const loadCatalog = async (
    page = 1,
    filters?: { school?: string; college?: string; query?: string },
  ) => {
    const seq = ++catalogRequestSeq.current;
    setCatalogLoading(true);
    const params = new URLSearchParams({
      limit: String(CATALOG_PAGE_SIZE),
      offset: String((page - 1) * CATALOG_PAGE_SIZE),
    });
    const nextSchool = filters?.school ?? catalogSchool;
    const nextCollege = filters?.college ?? catalogCollege;
    const nextQuery = filters?.query ?? catalogQuery;
    if (nextSchool.trim()) params.set('school', nextSchool.trim());
    if (nextCollege.trim()) params.set('college', nextCollege.trim());
    if (nextQuery.trim()) params.set('q', nextQuery.trim());
    try {
      const res = await apiFetch<ListResponse<KnowledgeItem>>(`/knowledge/mentors?${params.toString()}`);
      if (seq !== catalogRequestSeq.current) return;
      setMentors(res.items || []);
      setCatalogTotal(Number(res.total || 0));
      setCatalogPage(page);
    } catch {
      if (seq !== catalogRequestSeq.current) return;
      setMentors([]);
      setCatalogTotal(0);
    } finally {
      if (seq === catalogRequestSeq.current) setCatalogLoading(false);
    }
  };

  useEffect(() => {
    document.title = '寻找目标导师 · 研途智策';
    void loadCatalog(1);
    apiFetch<{ items?: any[] }>('/knowledge/mentors/options')
      .then((res) => {
        const options = (res.items || [])
          .map((item: any) => {
            const data = item.data || {};
            const id = String(item.id || item.mentor_id || data.id || '');
            const name = String(item.name ?? data.name ?? '');
            const school = String(item.school ?? data.school ?? '');
            const rawTitle = item.title ?? data.title ?? null;
            return {
              id,
              name,
              school,
              college: item.college ?? data.college ?? null,
              title: isRealMentorTitle(rawTitle, school, name) ? rawTitle : null,
            };
          })
          .filter((item) => item.id && item.name);
        setMentorOptions(options);
      })
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const resetCatalogFilters = () => {
    setCatalogSchool('');
    setCatalogCollege('');
    setCatalogQuery('');
    void loadCatalog(1, { school: '', college: '', query: '' });
  };

  const submit = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await postJson<any>('/services/mentors/match', {
        school: school.trim() || null,
        college: college.trim() || null,
        research_interests: splitList(interests).length ? splitList(interests) : null,
        mentor_id: mentorId || null,
        limit: 8,
      });
      setResult(res);
      setCitations(res.citations || []);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导师匹配失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>寻找目标导师</h1>
          <p className="muted">基于公开导师信息进行方向匹配，展示研究方向、匹配点与联系注意事项。</p>
        </div>
      </div>

      {/* 来自首页 qp09（auto_send=false）的提示：需先选择导师再分析 */}
      {promptHint && !mentorId && (
        <div className="alert alert-info">
          「{promptHint}」—— 请先在下方选择一位导师，再点击“开始匹配分析”。
        </div>
      )}

      <div className="card form-section">
        <h2>筛选条件</h2>
        <div className="form-grid">
          <label className="field">
            <span>导师</span>
            <select value={mentorId} onChange={(e) => setMentorId(e.target.value)}>
              <option value="">按条件匹配（不指定具体导师）</option>
              {(mentorOptions.length
                ? mentorOptions
                : mentors.map((item) => {
                    const rawTitle = item.data.title ?? null;
                    return {
                      id: item.id,
                      name: item.data.name,
                      school: item.data.school,
                      title: isRealMentorTitle(rawTitle, item.data.school, item.data.name) ? rawTitle : null,
                    };
                  })
              ).map((item) => (
                <option key={item.id} value={item.id}>
                  {[item.name, item.school, item.title].filter(Boolean).join(' · ')}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>院校</span>
            <input value={school} onChange={(e) => setSchool(e.target.value)} placeholder="例如：南京大学" />
          </label>
          <label className="field">
            <span>学院</span>
            <input value={college} onChange={(e) => setCollege(e.target.value)} placeholder="例如：人工智能学院" />
          </label>
          <label className="field">
            <span>研究兴趣关键词（逗号分隔）</span>
            <input value={interests} onChange={(e) => setInterests(e.target.value)} placeholder="例如：机器学习，强化学习" />
          </label>
        </div>
        <button className="btn btn-primary" onClick={submit} disabled={loading}>
          {loading ? '分析中…' : mentorId ? '开始导师匹配分析' : '查找匹配导师'}
        </button>
      </div>

      {error && (
        <div className="banner-stack">
          <div className="alert alert-error" role="alert">{error}</div>
        </div>
      )}

      {result && (
        <>
          <div className="section-head">
            <h2>匹配结果（{result.matches?.length || 0} 位）</h2>
          </div>
          {(!result.matches || result.matches.length === 0) && (
            <div className="card muted">未找到符合条件的导师公开信息，请调整院校或方向关键词。</div>
          )}
          <div className="mentor-grid">
            {(result.matches || []).map((match: any) => {
              const homepage = resolveMentorHomepage({
                ...match.mentor,
                source: match.mentor?.source || match.source,
              });
              const profileUrl = homepage.url || match.mentor?.profile_source || match.source?.url || null;
              const matchTitle = isRealMentorTitle(
                match.mentor?.title,
                match.mentor?.school,
                match.mentor?.name,
              )
                ? match.mentor?.title
                : '';
              return (
                <ExternalCardLink
                  key={match.mentor?.id}
                  href={profileUrl}
                  mode="stretch"
                  className="card mentor-card"
                  ariaLabel={`打开导师主页：${match.mentor?.name || '导师'}`}
                >
                  <div className="mentor-head">
                    <div>
                      <h3>{match.mentor?.name}</h3>
                      <p className="muted small">
                        {[match.mentor?.school, match.mentor?.college, matchTitle || '暂无公开信息']
                          .filter(Boolean)
                          .join(' · ')}
                      </p>
                    </div>
                    <div className="score-ring" title="方向匹配分">
                      <strong>{match.match_score}</strong>
                      <span>/100</span>
                    </div>
                  </div>
                  <div className="flag-row">
                    {(match.mentor?.research_interests || []).map((tag: string) => (
                      <span className="chip" key={tag}>{tag}</span>
                    ))}
                  </div>
                  <p className="small">{match.research_match_note}</p>
                  {match.mentor?.summary && (
                    <div className="kv-row">
                      <span className="kv-label">导师简介</span>
                      <span className="small">{match.mentor.summary}</span>
                    </div>
                  )}
                  <div className="kv-row">
                    <span className="kv-label">匹配点</span>
                    <ul className="small-list">
                      {(match.match_points || []).map((point: string, idx: number) => <li key={idx}>{point}</li>)}
                    </ul>
                  </div>
                  <div className="kv-row">
                    <span className="kv-label">可重点介绍的经历</span>
                    <ul className="small-list">
                      {(match.suggested_experiences || []).map((item: string, idx: number) => <li key={idx}>{item}</li>)}
                    </ul>
                  </div>
                  {match.info_gaps?.length > 0 && (
                    <div className="alert alert-warning compact">
                      <strong>补充了解信息</strong>
                      <ul className="small-list">
                        {match.info_gaps.map((gap: string, idx: number) => <li key={idx}>{gap}</li>)}
                      </ul>
                    </div>
                  )}
                  <div className="kv-row">
                    <span className="kv-label">公开联系方式</span>
                    <span>{match.mentor?.public_contact || '暂无公开信息'}</span>
                  </div>
                  <div className="kv-row">
                    <span className="kv-label">招生信息</span>
                    <span>{match.mentor?.recruitment_info || '暂无公开信息'}</span>
                  </div>
                  <div className="kv-row">
                    <span className="kv-label">{homepage.kind === 'source_page' ? '来源页面' : '官方个人主页'}</span>
                    <span>
                      {homepage.url ? (
                        <SafeLink href={homepage.url} className="card-link-interactive">{homepage.url}</SafeLink>
                      ) : (
                        '暂无公开主页'
                      )}
                    </span>
                  </div>
                  <div className="kv-row">
                    <span className="kv-label">联系注意事项</span>
                    <ul className="small-list">
                      {(match.contact_notes || []).map((note: string, idx: number) => <li key={idx}>{note}</li>)}
                    </ul>
                  </div>
                  <div className="knowledge-meta">
                    <span>主页来源：{homepage.sourceNote || '暂无公开主页'}</span>
                    {match.mentor?.homepage_status && (
                      <span>
                        {match.mentor?.homepage_status === 'official_verified'
                          ? '官方公开页面'
                          : '用户提供主页线索'}
                      </span>
                    )}
                  </div>
                  {profileUrl && <span className="card-url-text">{profileUrl}</span>}
                  <div className="card-actions">
                    <Link
                      to={buildMentorEmailLink(match)}
                      className="btn btn-primary btn-sm card-link-interactive"
                    >
                      去写套磁邮件草稿
                    </Link>
                  </div>
                </ExternalCardLink>
              );
            })}
          </div>
          {result.narrative && (
            <section className="card">
              <h2>匹配说明</h2>
              <MarkdownView content={result.narrative} />
              <CitationsList citations={citations} />
            </section>
          )}
        </>
      )}

      <section className="card">
        <div className="section-head">
          <h2>导师公开信息</h2>
          <span className="muted small">共 {catalogTotal} 位导师 · 本页 {mentors.length} 位</span>
        </div>
        <div className="form-grid mentor-catalog-filters" aria-label="导师名录筛选">
          <label className="field">
            <span>名录院校</span>
            <input value={catalogSchool} onChange={(e) => setCatalogSchool(e.target.value)} placeholder="例如：清华大学" aria-label="名录院校" />
          </label>
          <label className="field">
            <span>名录学院</span>
            <input value={catalogCollege} onChange={(e) => setCatalogCollege(e.target.value)} placeholder="例如：计算机学院" aria-label="名录学院" />
          </label>
          <label className="field">
            <span>姓名 / 研究方向</span>
            <input value={catalogQuery} onChange={(e) => setCatalogQuery(e.target.value)} placeholder="搜索姓名、方向或摘要" aria-label="名录关键词" />
          </label>
        </div>
        <div className="inline-actions mentor-catalog-actions">
          <button className="btn btn-primary btn-sm" type="button" onClick={() => void loadCatalog(1)} disabled={catalogLoading}>
            {catalogLoading ? '查询中…' : '筛选名录'}
          </button>
          <button className="btn btn-ghost btn-sm" type="button" onClick={resetCatalogFilters} disabled={catalogLoading}>重置</button>
        </div>
        {catalogLoading && <div className="page-loading">正在加载导师名录…</div>}
        {!catalogLoading && mentors.length === 0 && <div className="muted mentor-catalog-empty">暂无符合条件的导师。</div>}
        <div className="knowledge-list mentor-catalog-list">
          {mentors.map((item) => {
            const homepage = resolveMentorHomepage({
              ...item.data,
              source: item.source,
              source_url: item.source?.url || null,
            });
            const profileUrl = homepage.url || null;
            return (
            <ExternalCardLink
              key={item.id}
              href={profileUrl}
              className="knowledge-card"
              ariaLabel={`打开来源：${item.data.name}`}
            >
              <div className="knowledge-head">
                <h3>{item.data.name} · {item.data.school} {item.data.college}</h3>
              </div>
              {item.data.summary && (
                <p className="small">{item.data.summary}</p>
              )}
              <div className="kv-row">
                <span className="kv-label">{homepage.kind === 'source_page' ? '来源页面' : '官方个人主页'}</span>
                <span className="small">
                  {homepage.url ? (
                    <span className="card-url-text">{homepage.url}</span>
                  ) : (
                    '暂无公开主页'
                  )}
                </span>
              </div>
              {item.data.public_contact && (
                <div className="kv-row">
                  <span className="kv-label">公开联系方式</span>
                  <span>{item.data.public_contact}</span>
                </div>
              )}
              <div className="knowledge-meta">
                <span>研究方向：{(item.data.research_interests || []).join('、') || '暂无公开信息'}</span>
                <span>适用年份：{item.applicable_year ?? '未标注'}</span>
                <span>来源：{item.source?.name || item.source?.url || '未注明'}</span>
              </div>
            </ExternalCardLink>
            );
          })}
        </div>
        <Pagination page={catalogPage} pageSize={CATALOG_PAGE_SIZE} total={catalogTotal} onChange={(next) => void loadCatalog(next)} />
      </section>
    </div>
  );
}
