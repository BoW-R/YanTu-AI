/* 保研定位投稿表单：按学校/排名/获奖/科研/意向五分区收集背景信息，各分区其他信息可按需新增与删除；
   字段与目标站点投稿页保持一致，不包含本平台附加信息。
   不采集 Hash/Cookie 或只读字段，不写入浏览器存储、URL 或日志；提交失败保留内存表单内容。 */
import { useRef, useState, type FormEvent } from 'react';
import { ApiError } from '../api/client';
import type {
  VoteExploreMeta,
  VoteOtherInfoEntry,
  VoteOtherInfoSectionKey,
  VoteResearchInput,
  VoteSectionOtherInfo,
  VoteSubmissionCreatePayload,
  VoteSubmissionCreateResponse,
  VoteSubmissionOptions,
} from '../api/voteExploreTypes';

interface VoteSubmissionFormProps {
  meta: VoteExploreMeta;
  authenticated: boolean;
  onSubmit: (payload: VoteSubmissionCreatePayload) => Promise<VoteSubmissionCreateResponse>;
}

interface AwardRow {
  category: string;
  name: string;
  scope: string;
  rank: string;
}

interface OtherInfoSectionConfig {
  key: VoteOtherInfoSectionKey;
  label: string;
  placeholder: string;
}

const SESSION_ERROR_CODES = new Set(['vote_session_required', 'vote_session_expired', 'vote_hash_invalid']);

const DEFAULT_SUBMISSION_OPTIONS: VoteSubmissionOptions = {
  schoolTier: ['清北', '华五', 'C9', '中九', '末九', '211', '双非', '四非'],
  englishType: ['无', '六级', '雅思', '托福'],
  awardCategory: ['XCPC', 'RM/RC/CTF', '其他'],
  awardScope: ['国际', '国家', '省级'],
  awardRank: ['一等奖', '二等奖', '三等奖'],
  conferenceTier: ['顶会', 'CCF-A', 'CCF-B', 'CCF-C', 'CCF-None'],
  researchResult: ['Poster', 'Spotlight', 'Oral', 'BestPaperCandidate', 'BestPaper', '在投'],
  authorPosition: ['独一', '学生一作', '共一', '二作', '三作及以后'],
  targetTier: ['清北', '华五', 'C9', '中九', '末九', '211', '双非', '四非'],
  targetAdvisor: ['任意', '羊导', '好导'],
  targetDegree: ['随意', '硕士', '直博'],
};

const MAX_OTHER_INFO_PER_SECTION = 20;
const MAX_OTHER_INFO_TOTAL = 50;
const OTHER_INFO_LIMIT_ERROR = '每个分区最多添加 20 条其他信息，总计不超过 50 条';

const OTHER_INFO_SECTIONS: OtherInfoSectionConfig[] = [
  { key: 'school', label: '学校', placeholder: '关于学校的补充说明' },
  { key: 'rank', label: '排名', placeholder: '关于排名的补充说明' },
  { key: 'awards', label: '获奖', placeholder: '关于获奖的补充说明' },
  { key: 'research', label: '科研', placeholder: '关于科研的补充说明' },
  { key: 'intention', label: '意向', placeholder: '关于意向的补充说明' },
];

const EMPTY_AWARD = (): AwardRow => ({ category: '', name: '', scope: '', rank: '' });
const EMPTY_RESEARCH = (): VoteResearchInput => ({
  conferenceName: '',
  conferenceTier: '',
  result: '',
  authorPosition: '',
  direction: '',
  title: '',
  description: '',
});
const EMPTY_OTHER_ENTRY = (): VoteOtherInfoEntry => ({ label: '', content: '' });

function createInitialSectionOtherInfo(): Record<VoteOtherInfoSectionKey, VoteOtherInfoEntry[]> {
  return {
    school: [EMPTY_OTHER_ENTRY()],
    rank: [EMPTY_OTHER_ENTRY()],
    awards: [EMPTY_OTHER_ENTRY()],
    research: [EMPTY_OTHER_ENTRY()],
    intention: [EMPTY_OTHER_ENTRY()],
  };
}

function makeRequestId(): string {
  const random = Math.random().toString(36).slice(2, 10);
  return `req_${Date.now().toString(36)}_${random}`.slice(0, 64);
}

function parseRequiredPositiveInt(raw: string): number | null {
  const text = raw.trim();
  if (!/^\d+$/.test(text)) return null;
  const value = Number(text);
  if (!Number.isSafeInteger(value) || value < 1 || value > 1_000_000) return null;
  return value;
}

function hasIllegalControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.charCodeAt(0);
    if ((code < 32 && ch !== '\n' && ch !== '\t') || code === 127) return true;
  }
  return false;
}

/** 投稿表单：收集结构化定位信息并在前端执行与服务端一致的必填/范围提示。 */
export default function VoteSubmissionForm({
  meta,
  authenticated,
  onSubmit,
}: VoteSubmissionFormProps) {
  const [schoolTier, setSchoolTier] = useState('');
  const [schoolName, setSchoolName] = useState('');
  const [englishType, setEnglishType] = useState('');
  const [rank, setRank] = useState('');
  const [totalStudents, setTotalStudents] = useState('');
  const [targetTier, setTargetTier] = useState('');
  const [targetName, setTargetName] = useState('');
  const [targetDirection, setTargetDirection] = useState('任意');
  const [targetAdvisor, setTargetAdvisor] = useState('');
  const [targetDegree, setTargetDegree] = useState('随意');
  const [sectionOtherInfo, setSectionOtherInfo] = useState<
    Record<VoteOtherInfoSectionKey, VoteOtherInfoEntry[]>
  >(createInitialSectionOtherInfo);
  const [awards, setAwards] = useState<AwardRow[]>([]);
  const [research, setResearch] = useState<VoteResearchInput[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const requestRef = useRef<{ signature: string; id: string } | null>(null);

  const totalOtherEntries = OTHER_INFO_SECTIONS.reduce(
    (sum, section) => sum + sectionOtherInfo[section.key].length,
    0,
  );

  const resetForm = () => {
    setSchoolTier('');
    setSchoolName('');
    setEnglishType('');
    setRank('');
    setTotalStudents('');
    setTargetTier('');
    setTargetName('');
    setTargetDirection('任意');
    setTargetAdvisor('');
    setTargetDegree('随意');
    setSectionOtherInfo(createInitialSectionOtherInfo());
    setAwards([]);
    setResearch([]);
    requestRef.current = null;
  };

  const updateOtherEntry = (
    section: VoteOtherInfoSectionKey,
    index: number,
    field: keyof VoteOtherInfoEntry,
    value: string,
  ) => {
    setSectionOtherInfo((prev) => ({
      ...prev,
      [section]: prev[section].map((entry, entryIndex) =>
        entryIndex === index ? { ...entry, [field]: value } : entry,
      ),
    }));
  };

  const addOtherEntry = (section: VoteOtherInfoSectionKey) => {
    setSectionOtherInfo((prev) => {
      const currentTotal = OTHER_INFO_SECTIONS.reduce(
        (sum, item) => sum + prev[item.key].length,
        0,
      );
      if (prev[section].length >= MAX_OTHER_INFO_PER_SECTION || currentTotal >= MAX_OTHER_INFO_TOTAL) {
        return prev;
      }
      return { ...prev, [section]: [...prev[section], EMPTY_OTHER_ENTRY()] };
    });
  };

  const removeOtherEntry = (section: VoteOtherInfoSectionKey, index: number) => {
    setSectionOtherInfo((prev) => ({
      ...prev,
      [section]: prev[section].filter((_entry, entryIndex) => entryIndex !== index),
    }));
  };

  const buildPayload = (): VoteSubmissionCreatePayload | null => {
    const cleanedSchoolTier = schoolTier.trim();
    if (!cleanedSchoolTier) {
      setError('请选择学校分区');
      return null;
    }
    const parsedRank = parseRequiredPositiveInt(rank);
    const parsedTotal = parseRequiredPositiveInt(totalStudents);
    if (parsedRank === null || parsedTotal === null) {
      setError('排名与总人数需为 1 到 1000000 的整数');
      return null;
    }
    if (parsedRank > parsedTotal) {
      setError('排名不能大于总人数');
      return null;
    }
    const cleanedTargetTier = targetTier.trim();
    if (!cleanedTargetTier) {
      setError('请选择目标级别');
      return null;
    }
    const cleanedTargetAdvisor = targetAdvisor.trim();
    if (!cleanedTargetAdvisor) {
      setError('请选择老师');
      return null;
    }
    const normalizedSectionOtherInfo: VoteSectionOtherInfo = {
      school: [],
      rank: [],
      awards: [],
      research: [],
      intention: [],
    };
    if (
      totalOtherEntries > MAX_OTHER_INFO_TOTAL ||
      OTHER_INFO_SECTIONS.some(
        (section) => sectionOtherInfo[section.key].length > MAX_OTHER_INFO_PER_SECTION,
      )
    ) {
      setError(OTHER_INFO_LIMIT_ERROR);
      return null;
    }
    for (const section of OTHER_INFO_SECTIONS) {
      const entries: VoteOtherInfoEntry[] = [];
      for (const entry of sectionOtherInfo[section.key]) {
        const label = entry.label.trim();
        const content = entry.content.trim();
        if (!label && !content) continue;
        if (hasIllegalControlChars(label) || hasIllegalControlChars(content)) {
          setError('字段填写过长或包含非法字符');
          return null;
        }
        if (label.length > 100 || content.length > 2000) {
          setError('字段填写过长或包含非法字符');
          return null;
        }
        if (!content) {
          setError('请填写其他信息内容');
          return null;
        }
        entries.push({ label, content });
      }
      normalizedSectionOtherInfo[section.key] = entries;
    }

    if (awards.length > 100) {
      setError('奖项每行需填写名称且不超过 100 条');
      return null;
    }
    for (const award of awards) {
      if (!award.name.trim()) {
        setError('奖项每行需填写名称且不超过 100 条');
        return null;
      }
    }
    if (research.length > 100) {
      setError('科研经历每行至少填写会议、题目或方向之一且不超过 100 条');
      return null;
    }
    for (const entry of research) {
      if (!entry.conferenceName.trim() && !entry.title.trim() && !entry.direction.trim()) {
        setError('科研经历每行至少填写会议、题目或方向之一且不超过 100 条');
        return null;
      }
    }

    return {
      schoolTier: cleanedSchoolTier,
      schoolName: schoolName.trim(),
      englishType: englishType.trim(),
      rank: parsedRank,
      totalStudents: parsedTotal,
      awards: awards.map((award) => ({
        category: award.category.trim(),
        name: award.name.trim(),
        scope: award.scope.trim(),
        rank: award.rank.trim(),
      })),
      research: research.map((entry) => ({
        conferenceName: entry.conferenceName.trim(),
        conferenceTier: entry.conferenceTier.trim(),
        result: entry.result.trim(),
        authorPosition: entry.authorPosition.trim(),
        direction: entry.direction.trim(),
        title: entry.title.trim(),
        description: entry.description.trim(),
      })),
      sectionOtherInfo: normalizedSectionOtherInfo,
      targetSchool: {
        tier: cleanedTargetTier,
        name: targetName.trim(),
        direction: targetDirection.trim() || '任意',
        advisor: cleanedTargetAdvisor,
        degree: targetDegree.trim() || '随意',
      },
    };
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (submitting) return;
    setError('');
    if (!authenticated) {
      setError('请先登录站点账号后再提交投稿。');
      return;
    }
    const payload = buildPayload();
    if (!payload) return;
    const signature = JSON.stringify(payload);
    if (!requestRef.current || requestRef.current.signature !== signature) {
      requestRef.current = { signature, id: makeRequestId() };
    }
    const requestPayload: VoteSubmissionCreatePayload = {
      ...payload,
      client_request_id: requestRef.current.id,
    };
    setSubmitting(true);
    try {
      await onSubmit(requestPayload);
      resetForm();
    } catch (err) {
      if (err instanceof ApiError && SESSION_ERROR_CODES.has(err.code || '')) {
        setError('站点账号会话已失效，请先在上方重新登录站点账号后再提交，已填写内容已保留。');
      } else {
        setError(err instanceof ApiError ? err.message : '投稿提交失败，请稍后重试');
      }
    } finally {
      setSubmitting(false);
    }
  };

  const submissionOptions: VoteSubmissionOptions = {
    ...DEFAULT_SUBMISSION_OPTIONS,
    ...(meta.submission_options || {}),
  };
  const {
    schoolTier: schoolTierOptions,
    englishType: englishTypeOptions,
    awardCategory: awardCategoryOptions,
    awardScope: awardScopeOptions,
    awardRank: awardRankOptions,
    conferenceTier: conferenceTierOptions,
    researchResult: researchResultOptions,
    authorPosition: authorPositionOptions,
    targetTier: targetTierOptions,
    targetAdvisor: targetAdvisorOptions,
    targetDegree: targetDegreeOptions,
  } = submissionOptions;
  const directionOptions = meta.comment_options?.direction || [];

  const renderOtherInfoSection = (section: OtherInfoSectionConfig) => {
    const entries = sectionOtherInfo[section.key];
    const addDisabled =
      entries.length >= MAX_OTHER_INFO_PER_SECTION || totalOtherEntries >= MAX_OTHER_INFO_TOTAL;
    return (
      <div
        className="vote-other-info"
        role="group"
        aria-label={`${section.label}其他信息（选填）`}
      >
        <p className="vote-other-info-title">其他信息（选填）</p>
        {entries.length === 0 && <p className="muted small">暂无其他信息，可按需添加。</p>}
        {entries.map((entry, index) => (
          <div className="vote-form-row" key={index}>
            <div className="form-grid vote-submit-grid">
              <label className="field">
                <span>
                  {section.label}其他信息 {index + 1} 条目标题（选填）
                </span>
                <input
                  type="text"
                  value={entry.label}
                  maxLength={100}
                  onChange={(event) =>
                    updateOtherEntry(section.key, index, 'label', event.target.value)
                  }
                  placeholder="条目标题（选填）"
                />
              </label>
              <label className="field">
                <span>
                  {section.label}其他信息 {index + 1} 条目内容
                </span>
                <textarea
                  rows={2}
                  value={entry.content}
                  maxLength={2000}
                  onChange={(event) =>
                    updateOtherEntry(section.key, index, 'content', event.target.value)
                  }
                  placeholder={section.placeholder}
                />
              </label>
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => removeOtherEntry(section.key, index)}
            >
              删除其他信息 {index + 1}
            </button>
          </div>
        ))}
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={() => addOtherEntry(section.key)}
          disabled={addDisabled}
        >
          添加其他信息
        </button>
        <span className="muted small">
          每分区最多 {MAX_OTHER_INFO_PER_SECTION} 条，五分区合计最多 {MAX_OTHER_INFO_TOTAL} 条
        </span>
      </div>
    );
  };

  return (
    <section className="card vote-submit-card" aria-labelledby="vote-submit-heading">
      <div className="vote-account-head">
        <div>
          <h2 id="vote-submit-heading">提交保研定位投稿</h2>
          <p className="muted small">
            填写后将由本平台服务端转发至保研定位网站，供站点用户投票、点赞与评论；请勿填写身份证号、完整手机号、住址等敏感个人信息。
          </p>
        </div>
      </div>

      {!authenticated && (
        <div className="alert alert-warning" role="note">
          请先在上方登录站点账号或一键注册后再提交投稿；登录后将保留当前已填写内容。
        </div>
      )}

      <form className="vote-submit-form form-stack" onSubmit={handleSubmit} noValidate>
        <fieldset className="vote-form-section">
          <legend>学校</legend>
          <div className="form-grid vote-submit-grid">
            <label className="field">
              <span>学校分区 *</span>
              <select
                value={schoolTier}
                onChange={(event) => setSchoolTier(event.target.value)}
              >
                <option value="">选择学校分区</option>
                {schoolTierOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>学校名称（选填）</span>
              <input
                type="text"
                value={schoolName}
                maxLength={300}
                onChange={(event) => setSchoolName(event.target.value)}
                placeholder="例如：北京大学"
              />
            </label>
            <label className="field">
              <span>英语水平（选填）</span>
              <select
                value={englishType}
                onChange={(event) => setEnglishType(event.target.value)}
              >
                <option value="">选择英语水平</option>
                {englishTypeOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {renderOtherInfoSection(OTHER_INFO_SECTIONS[0])}
        </fieldset>

        <fieldset className="vote-form-section">
          <legend>排名</legend>
          <div className="form-grid vote-submit-grid">
            <label className="field">
              <span>排名 *</span>
              <input
                type="number"
                min={1}
                max={1000000}
                step={1}
                value={rank}
                onChange={(event) => setRank(event.target.value)}
                placeholder="例如：3"
              />
            </label>
            <label className="field">
              <span>总人数 *</span>
              <input
                type="number"
                min={1}
                max={1000000}
                step={1}
                value={totalStudents}
                onChange={(event) => setTotalStudents(event.target.value)}
                placeholder="例如：150"
              />
            </label>
          </div>
          {renderOtherInfoSection(OTHER_INFO_SECTIONS[1])}
        </fieldset>

        <fieldset className="vote-form-section">
          <legend>获奖</legend>
          {awards.length === 0 && <p className="muted small">暂无获奖，可按需添加。</p>}
          {awards.map((award, index) => (
            <div className="vote-form-row" key={index}>
              <div className="form-grid vote-submit-grid">
                <label className="field">
                  <span>奖项 {index + 1} 名称</span>
                  <input
                    type="text"
                    value={award.name}
                    maxLength={300}
                    onChange={(event) =>
                      setAwards((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, name: event.target.value } : row,
                        ),
                      )
                    }
                    placeholder="例如：ICPC 区域赛"
                  />
                </label>
                <label className="field">
                  <span>奖项 {index + 1} 类别</span>
                  <select
                    value={award.category}
                    onChange={(event) =>
                      setAwards((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, category: event.target.value } : row,
                        ),
                      )
                    }
                  >
                    <option value="">选择类别</option>
                    {awardCategoryOptions.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  <span>奖项 {index + 1} 级别</span>
                  <select
                    value={award.scope}
                    onChange={(event) =>
                      setAwards((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, scope: event.target.value } : row,
                        ),
                      )
                    }
                  >
                    <option value="">选择级别</option>
                    {awardScopeOptions.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  <span>奖项 {index + 1} 等级</span>
                  <select
                    value={award.rank}
                    onChange={(event) =>
                      setAwards((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, rank: event.target.value } : row,
                        ),
                      )
                    }
                  >
                    <option value="">选择等级</option>
                    {awardRankOptions.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setAwards((prev) => prev.filter((_row, rowIndex) => rowIndex !== index))}
              >
                删除奖项 {index + 1}
              </button>
            </div>
          ))}
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setAwards((prev) => (prev.length >= 100 ? prev : [...prev, EMPTY_AWARD()]))}
            disabled={awards.length >= 100}
          >
            添加获奖
          </button>
          {renderOtherInfoSection(OTHER_INFO_SECTIONS[2])}
        </fieldset>

        <fieldset className="vote-form-section">
          <legend>科研</legend>
          {research.length === 0 && <p className="muted small">暂无科研经历，可按需添加。</p>}
          {research.map((entry, index) => (
            <div className="vote-form-row" key={index}>
              <div className="form-grid vote-submit-grid">
                <label className="field">
                  <span>科研 {index + 1} 会议名称</span>
                  <input
                    type="text"
                    value={entry.conferenceName}
                    maxLength={300}
                    onChange={(event) =>
                      setResearch((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, conferenceName: event.target.value } : row,
                        ),
                      )
                    }
                    placeholder="例如：NeurIPS 2025"
                  />
                </label>
                <label className="field">
                  <span>科研 {index + 1} 会议级别</span>
                  <select
                    value={entry.conferenceTier}
                    onChange={(event) =>
                      setResearch((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, conferenceTier: event.target.value } : row,
                        ),
                      )
                    }
                  >
                    <option value="">选择会议级别</option>
                    {conferenceTierOptions.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  <span>科研 {index + 1} 成果</span>
                  <select
                    value={entry.result}
                    onChange={(event) =>
                      setResearch((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, result: event.target.value } : row,
                        ),
                      )
                    }
                  >
                    <option value="">选择成果</option>
                    {researchResultOptions.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  <span>科研 {index + 1} 作者位次</span>
                  <select
                    value={entry.authorPosition}
                    onChange={(event) =>
                      setResearch((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, authorPosition: event.target.value } : row,
                        ),
                      )
                    }
                  >
                    <option value="">选择作者位次</option>
                    {authorPositionOptions.map((option) => (
                      <option key={option} value={option}>
                        {option}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  <span>科研 {index + 1} 方向</span>
                  <input
                    type="text"
                    value={entry.direction}
                    maxLength={300}
                    onChange={(event) =>
                      setResearch((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, direction: event.target.value } : row,
                        ),
                      )
                    }
                    placeholder="例如：CV、NLP"
                  />
                </label>
                <label className="field">
                  <span>科研 {index + 1} 题目</span>
                  <input
                    type="text"
                    value={entry.title}
                    maxLength={500}
                    onChange={(event) =>
                      setResearch((prev) =>
                        prev.map((row, rowIndex) =>
                          rowIndex === index ? { ...row, title: event.target.value } : row,
                        ),
                      )
                    }
                  />
                </label>
              </div>
              <label className="field">
                <span>科研 {index + 1} 描述</span>
                <textarea
                  rows={2}
                  value={entry.description}
                  maxLength={2000}
                  onChange={(event) =>
                    setResearch((prev) =>
                      prev.map((row, rowIndex) =>
                        rowIndex === index ? { ...row, description: event.target.value } : row,
                      ),
                    )
                  }
                />
              </label>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setResearch((prev) => prev.filter((_row, rowIndex) => rowIndex !== index))}
              >
                删除科研经历 {index + 1}
              </button>
            </div>
          ))}
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setResearch((prev) => (prev.length >= 100 ? prev : [...prev, EMPTY_RESEARCH()]))}
            disabled={research.length >= 100}
          >
            添加科研成果
          </button>
          {renderOtherInfoSection(OTHER_INFO_SECTIONS[3])}
        </fieldset>

        <fieldset className="vote-form-section">
          <legend>意向</legend>
          <div className="form-grid vote-submit-grid">
            <label className="field">
              <span>目标级别 *</span>
              <select
                value={targetTier}
                onChange={(event) => setTargetTier(event.target.value)}
              >
                <option value="">选择目标级别</option>
                {targetTierOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>学校名称（选填）</span>
              <input
                type="text"
                value={targetName}
                maxLength={300}
                onChange={(event) => setTargetName(event.target.value)}
                placeholder="例如：浙江大学"
              />
            </label>
            <label className="field">
              <span>老师 *</span>
              <select
                value={targetAdvisor}
                onChange={(event) => setTargetAdvisor(event.target.value)}
              >
                <option value="">选择导师类型</option>
                {targetAdvisorOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>学位</span>
              <select
                value={targetDegree}
                onChange={(event) => setTargetDegree(event.target.value)}
              >
                {targetDegreeOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>方向（选填）</span>
              <input
                type="text"
                list="vote-direction-options"
                value={targetDirection}
                maxLength={300}
                onChange={(event) => setTargetDirection(event.target.value)}
                placeholder="任意"
              />
            </label>
          </div>
          <datalist id="vote-direction-options">
            {directionOptions.map((option) => (
              <option key={option} value={option} />
            ))}
          </datalist>
          {renderOtherInfoSection(OTHER_INFO_SECTIONS[4])}
        </fieldset>

        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}

        <div className="inline-actions vote-submit-actions">
          <button className="btn btn-primary" type="submit" disabled={submitting || !authenticated}>
            {submitting ? '提交中…' : '提交投稿'}
          </button>
          <span className="muted small">
            提交后由服务端转发至目标站点，结果将在下方显示。
          </span>
        </div>
      </form>
    </section>
  );
}
