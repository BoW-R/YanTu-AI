/* 导师套磁辅导页：选择导师与语言/语气/长度/重点生成可编辑邮件草稿，支持本地复制；
   页面无发送按钮，并展示写作提示、警告、引用公开成果与引用来源。 */
import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiFetch, ApiError, postJson } from '../api/client';
import type { Citation, Meta } from '../api/types';
import MarkdownView from '../components/MarkdownView';
import DegradedBanner, { CitationsList } from '../components/MetaViews';
import { formatLocalDateTime } from '../utils/time';

type MentorOption = {
  id: string;
  name: string;
  school?: string;
  college?: string | null;
  title?: string | null;
  profile_source?: string | null;
  research_interests?: string[];
};

/** 导师套磁辅导页面组件：读取 URL 中的 mentor_id，提交导师/语言/语气/长度/重点，
 * 展示可编辑邮件主题与正文、写作提示、警告、引用公开成果与引用来源；
 * 仅支持本地编辑与复制，系统不提供发送功能。
 */
export default function Email() {
  const [searchParams] = useSearchParams();
  const initialMentor = searchParams.get('mentor_id') || '';
  const initialMentorName = searchParams.get('mentor_name') || '';
  const initialMentorHomepage = searchParams.get('mentor_homepage') || '';
  const initialMentorCollege = searchParams.get('mentor_college') || '';
  const initialMentorSchool = searchParams.get('mentor_school') || '';
  const initialMentorResearch = searchParams.get('mentor_research') || '';
  const [mentorOptions, setMentorOptions] = useState<MentorOption[]>([]);
  const [mentorId, setMentorId] = useState(initialMentor);
  const [mentorName, setMentorName] = useState(initialMentorName);
  const [mentorHomepage, setMentorHomepage] = useState(initialMentorHomepage);
  const [mentorCollege, setMentorCollege] = useState(initialMentorCollege);
  const [mentorSchool, setMentorSchool] = useState(initialMentorSchool);
  const [mentorResearch, setMentorResearch] = useState(initialMentorResearch);
  const [language, setLanguage] = useState<'zh' | 'en'>('zh');
  const [tone, setTone] = useState<'formal' | 'natural' | 'concise'>('formal');
  const [length, setLength] = useState<'short' | 'medium' | 'long'>('medium');
  const [focus, setFocus] = useState('');
  const [customInstructions, setCustomInstructions] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [result, setResult] = useState<any | null>(null);
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [meta, setMeta] = useState<Meta | null>(null);
  const [citations, setCitations] = useState<Citation[]>([]);
  const [draftHistory, setDraftHistory] = useState<any[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  const loadDraftHistory = useCallback(async () => {
    setHistoryLoading(true);
    try {
      const res = await apiFetch<{ items?: any[] }>('/services/emails/history?limit=20');
      setDraftHistory(Array.isArray(res.items) ? res.items : []);
    } catch {
      // 历史记录加载失败不阻塞当前草稿生成与编辑。
    } finally {
      setHistoryLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadDraftHistory();
  }, [loadDraftHistory]);

  useEffect(() => {
    document.title = '导师套磁辅导 · 研途智策';
    // options 接口返回完整知识库导师精简选项（不分页），避免只加载默认前 20 条。
    apiFetch<{ items?: MentorOption[]; total?: number }>('/knowledge/mentors/options')
      .then((res) => {
        const rawItems = Array.isArray(res.items) ? res.items : [];
        const options: MentorOption[] = rawItems
          .map((raw: any) => {
            const data = raw?.data || {};
            return {
              id: String(raw?.id || data.id || ''),
              name: String(raw?.name || data.name || ''),
              school: raw?.school || data.school || '',
              college: raw?.college ?? data.college ?? '',
              title: raw?.title ?? data.title ?? '',
              profile_source: raw?.profile_source || data.profile_source || raw?.source?.url || '',
              research_interests: Array.isArray(raw?.research_interests)
                ? raw.research_interests
                : Array.isArray(data.research_interests)
                  ? data.research_interests
                  : [],
            };
          })
          .filter((item) => item.id && item.name);
        setMentorOptions(options);
        // 直接打开带 mentor_id 的套磁页时，用知识库公开信息补齐尚未传入的草稿参数。
        const selected = initialMentor ? options.find((item) => item.id === initialMentor) : undefined;
        if (selected) {
          setMentorName((prev) => prev || selected.name || '');
          setMentorHomepage((prev) => prev || selected.profile_source || '');
          setMentorCollege((prev) => prev || selected.college || '');
          setMentorSchool((prev) => prev || selected.school || '');
          setMentorResearch((prev) => prev || (selected.research_interests || []).join('，'));
        }
      })
      .catch(() => undefined);
  }, [initialMentor]);

  const draft = async () => {
    setLoading(true);
    setError('');
    setMessage('');
    try {
      const researchList = mentorResearch.split(/[,，、;；]/).map((s) => s.trim()).filter(Boolean);
      const res = await postJson<any>('/services/emails/draft', {
        mentor_id: mentorId || null,
        mentor_name: mentorName.trim() || null,
        mentor_homepage: mentorHomepage.trim() || null,
        mentor_college: mentorCollege.trim() || null,
        mentor_research_interests: researchList.length ? researchList : null,
        school: mentorSchool.trim() || null,
        language,
        tone,
        length,
        focus: focus.trim() || null,
        custom_instructions: customInstructions.trim() || null,
      });
      setResult(res);
      setSubject(res.subject || '');
      setBody(res.body || '');
      setMeta(res.meta);
      setCitations(res.citations || []);
      void loadDraftHistory();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '生成草稿失败');
    } finally {
      setLoading(false);
    }
  };

  /** 将当前可编辑草稿复制到系统剪贴板（仅本地操作，不调用任何发送接口）。 */
  const copyDraft = async () => {
    try {
      await navigator.clipboard.writeText(`主题：${subject}\n\n${body}`);
      setMessage('已复制邮件主题与正文到剪贴板（仅本地复制，未发送）。');
    } catch {
      setMessage('当前浏览器不支持剪贴板复制，请手动选择文本复制。');
    }
  };

  const loadHistoryDraft = (draft: any) => {
    setResult(draft);
    setSubject(draft.subject || '');
    setBody(draft.body || '');
    setMeta(draft.meta || null);
    setCitations(draft.citations || []);
    setError('');
    setMessage('已载入历史套磁草稿，可继续编辑或复制。');
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>导师套磁辅导</h1>
          <p className="muted">只根据你的真实档案经历与导师公开研究方向生成中英文邮件草稿；系统不提供发送功能。</p>
        </div>
      </div>

      {/* 明确提示仅生成草稿，不提供发送能力 */}
      <div className="alert alert-info">
        <strong>仅生成草稿，不自动发送。</strong>请核对导师信息、引用论文与个人经历后再手动发送；档案未填写科研经历时会在下方给出提醒。
      </div>

      <div className="card form-section">
        <h2>草稿参数</h2>
        <div className="form-grid">
          <label className="field">
            <span>从知识库选择导师（可选）</span>
            <select
              value={mentorId}
              onChange={(e) => {
                const nextId = e.target.value;
                setMentorId(nextId);
                const selected = mentorOptions.find((item) => item.id === nextId);
                if (selected) {
                  setMentorName(selected.name || '');
                  setMentorHomepage(selected.profile_source || '');
                  setMentorCollege(selected.college || '');
                  setMentorSchool(selected.school || '');
                  setMentorResearch((selected.research_interests || []).join('，'));
                }
              }}
            >
              <option value="">暂不指定导师 / 手动填写下方信息</option>
              {mentorOptions.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {item.school || '学校未填写'} {item.college || ''}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>导师姓名</span>
            <input value={mentorName} onChange={(e) => setMentorName(e.target.value)} placeholder="例如：李宇峰" maxLength={64} />
          </label>
          <label className="field">
            <span>导师主页链接</span>
            <input value={mentorHomepage} onChange={(e) => setMentorHomepage(e.target.value)} placeholder="https://..." maxLength={500} />
          </label>
          <label className="field">
            <span>导师学院</span>
            <input value={mentorCollege} onChange={(e) => setMentorCollege(e.target.value)} placeholder="例如：人工智能学院" maxLength={128} />
          </label>
          <label className="field">
            <span>导师院校</span>
            <input value={mentorSchool} onChange={(e) => setMentorSchool(e.target.value)} placeholder="例如：南京大学" maxLength={128} />
          </label>
          <label className="field field-wide">
            <span>导师研究方向（逗号分隔）</span>
            <input value={mentorResearch} onChange={(e) => setMentorResearch(e.target.value)} placeholder="例如：机器学习，强化学习" />
          </label>
          <label className="field">
            <span>语言</span>
            <select value={language} onChange={(e) => setLanguage(e.target.value as 'zh' | 'en')}>
              <option value="zh">中文</option>
              <option value="en">English</option>
            </select>
          </label>
          <label className="field">
            <span>语气</span>
            <select value={tone} onChange={(e) => setTone(e.target.value as 'formal' | 'natural' | 'concise')}>
              <option value="formal">正式礼貌</option>
              <option value="natural">自然真诚</option>
              <option value="concise">简洁</option>
            </select>
          </label>
          <label className="field">
            <span>长度</span>
            <select value={length} onChange={(e) => setLength(e.target.value as 'short' | 'medium' | 'long')}>
              <option value="short">简短</option>
              <option value="medium">适中</option>
              <option value="long">详细</option>
            </select>
          </label>
          <label className="field field-wide">
            <span>希望突出的重点（可选）</span>
            <input value={focus} onChange={(e) => setFocus(e.target.value)} placeholder="例如：突出机器学习课程项目经历" />
          </label>
          <label className="field field-wide">
            <span>其他修改要求（可选）</span>
            <textarea rows={2} value={customInstructions} onChange={(e) => setCustomInstructions(e.target.value)} placeholder="例如：希望询问是否有本科实习机会" />
          </label>
        </div>
        <button className="btn btn-primary" onClick={draft} disabled={loading}>
          {loading ? '生成中…' : '生成套磁邮件草稿'}
        </button>
      </div>

      {(error || meta || message) && (
        <div className="banner-stack">
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {meta && <DegradedBanner meta={meta} />}
          {message && <div className="alert alert-success">{message}</div>}
        </div>
      )}

      {result && (
        <section className="card result-card">
          <h2>邮件草稿</h2>
          {result.warnings?.length > 0 && (
            <div className="alert alert-warning">
              <strong>注意事项与提醒</strong>
              <ul className="small-list">
                {result.warnings.map((warning: string, idx: number) => <li key={idx}>{warning}</li>)}
              </ul>
            </div>
          )}
          <label className="field">
            <span>邮件主题（可编辑）</span>
            <input value={subject} onChange={(e) => setSubject(e.target.value)} />
          </label>
          <label className="field">
            <span>邮件正文（可编辑草稿，系统不会发送）</span>
            <textarea rows={16} value={body} onChange={(e) => setBody(e.target.value)} />
          </label>
          <div className="card-actions">
            <button className="btn btn-secondary" onClick={copyDraft}>复制草稿</button>
            <span className="muted small">仅本地编辑与复制。</span>
          </div>
          {result.cited_mentor_publications?.length > 0 && (
            <>
              <h3>引用的导师公开成果</h3>
              <ul className="small-list">
                {result.cited_mentor_publications.map((pub: any, idx: number) => (
                  <li key={idx}>{pub.title}（{pub.venue || '未注明'}，{pub.year || '未注明'}）</li>
                ))}
              </ul>
            </>
          )}
          <h3>写作提示</h3>
          <ul className="small-list">
            {(result.tips || []).map((tip: string, idx: number) => <li key={idx}>{tip}</li>)}
          </ul>
          {result.mentor && (
            <div className="knowledge-meta">
              <span>目标导师：{result.mentor.name || '未指定'} {result.mentor.school || ''} {result.mentor.college || ''}</span>
              <span>公开联系方式：{result.mentor.public_contact || '暂无公开信息'}</span>
              <span>导师主页：{result.mentor.homepage || result.mentor.profile_source || '未填写'}</span>
              <span>{result.mentor.profile_fetched ? '知识库信息不足，已尝试读取导师公开主页' : result.mentor.record_origin === 'user_input' ? '导师信息由你手动填写，未写入知识库' : '导师信息来自知识库'}</span>
            </div>
          )}
          {result.narrative && (
            <details className="citation-details">
              <summary>生成说明</summary>
              <MarkdownView content={result.narrative} />
            </details>
          )}
          <CitationsList citations={citations} />
        </section>
      )}

      <section className="card form-section">
        <div className="form-section-head">
          <div>
            <h2>历史草稿</h2>
            <p className="muted small">每次生成的套磁草稿都会保留在这里，可随时重新载入编辑。</p>
          </div>
          <button className="btn btn-secondary btn-sm" onClick={() => void loadDraftHistory()} disabled={historyLoading}>
            {historyLoading ? '刷新中…' : '刷新历史'}
          </button>
        </div>
        {draftHistory.length === 0 ? (
          <p className="muted small">暂无历史草稿，生成后会保留在这里。</p>
        ) : (
          <div className="draft-history-list">
            {draftHistory.map((item) => (
              <article className="draft-history-item" key={item.id}>
                <div className="draft-history-head">
                  <strong>{item.subject || '未命名邮件草稿'}</strong>
                  <span className="muted small">{item.created_at ? formatLocalDateTime(item.created_at, { seconds: false }) : ''}</span>
                </div>
                <div className="draft-history-meta muted small">
                  {item.mentor?.name ? `目标导师：${item.mentor.name}${item.mentor.school ? ` · ${item.mentor.school}` : ''}` : '未指定导师'}
                  {' · '}{item.language === 'en' ? 'English' : '中文'}
                </div>
                <p className="draft-history-preview small">{String(item.body || '').slice(0, 140)}</p>
                <button className="btn btn-secondary btn-sm" onClick={() => loadHistoryDraft(item)}>
                  载入草稿
                </button>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
