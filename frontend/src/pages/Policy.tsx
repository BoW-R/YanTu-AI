/* 苏大政策咨询页：提交学院/年份/问题调用 /api/services/policy/analyze，展示政策分析正文、
   信息缺口、结构化条款依据、命中政策与引用来源，并列出苏大推免政策资料。 */
import { useEffect, useState } from 'react';
import { apiFetch, ApiError, postJson } from '../api/client';
import type { Citation, KnowledgeItem, ListResponse } from '../api/types';
import MarkdownView from '../components/MarkdownView';
import { CitationsList } from '../components/MetaViews';
import ExternalCardLink from '../components/ExternalCardLink';

/** 政策条款主题代码到中文标签的展示映射（与 data/knowledge/SCHEMA.md 中 topic 取值一致）。 */
const TOPIC_LABELS: Record<string, string> = {
  gpa: 'GPA 与学业成绩',
  rank: '专业排名要求',
  research: '科研成果认定',
  competition: '学科竞赛加分',
  comprehensive_score: '综合评价计算办法',
  eligibility: '推免申请条件',
  materials: '材料提交要求',
  timeline: '申请及公示时间',
  other: '其他规定',
};

/** 苏大政策咨询页面组件：按学院/年份/问题发起政策分析，展示正文、信息缺口、
 * 结构化条款、命中政策条目（适用年份/来源）与完整引用列表。
 */
export default function Policy() {
  const [college, setCollege] = useState('计算机科学与技术学院');
  const [policyYear, setPolicyYear] = useState(String(new Date().getFullYear()));
  const [question, setQuestion] = useState('请帮我分析苏大计算机学院最新推免政策。');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<any | null>(null);
  const [citations, setCitations] = useState<Citation[]>([]);
  const [policies, setPolicies] = useState<KnowledgeItem[]>([]);
  const [policyLinks, setPolicyLinks] = useState<any[]>([]);
  const [policyLinkQuery, setPolicyLinkQuery] = useState('');

  const loadPolicyLinks = async (q = '') => {
    const params = new URLSearchParams();
    params.set('page_size', '50');
    if (q.trim()) params.set('q', q.trim());
    try {
      const res = await apiFetch<ListResponse<any>>(`/knowledge/policy-links?${params.toString()}`);
      setPolicyLinks(res.items || []);
    } catch {
      setPolicyLinks([]);
    }
  };

  useEffect(() => {
    document.title = '苏大政策咨询 · 研途智策';
    apiFetch<ListResponse<KnowledgeItem>>('/knowledge/policies')
      .then((res) => setPolicies(res.items))
      .catch(() => undefined);
    void loadPolicyLinks('');
  }, []);

  const analyze = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await postJson<any>('/services/policy/analyze', {
        college: college.trim() || null,
        policy_year: Number(policyYear) || null,
        question: question.trim() || null,
      });
      setResult(res);
      setCitations(res.citations || []);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '政策分析失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>苏大政策咨询</h1>
          <p className="muted">区分学校推免资格、学院推荐条件、校外接收条件与个人录取竞争力；不同学院规则严格隔离，不混用。</p>
        </div>
      </div>

      <div className="card form-section">
        <h2>分析条件</h2>
        <div className="form-grid">
          <label className="field">
            <span>所属学院</span>
            <input list="college-options" value={college} onChange={(e) => setCollege(e.target.value)} placeholder="例如：计算机科学与技术学院" />
            <datalist id="college-options">
              <option value="计算机科学与技术学院" />
              <option value="外国语学院" />
              <option value="政治与公共管理学院" />
              <option value="王健法学院" />
            </datalist>
          </label>
          <label className="field">
            <span>政策年份</span>
            <input type="number" value={policyYear} onChange={(e) => setPolicyYear(e.target.value)} />
          </label>
          <label className="field field-wide">
            <span>咨询问题（可选）</span>
            <textarea rows={2} value={question} onChange={(e) => setQuestion(e.target.value)} />
          </label>
        </div>
        <button className="btn btn-primary" onClick={analyze} disabled={loading}>
          {loading ? '分析中…' : '开始政策分析'}
        </button>
      </div>

      {error && (
        <div className="banner-stack">
          <div className="alert alert-error" role="alert">{error}</div>
        </div>
      )}

      {result && (
        <section className="card result-card">
          <h2>政策分析结果</h2>
          <MarkdownView content={result.answer || ''} />
          {result.missing_data && result.missing_data.length > 0 && (
            <div className="alert alert-warning">
              <strong>补充信息</strong>
              <ul className="small-list">
                {result.missing_data.map((item: string, idx: number) => (
                  <li key={idx}>{item}</li>
                ))}
              </ul>
            </div>
          )}
          {result.conditions && result.conditions.length > 0 && (
            <>
              <h3>结构化条款依据</h3>
              <div className="condition-list">
                {result.conditions.map((condition: any, idx: number) => {
                  const sourceUrl = condition.source?.url;
                  return (
                    <ExternalCardLink
                      key={idx}
                      href={sourceUrl}
                      className="condition-card"
                      ariaLabel={`打开来源：${condition.policy_title || condition.topic || '政策条款'}`}
                    >
                      <div className="condition-head">
                        <strong>{TOPIC_LABELS[condition.topic] || condition.topic}</strong>
                      </div>
                      <p>{condition.text}</p>
                      <small className="muted">
                        {condition.policy_title} · 适用年份 {condition.applicable_year ?? '未标注'}
                        {condition.article_no ? ` · ${condition.article_no}` : ''}
                      </small>
                      {sourceUrl && (
                        <>
                          <small className="muted">
                            来源：{condition.source?.name || sourceUrl}
                          </small>
                          <span className="card-url-text">{sourceUrl}</span>
                        </>
                      )}
                    </ExternalCardLink>
                  );
                })}
              </div>
            </>
          )}
          {result.matched_policies && result.matched_policies.length > 0 && (
            <>
              <h3>命中政策条目</h3>
              <div className="knowledge-list">
                {result.matched_policies.map((item: any) => (
                  <ExternalCardLink
                    key={item.id}
                    href={item.source?.url}
                    className="knowledge-card"
                    ariaLabel={`打开来源：${item.title}`}
                  >
                    <div className="knowledge-head">
                      <h3>{item.title}</h3>
                    </div>
                    <div className="knowledge-meta">
                      <span>{item.college || '校级'}</span>
                      <span>适用年份：{item.applicable_year ?? '未标注'}</span>
                      <span>来源：{item.source?.name || item.source?.url || '未注明'}</span>
                    </div>
                    {item.source?.url && <span className="card-url-text">{item.source.url}</span>}
                    <p className="small">{item.summary}</p>
                  </ExternalCardLink>
                ))}
              </div>
            </>
          )}
          <CitationsList citations={citations} />
        </section>
      )}

      <section className="card">
        <h2>苏大政策咨询链接</h2>
        <div className="filters" style={{ marginBottom: 12 }}>
          <label className="field">
            <span>检索苏大政策链接</span>
            <input value={policyLinkQuery} onChange={(e) => setPolicyLinkQuery(e.target.value)} placeholder="标题、学院、来源…" aria-label="苏大政策链接关键词" />
          </label>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadPolicyLinks(policyLinkQuery)}>
            查询链接
          </button>
        </div>
        {policyLinks.length === 0 ? (
          <p className="muted small">暂无已收录的苏大政策咨询链接。</p>
        ) : (
          <div className="knowledge-list">
            {policyLinks.map((item: any) => (
              <ExternalCardLink
                key={item.id}
                href={item.source_url}
                className="knowledge-card"
                ariaLabel={`打开来源：${item.title}`}
              >
                <div className="knowledge-head">
                  <h3>{item.title}</h3>
                </div>
                <div className="knowledge-meta">
                  <span>{item.college || '苏州大学'}</span>
                  <span>适用年份：{item.applicable_year ?? '未标注'}</span>
                  <span>来源：{item.source_name || '未注明'}</span>
                </div>
                {item.summary && <p className="small">{item.summary}</p>}
                {item.source_url && <span className="card-url-text">{item.source_url}</span>}
              </ExternalCardLink>
            ))}
          </div>
        )}
      </section>

      <section className="card">
        <h2>苏大推免政策资料</h2>
        <div className="knowledge-list">
          {policies.map((item) => (
            <ExternalCardLink
              key={item.id}
              href={item.source.url}
              className="knowledge-card"
              ariaLabel={`打开来源：${item.title}`}
            >
              <div className="knowledge-head">
                <h3>{item.title}</h3>
              </div>
              <div className="knowledge-meta">
                <span>{item.data.scope === 'college' ? item.data.college : '学校级'}</span>
                <span>政策年份：{item.data.policy_year}</span>
                <span>适用年份：{item.applicable_year ?? '未标注'}</span>
                <span>来源：{item.source.name || item.source.url || '未注明'}</span>
              </div>
              {item.source.url && <span className="card-url-text">{item.source.url}</span>}
              <p className="small">{item.data.summary}</p>
            </ExternalCardLink>
          ))}
        </div>
      </section>
    </div>
  );
}
