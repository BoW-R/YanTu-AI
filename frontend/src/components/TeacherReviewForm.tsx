/* 学生新增导师评价表单：顶部内联新增与导师卡片弹窗共用同一套字段、校验与提交逻辑。
   顶部新增会先匹配已收录导师，匹配成功时提交 mentor_id 追加为该导师的下一条风评；未匹配则独立展示。 */
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { apiFetch, ApiError, postJson } from '../api/client';
import { isRealMentorTitle } from '../utils/mentor';

export interface TeacherReviewIdentity {
  mentorId: string;
  name: string;
  school: string;
  college?: string | null;
  title?: string | null;
}

export interface TeacherReviewInitialValues {
  school?: string;
  college?: string;
  teacher?: string;
  teacherTitle?: string;
  direction?: string;
  publicContact?: string;
  profileSource?: string;
  summary?: string;
  lab?: string;
  recruitmentInfo?: string;
  recentPublications?: string;
  applicableYear?: string;
  tags?: string;
  reputation?: string;
}

export interface TeacherReviewSubmittedPayload {
  school: string;
  college: string;
  teacher: string;
  teacher_title?: string;
  reputation: string;
}

export interface TeacherReviewSubmitResult {
  item?: { id?: string; [key: string]: unknown } | null;
  message?: string;
  mentor_id?: string | null;
  match_status?: string;
  review_no?: number | null;
  matched_mentor?: { name?: string; [key: string]: unknown } | null;
  mentor_created?: boolean;
  merged_duplicate?: boolean;
  submitted?: TeacherReviewSubmittedPayload;
}

interface Props {
  variant?: 'inline' | 'dialog';
  identity?: TeacherReviewIdentity;
  initial?: TeacherReviewInitialValues;
  onSubmitted: (message: string, result?: TeacherReviewSubmitResult) => void;
  onCancel?: () => void;
}

interface MatchCandidate {
  mentor_id: string;
  name: string;
  school: string;
  college?: string | null;
  title?: string | null;
  review_count?: number;
}

interface MatchResult {
  status: 'matched' | 'ambiguous' | 'unmatched' | 'unmatched_non_person';
  mentor?: MatchCandidate | null;
  candidates?: MatchCandidate[];
  same_name_candidates?: MatchCandidate[];
  next_review_no?: number;
  review_count_for_mentor?: number;
}

/** 导师评价提交表单：`variant='inline'` 为顶部完整表单，`variant='dialog'` 为导师卡片弹窗简化表单。 */
export default function TeacherReviewForm({ variant = 'inline', identity, initial, onSubmitted, onCancel }: Props) {
  const isDialog = variant === 'dialog';
  const [school, setSchool] = useState(initial?.school ?? '');
  const [college, setCollege] = useState(initial?.college ?? '');
  const [teacher, setTeacher] = useState(initial?.teacher ?? '');
  const initialTitle = initial?.teacherTitle
    && isRealMentorTitle(initial.teacherTitle, initial.school ?? identity?.school, initial.teacher ?? identity?.name)
    ? initial.teacherTitle
    : '';
  const [teacherTitle, setTeacherTitle] = useState(initialTitle);
  const [direction, setDirection] = useState(initial?.direction ?? '');
  const [publicContact, setPublicContact] = useState(initial?.publicContact ?? '');
  const [profileSource, setProfileSource] = useState(initial?.profileSource ?? '');
  const [summary, setSummary] = useState(initial?.summary ?? '');
  const [lab, setLab] = useState(initial?.lab ?? '');
  const [recruitmentInfo, setRecruitmentInfo] = useState(initial?.recruitmentInfo ?? '');
  const [recentPublications, setRecentPublications] = useState(initial?.recentPublications ?? '');
  const [applicableYear, setApplicableYear] = useState(initial?.applicableYear ?? '');
  const [tags, setTags] = useState(initial?.tags ?? '');
  const [reputation, setReputation] = useState(initial?.reputation ?? '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [matchState, setMatchState] = useState<'idle' | 'loading' | 'done'>('idle');
  const [matchResult, setMatchResult] = useState<MatchResult | null>(null);
  const [selectedMentorId, setSelectedMentorId] = useState('');
  const abortRef = useRef<AbortController | null>(null);

  // 顶部新增评价：填写学校 + 导师姓名后（防抖 350ms）自动匹配已收录导师
  useEffect(() => {
    if (isDialog) return undefined;
    if (!school.trim() || !teacher.trim()) {
      setMatchState('idle');
      setMatchResult(null);
      setSelectedMentorId('');
      return undefined;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    setMatchState('loading');
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ school: school.trim(), name: teacher.trim() });
      if (college.trim()) params.set('college', college.trim());
      apiFetch<MatchResult>(`/knowledge/mentors/match?${params.toString()}`, { signal: controller.signal })
        .then((res) => {
          if (controller.signal.aborted) return;
          if (res && typeof res.status === 'string') {
            setMatchResult(res);
            setSelectedMentorId(res.status === 'matched' && res.mentor?.mentor_id ? res.mentor.mentor_id : '');
          } else {
            setMatchResult(null);
            setSelectedMentorId('');
          }
        })
        .catch(() => {
          if (controller.signal.aborted) return;
          setMatchResult(null);
          setSelectedMentorId('');
        })
        .finally(() => {
          if (!controller.signal.aborted) setMatchState('done');
        });
    }, 350);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isDialog, school, college, teacher]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    const finalSchool = isDialog ? identity?.school || '' : school.trim();
    const finalTeacher = isDialog ? identity?.name || '' : teacher.trim();
    const finalCollege = isDialog ? identity?.college || '' : college.trim();
    if (!finalSchool) {
      setError('请填写学校');
      return;
    }
    if (!finalTeacher) {
      setError('请填写导师姓名');
      return;
    }
    if (!reputation.trim()) {
      setError('请填写导师风评');
      return;
    }
    if (profileSource.trim() && !/^https?:\/\/\S+$/i.test(profileSource.trim())) {
      setError('个人主页需为 http/https 开头的公开链接');
      return;
    }
    if (applicableYear.trim()) {
      const year = Number(applicableYear.trim());
      if (!Number.isInteger(year) || year < 2000 || year > 2100) {
        setError('适用年份需为 2000-2100 的整数');
        return;
      }
    }
    const publicationLines = recentPublications
      .split(/\r?\n/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (publicationLines.length > 20) {
      setError('代表成果最多填写 20 项');
      return;
    }
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        school: finalSchool,
        college: finalCollege,
        teacher: finalTeacher,
        teacher_title: teacherTitle.trim(),
        direction: direction.trim(),
        public_contact: publicContact.trim(),
        profile_source: profileSource.trim(),
        summary: summary.trim(),
        lab: lab.trim(),
        recruitment_info: recruitmentInfo.trim(),
        recent_publications: publicationLines,
        tags: tags.split(/[,，、;；]/).map((item) => item.trim()).filter(Boolean),
        reputation: reputation.trim(),
      };
      if (applicableYear.trim()) body.applicable_year = Number(applicableYear.trim());
      const mentorId = isDialog ? identity?.mentorId || '' : selectedMentorId;
      if (mentorId) body.mentor_id = mentorId;
      const res = await postJson<TeacherReviewSubmitResult>('/knowledge/reviews', body);
      if (!isDialog) {
        setSchool('');
        setCollege('');
        setTeacher('');
        setTeacherTitle('');
        setDirection('');
        setPublicContact('');
        setProfileSource('');
        setSummary('');
        setLab('');
        setRecruitmentInfo('');
        setRecentPublications('');
        setApplicableYear('');
        setTags('');
        setReputation('');
        setMatchResult(null);
        setSelectedMentorId('');
        setMatchState('idle');
      }
      const message = res.message || '导师评价已提交并公开展示，感谢分享。';
      onSubmitted(message, {
        ...res,
        submitted: {
          school: finalSchool,
          college: finalCollege,
          teacher: finalTeacher,
          teacher_title: teacherTitle.trim(),
          reputation: reputation.trim(),
        },
      });
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setError('请先登录后提交导师评价');
      } else {
        setError(err instanceof ApiError ? err.message : '导师评价提交失败，请稍后重试');
      }
    } finally {
      setBusy(false);
    }
  };

  const matchedMentor = matchResult?.status === 'matched' ? matchResult.mentor : null;
  const ambiguousCandidates = matchResult?.status === 'ambiguous' ? matchResult.candidates || [] : [];
  const reviewedMentor = matchResult?.status === 'matched' && matchedMentor
    ? matchedMentor
    : ambiguousCandidates.find((candidate) => candidate.mentor_id === selectedMentorId) || null;
  const nextReviewNo = matchResult?.next_review_no
    ?? ((reviewedMentor?.review_count ?? 0) + 1);

  const extraMentorFields = (
    <>
      <label className="field">
        <span>职称 / 人才帽子</span>
        <input value={teacherTitle} onChange={(e) => setTeacherTitle(e.target.value)} placeholder="例如 教授、博导、院士" maxLength={64} />
      </label>
      <label className="field">
        <span>研究方向</span>
        <input value={direction} onChange={(e) => setDirection(e.target.value)} placeholder="例如 机器学习、计算机视觉" maxLength={512} />
      </label>
      <label className="field">
        <span>公开联系方式</span>
        <input value={publicContact} onChange={(e) => setPublicContact(e.target.value)} placeholder="例如 teacher@example.edu.cn" maxLength={256} />
      </label>
      <label className="field">
        <span>个人主页链接</span>
        <input value={profileSource} onChange={(e) => setProfileSource(e.target.value)} placeholder="https://..." maxLength={512} />
      </label>
      <label className="field field-wide">
        <span>导师简介 / 摘要</span>
        <textarea value={summary} onChange={(e) => setSummary(e.target.value)} rows={3} placeholder="概括导师的研究方向、团队和指导风格" maxLength={500} />
      </label>
      <label className="field">
        <span>实验室 / 课题组</span>
        <input value={lab} onChange={(e) => setLab(e.target.value)} placeholder="例如 LAMDA 组 / 重点实验室" maxLength={200} />
      </label>
      <label className="field">
        <span>适用年份</span>
        <input type="number" min={2000} max={2100} value={applicableYear} onChange={(e) => setApplicableYear(e.target.value)} placeholder="例如 2026" />
      </label>
      <label className="field field-wide">
        <span>代表成果（每行一条）</span>
        <textarea value={recentPublications} onChange={(e) => setRecentPublications(e.target.value)} rows={3} placeholder="每行填写一项代表论文或成果" maxLength={2000} />
      </label>
      <label className="field field-wide">
        <span>招生 / 联系说明</span>
        <textarea value={recruitmentInfo} onChange={(e) => setRecruitmentInfo(e.target.value)} rows={2} placeholder="例如招生方向、联系要求、导师主页说明" maxLength={1000} />
      </label>
      <label className="field field-wide">
        <span>标签（逗号分隔，可选）</span>
        <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="例如 人工智能、强化学习、机器人" maxLength={512} />
      </label>
    </>
  );

  return (
    <form
      className={`${isDialog ? 'form-stack' : 'card form-stack teacher-review-form'}`}
      onSubmit={submit}
      aria-label={isDialog ? '补充导师评价表单' : '学生新增导师评价表单'}
    >
      {!isDialog && (
        <div className="section-head">
          <div>
            <h2>我也想补充导师评价</h2>
            <p className="muted small">登录学生可以直接新增评价；提交时会先匹配已收录导师，匹配成功将追加为该导师的新风评。</p>
          </div>
        </div>
      )}
      {isDialog && identity && (
        <div className="review-dialog-identity">
          <p className="muted small">
            {[
              identity.school,
              identity.college,
              identity.name,
              isRealMentorTitle(identity.title, identity.school, identity.name) ? identity.title : '',
            ].filter(Boolean).join(' · ')}
          </p>
        </div>
      )}
      {!isDialog && (
        <div className="form-grid">
          <label className="field">
            <span>学校 *</span>
            <input value={school} onChange={(e) => setSchool(e.target.value)} placeholder="例如 清华大学" maxLength={128} required />
          </label>
          <label className="field">
            <span>学院/院系</span>
            <input value={college} onChange={(e) => setCollege(e.target.value)} placeholder="例如 计算机系" maxLength={128} />
          </label>
          <label className="field">
            <span>导师姓名 *</span>
            <input value={teacher} onChange={(e) => setTeacher(e.target.value)} placeholder="例如 张老师" maxLength={128} required />
          </label>
          {extraMentorFields}
        </div>
      )}
      {isDialog && (
        <div className="form-grid">
          {extraMentorFields}
        </div>
      )}
      <label className="field">
        <span>风评 *</span>
        <textarea
          rows={3}
          value={reputation}
          onChange={(e) => setReputation(e.target.value)}
          placeholder="例如 回复及时，指导细致；招生要求等"
          maxLength={10000}
          required
        />
      </label>
      {!isDialog && matchState !== 'idle' && (
        <div className="alert alert-info teacher-review-match" role="status">
          {matchState === 'loading' && <span>正在匹配已收录导师…</span>}
          {matchState === 'done' && matchResult && (
            <>
              {matchResult.status === 'matched' && matchedMentor && (
                <span>
                  已匹配现有导师：{matchedMentor.name}（
                  {[matchedMentor.school, matchedMentor.college, matchedMentor.title].filter(Boolean).join(' · ')}）；
                  提交后将新增为风评{nextReviewNo}
                </span>
              )}
              {matchResult.status === 'ambiguous' && (
                <div className="teacher-review-candidates">
                  <span>找到多位同名导师，请选择要补充评价的导师：</span>
                  <div className="inline-actions">
                    {ambiguousCandidates.map((candidate) => (
                      <button
                        key={candidate.mentor_id}
                        type="button"
                        className={`btn btn-sm ${selectedMentorId === candidate.mentor_id ? 'btn-primary' : 'btn-ghost'}`}
                        aria-pressed={selectedMentorId === candidate.mentor_id}
                        onClick={() => setSelectedMentorId(candidate.mentor_id)}
                      >
                        {candidate.name} · {candidate.school} · {candidate.college || '学院未填'}
                      </button>
                    ))}
                  </div>
                  {selectedMentorId && reviewedMentor && (
                    <span>已选择：{reviewedMentor.name}（{reviewedMentor.school} · {reviewedMentor.college || '学院未填'}）；提交后将新增为风评{(reviewedMentor.review_count || 0) + 1}</span>
                  )}
                </div>
              )}
              {matchResult.status === 'unmatched' && (matchResult as any).will_auto_create && (
                <span>未匹配到现有导师；提交后将自动收录该导师并展示评价。</span>
              )}
              {matchResult.status === 'unmatched' && !(matchResult as any).will_auto_create && (
                <span>未匹配到现有导师；提交后将进入未匹配评价区，管理员可后续归并。</span>
              )}
              {matchResult.status === 'unmatched_non_person' && (
                <span>未匹配到现有导师；团队/方向类名称不会自动建导师，提交后将作为未匹配评价展示，管理员可后续归并。</span>
              )}
            </>
          )}
          {matchState === 'done' && !matchResult && <span>暂无法确认匹配结果，提交时服务端会再次匹配。</span>}
        </div>
      )}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      <div className="inline-actions">
        <button className="btn btn-primary" type="submit" disabled={busy}>
          {busy ? '提交中…' : isDialog ? '提交评价' : '提交导师评价'}
        </button>
        {isDialog && onCancel && (
          <button className="btn btn-ghost" type="button" onClick={onCancel} disabled={busy}>
            取消
          </button>
        )}
      </div>
    </form>
  );
}
