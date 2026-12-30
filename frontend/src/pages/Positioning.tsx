/* 院校智能定位页：按“学校+学院”定位单元展示冲刺/匹配/拓展三个定性分组，
   呈现学院当年/去年推免政策依据（标题/年份/官方链接/条文）、条件对照、强/弱 com 与用户优势匹配、
   公开申请信息、差异化缺口、个人相关待补项与来源年份；不展示录取概率。 */
import { useEffect, useState } from 'react';
import { apiFetch, ApiError, postJson } from '../api/client';
import type { Citation } from '../api/types';
import MarkdownView from '../components/MarkdownView';
import { CitationsList } from '../components/MetaViews';
import ExternalCardLink from '../components/ExternalCardLink';
import SafeLink from '../components/SafeLink';
import { safeHttpUrl } from '../utils/url';

/** 院校定位三个定性分组元数据：冲刺 / 匹配 / 拓展（与后端 groups 键 reach/match/safe_or_expand 对应）。 */
const GROUPS = [
  { key: 'reach', title: '冲刺院校', subtitle: '申请挑战较大，但值得尝试', className: 'group-reach' },
  { key: 'match', title: '匹配院校', subtitle: '背景与公开申请条件较为契合', className: 'group-match' },
  { key: 'safe_or_expand', title: '拓展院校', subtitle: '扩大申请范围、增加选择', className: 'group-expand' },
];

const DATA_STATUS_LABELS: Record<string, string> = {
  complete: '公开信息较完整',
  partial: '公开信息部分收录',
  missing: '公开条件信息较少',
};

const FIT_LEVEL_LABELS: Record<string, string> = {
  high: '方向匹配度较高',
  medium: '方向有匹配',
  low: '方向弱相关',
  none: '方向未直接命中',
};

const NOTICE_KIND_LABELS: Record<string, string> = {
  acceptance: '接收推免通知',
  recommendation: '校内推荐细则',
  general: '综合政策',
};

const POLICY_VERIFICATION_LABELS: Record<string, string> = {
  local: '已引用本地学院政策',
  online_verified: '已核对学院官网通知',
  queued: '本次未排上官网核验',
  reference_only: '已找到官方文件链接，正文暂无法解析',
  out_of_window: '仅找到其他年份资料',
  year_unknown: '政策年份待核对',
  disabled: '未开启官网核验',
  no_official_entry: '暂无学院官方入口',
  network_unavailable: '当前无法完成官网核验',
  access_blocked: '学院官网访问受限',
  robots_disallowed: '学院官网暂不允许自动核验',
  content_mismatch: '官网未找到匹配通知',
  missing_college_policy: '暂未收录学院政策',
};

const QUEUE_STATUS_LABELS: Record<string, string> = {
  local_matched: '已引用本地学院政策',
  cache_hit: '复用缓存核验结果',
  online_verified: '已在预算内完成官网核验',
  online_attempted_failed: '官网核验未取得可用政策（待核对缺口）',
  deferred_cap: '本次优先核验其他学院',
  deferred_budget: '本次优先核验其他学院',
  skipped_disabled: '未开启官网核验',
  no_entry: '暂无官方入口，未发起在线核验',
};

const DIMENSION_LABELS: Record<string, string> = {
  academic: '学业竞争力',
  research: '科研竞争力',
  competition: '竞赛竞争力',
  english: '英语能力',
  major_fit: '专业匹配',
};

const LEVEL_LABELS: Record<string, string> = {
  strong: '强相关',
  medium: '中等相关',
  weak: '弱相关',
  none: '无关',
};

const TARGET_LEVEL_LABELS: Record<string, string> = {
  strong: '核心方向直接命中',
  medium: '邻近方向命中',
  weak: '仅相邻学科弱相关',
  none: '未命中',
};

const EVIDENCE_SOURCE_LABELS: Record<string, string> = {
  college: '学院名称',
  college_major: '学院专业设置',
  college_area: '学院公开研究方向',
  mentor_area: '导师公开研究方向',
};

const POLICY_SOURCE_LABELS: Record<string, string> = {
  local_policy: '本地学院政策',
  online_policy: '官网核验',
  policy_cache: '缓存核验',
  policy_gap: '政策缺口',
  policy_queued: '本次未排上核验',
};

/** 将依据来源枚举映射为中文徽标文案（不展示任何密钥或模型地址）。 */
function sourceLabel(source: string | undefined, kind: 'direction' | 'policy' | 'other' = 'other'): string {
  if (kind === 'policy') return POLICY_SOURCE_LABELS[source || ''] || '政策待核对';
  if (source === 'llm_validated') return '模型校验';
  return '规则';
}

/** 根据模型降级原因生成中性提示（不包含密钥/接口地址）。 */
function decisionFallbackNote(llmMeta: any): string | null {
  if (!llmMeta) return null;
  if (!llmMeta.configured) return '规则（模型未启用，已自动降级）';
  if (llmMeta.used && !llmMeta.fallback_reason) return null;
  const reason = String(llmMeta.fallback_reason || '');
  if (reason === 'timeout') return '规则（模型超时，已自动降级）';
  if (reason === 'upstream_error') return '规则（模型异常，已自动降级）';
  if (reason === 'invalid_output') return '规则（模型输出未通过校验，已自动降级）';
  if (reason === 'not_configured') return '规则（模型未启用，已自动降级）';
  return null;
}

/** 将逗号/顿号/分号分隔输入拆分为去空数组。 */
function splitList(value: string): string[] {
  return value.split(/[,，、;；]/).map((s) => s.trim()).filter(Boolean);
}

/** 条文对照点文本兼容字符串与对象两种结构。 */
function pointText(point: any): string {
  if (typeof point === 'string') return point;
  return String(point?.text || point?.evidence || '').trim();
}

/** 院校智能定位页面组件：预填档案中的方向/地域/目标院校，提交条件获取学校+学院粒度的三组定性定位结果。 */
export default function Positioning() {
  const [regions, setRegions] = useState('');
  const [interests, setInterests] = useState('');
  const [preferred, setPreferred] = useState('');
  const [limit, setLimit] = useState('6');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<any | null>(null);
  const [citations, setCitations] = useState<Citation[]>([]);

  useEffect(() => {
    document.title = '院校智能定位 · 研途智策';
    // 若档案已有方向，自动预填（仅用于输入便捷）
    apiFetch<{ profile: any }>('/profile')
      .then((data) => {
        const profile = data?.profile;
        if (!profile) return;
        setInterests((prev) => prev || (profile.interests || []).join('，'));
        setRegions((prev) => prev || (profile.target_regions || []).join('，'));
        setPreferred((prev) => prev || (profile.target_schools || []).join('，'));
      })
      .catch(() => undefined);
  }, []);

  const submit = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await postJson<any>('/services/positioning', {
        target_region: splitList(regions).length ? splitList(regions) : null,
        research_interests: splitList(interests).length ? splitList(interests) : null,
        preferred_schools: splitList(preferred).length ? splitList(preferred) : null,
        limit: Number(limit) || 6,
      });
      setResult(res);
      setCitations(res.citations || []);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '定位分析失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>院校智能定位</h1>
          <p className="muted">
            按“学校+学院”定位单元与冲刺 / 匹配 / 拓展三组定性判断，参考学院当年或去年推免政策、方向匹配、强/弱 com 与个人背景，不输出录取概率。
          </p>
        </div>
      </div>

      <div className="card form-section">
        <div className="form-grid">
          <label className="field">
            <span>目标研究方向（逗号分隔）</span>
            <input value={interests} onChange={(e) => setInterests(e.target.value)} placeholder="例如：人工智能，机器学习" />
          </label>
          <label className="field">
            <span>目标地域（逗号分隔）</span>
            <input value={regions} onChange={(e) => setRegions(e.target.value)} placeholder="例如：江苏，上海" />
          </label>
          <label className="field">
            <span>意向院校（逗号分隔，可选）</span>
            <input value={preferred} onChange={(e) => setPreferred(e.target.value)} placeholder="例如：南京大学" />
          </label>
          <label className="field">
            <span>最多返回定位单元数（学校+学院）</span>
            <input type="number" min={1} max={20} value={limit} onChange={(e) => setLimit(e.target.value)} />
          </label>
        </div>
        <button className="btn btn-primary" onClick={submit} disabled={loading}>
          {loading ? '定位中…' : '生成院校定位'}
        </button>
      </div>

      {error && (
        <div className="banner-stack">
          <div className="alert alert-error" role="alert">{error}</div>
        </div>
      )}

      {result && (
        <>
          {result.criteria_note && (
            <div className="alert alert-info">{result.criteria_note}</div>
          )}
          <div className="positioning-groups">
            {GROUPS.map((group) => {
              const groupItems = result.groups?.[group.key] || [];
              const totalCandidates = GROUPS.reduce((sum, item) => sum + (result.groups?.[item.key]?.length || 0), 0);
              return (
              <div key={group.key} className={`position-group ${group.className}`}>
                <div className="position-group-head">
                  <h2>{group.title}</h2>
                  <span className="muted small">{group.subtitle} · 共 {groupItems.length} 个定位单元</span>
                </div>
                {groupItems.length === 0 && (
                  <p className="muted small card">
                    {totalCandidates < 3
                      ? '候选数量不足以覆盖全部梯度，可增加目标方向/院校后重试。'
                      : '当前分组暂无匹配条目，可调整方向或补充院校数据。'}
                  </p>
                )}
                {groupItems.map((item: any, idx: number) => {
                  const policyRefs = Array.isArray(item.policy_refs) ? item.policy_refs : [];
                  const verification = item.policy_verification || {};
                  const policyMatch = item.policy_match || {};
                  const comAnalysis = item.com_analysis || null;
                  const decisionBasis = item.decision_basis || null;
                  const basisSources = item.basis_sources || null;
                  const llmMeta = result.meta?.decision_engine?.llm || null;
                  const fallbackNote = decisionFallbackNote(llmMeta);
                  const backgroundBasis = decisionBasis?.background || null;
                  const directionBasis = decisionBasis?.direction || null;
                  const fallbackDirection = item.differentiation?.direction_relevance || null;
                  const matchedPoints = (policyMatch.matched_points || []).map(pointText).filter(Boolean);
                  const unmetPoints = (policyMatch.unmet_points || []).map(pointText).filter(Boolean);
                  const unknownPoints = (policyMatch.unknown_points || []).map(pointText).filter(Boolean);
                  const gapNote = verification.gap_note
                    || '暂未收录该学院当年或去年官方推免政策，请打开官方入口核对';
                  const hasCardLink = Boolean(safeHttpUrl(item.source?.url));
                  return (
                  <div className="position-card-wrap" key={`${group.key}-${idx}`}>
                  <ExternalCardLink
                    href={item.source?.url}
                    mode={hasCardLink ? 'wrap' : 'stretch'}
                    className="card position-card"
                    ariaLabel={`打开来源：${item.school}`}
                  >
                    <div className="position-card-head">
                      <h3>{item.school}</h3>
                      {item.college ? (
                        <span className="chip position-college">{item.college}</span>
                      ) : (
                        <span className="chip">学院待补充</span>
                      )}
                      {item.differentiation?.data_status && (
                        <span className="chip">{DATA_STATUS_LABELS[item.differentiation.data_status] || item.differentiation.data_status}</span>
                      )}
                      {item.differentiation?.fit_level && (
                        <span className="chip">{FIT_LEVEL_LABELS[item.differentiation.fit_level] || item.differentiation.fit_level}</span>
                      )}
                      {item.differentiation?.school_difficulty?.label && (
                        <span className="chip">院校层次：{item.differentiation.school_difficulty.label}</span>
                      )}
                      {item.recommendation_status === 'pending_check' && (
                        <span className="chip">政策条件待核对</span>
                      )}
                    </div>
                    <p>{item.reason}</p>

                    {decisionBasis && (
                      <div className="decision-basis" data-basis-source={basisSources?.direction || directionBasis?.source || 'rule'}>
                        <div className="kv-row">
                          <span className="kv-label">判定依据</span>
                          <div>
                            {basisSources && (
                              <div className="basis-source-row">
                                <span className="chip">背景依据：{sourceLabel(basisSources.background)}</span>
                                <span className="chip" data-basis-source={basisSources.direction}>
                                  方向依据：{sourceLabel(basisSources.direction, 'direction')}
                                </span>
                                <span className="chip">政策依据：{sourceLabel(basisSources.policy, 'policy')}</span>
                                {basisSources.policy_soft && (
                                  <span className="chip">软条款依据：{sourceLabel(basisSources.policy_soft, 'direction')}</span>
                                )}
                              </div>
                            )}
                            {fallbackNote && (
                              <div className="small muted" data-decision-fallback="true">{fallbackNote}</div>
                            )}
                            {backgroundBasis && (
                              <div className="kv-row">
                                <span className="kv-label">背景竞争力</span>
                                <span>
                                  {backgroundBasis.level_label && <span className="chip">{backgroundBasis.level_label}</span>}
                                  <span className="small">
                                    {' '}依据：背景评估规则{backgroundBasis.rubric_version ? `（${backgroundBasis.rubric_version}）` : ''}
                                  </span>
                                  <div className="small">
                                    {Object.entries(backgroundBasis.dimensions || {}).map(([key, label]) => (
                                      <span key={key} className="value-token">
                                        {DIMENSION_LABELS[key] || key}：{String(label)}
                                      </span>
                                    ))}
                                  </div>
                                  {backgroundBasis.coverage === 'insufficient' && (
                                    <div className="small muted">
                                      部分背景信息未填写，未计入弱项；补充后可提高判断精度
                                    </div>
                                  )}
                                  {Array.isArray(backgroundBasis.unknown_dimensions) && backgroundBasis.unknown_dimensions.length > 0 && (
                                    <div className="small muted">
                                      待补充维度：{backgroundBasis.unknown_dimensions.map((key: string) => DIMENSION_LABELS[key] || key).join('、')}（不计为弱项）
                                    </div>
                                  )}
                                </span>
                              </div>
                            )}
                            {(directionBasis || fallbackDirection) && (() => {
                              const dir = directionBasis || fallbackDirection;
                              const terms = Array.isArray(dir.evidence_terms) ? dir.evidence_terms : [];
                              const sources = Array.isArray(dir.evidence_sources) ? dir.evidence_sources : [];
                              return (
                                <div className="kv-row">
                                  <span className="kv-label">方向相关度</span>
                                  <span>
                                    <span className="chip">{dir.label || LEVEL_LABELS[dir.level] || '无关'}</span>
                                    {dir.target_level && <span className="small"> 目标：{TARGET_LEVEL_LABELS[dir.target_level] || dir.target_level}</span>}
                                    {dir.user_alignment && (
                                      <span className="small"> · 个人匹配：{dir.user_alignment === 'unknown' ? '待补充' : dir.user_alignment}</span>
                                    )}
                                    {dir.matched_interest && <span className="small"> · 命中兴趣：{dir.matched_interest}</span>}
                                    {terms.length > 0 && <span className="small"> · 证据词：{terms.join('、')}</span>}
                                    {sources.length > 0 && (
                                      <span className="small"> · 来源：{sources.map((s: string) => EVIDENCE_SOURCE_LABELS[s] || s).join('、')}</span>
                                    )}
                                    {dir.target_info_missing && (
                                      <div className="small muted">公开信息暂未收录该学院研究方向，无法判断是否匹配（建议打开官网核对）</div>
                                    )}
                                    {dir.reason && <div className="small muted">{dir.reason}</div>}
                                  </span>
                                </div>
                              );
                            })()}
                          </div>
                        </div>
                      </div>
                    )}

                    {comAnalysis && (
                      <div className="kv-row">
                        <span className="kv-label">强/弱 com 与优势匹配</span>
                        <span>
                          <span className="chip">{comAnalysis.com_type_label || '未标注'}</span>
                          {comAnalysis.user_advantage_label && ` · 个人优势：${comAnalysis.user_advantage_label}`}
                          {comAnalysis.com_fit_label && ` · 匹配度：${comAnalysis.com_fit_label}`}
                          {comAnalysis.com_raw && (
                            <span className="small">（原始线索：{comAnalysis.com_raw}）</span>
                          )}
                          {comAnalysis.note && <span className="small muted"> {comAnalysis.note}</span>}
                        </span>
                      </div>
                    )}

                    <div className="kv-row">
                      <span className="kv-label">方向与专业匹配</span>
                      <span>
                        {item.major_fit?.school_research_areas || '暂无公开信息'}
                        {item.major_fit?.research_interests?.length ? `（你的方向：${item.major_fit.research_interests.join('、')}）` : ''}
                      </span>
                    </div>
                    {item.differentiation?.matched_interests?.length > 0 && (
                      <div className="kv-row">
                        <span className="kv-label">命中方向</span>
                        <span>{item.differentiation.matched_interests.join('、')}</span>
                      </div>
                    )}
                    {item.differentiation?.unmatched_interests?.length > 0 && (
                      <div className="kv-row">
                        <span className="kv-label">未命中方向</span>
                        <span>{item.differentiation.unmatched_interests.join('、')}</span>
                      </div>
                    )}
                    {Array.isArray(item.differentiation?.matched_colleges) && item.differentiation.matched_colleges.length > 0 && (
                      <div className="kv-row">
                        <span className="kv-label">公开学院匹配</span>
                        <span>
                          {item.differentiation.matched_colleges.map((college: any, i: number) => {
                            const detail = [...(college.research_areas || []), ...(college.majors || [])].filter(Boolean).join('、');
                            return (
                              <span key={i} className="value-token">
                                {i > 0 && '；'}
                                {college.college || '未命名学院'}
                                {college.matched ? '（方向命中）' : '（方向未命中）'}
                                {detail ? `：${detail}` : ''}
                              </span>
                            );
                          })}
                        </span>
                      </div>
                    )}
                    <div className="kv-row">
                      <span className="kv-label">该校公开申请信息</span>
                      <span>{item.application_conditions || '具体申请条件请以来源页面/当年通知为准'}</span>
                    </div>
                    {item.differentiation?.school_highlights?.length > 0 && (
                      <div className="kv-row">
                        <span className="kv-label">该校公开特点</span>
                        <ul className="small-list">
                          {item.differentiation.school_highlights.map((highlight: string, i: number) => <li key={i}>{highlight}</li>)}
                        </ul>
                      </div>
                    )}
                    <div className="two-col">
                      <div>
                        <h4>与该定位单元匹配的优势</h4>
                        <ul className="small-list">
                          {(item.differentiation?.school_specific_advantages || item.advantages || []).map((adv: string, i: number) => <li key={i}>{adv}</li>)}
                        </ul>
                      </div>
                      <div>
                        <h4>该校待核对与缺口</h4>
                        <ul className="small-list">
                          {(item.differentiation?.school_specific_gaps || item.gaps || []).map((gap: string, i: number) => <li key={i}>{gap}</li>)}
                        </ul>
                      </div>
                    </div>
                    <div className="kv-row">
                      <span className="kv-label">需要补充的材料</span>
                      <span>
                        {(item.materials_needed || []).join('、')
                          || '具体材料清单请以来源页面/当年通知为准'}
                      </span>
                    </div>
                    {item.differentiation?.profile_related_gaps?.length > 0 && (
                      <div className="kv-row">
                        <span className="kv-label">个人相关待补项</span>
                        <ul className="small-list">
                          {item.differentiation.profile_related_gaps.map((gap: string, i: number) => <li key={i}>{gap}</li>)}
                        </ul>
                      </div>
                    )}
                    <div className="knowledge-meta">
                      <span>适用年份：{(item.source_years || []).join('、') || '未标注'}</span>
                      <span>来源：{item.source?.name || item.source?.url || '未注明'}</span>
                    </div>
                    {item.source?.url && <span className="card-url-text">{item.source.url}</span>}
                  </ExternalCardLink>
                  <div className="card position-policy-card">
                    <div className="kv-row position-policy-block">
                      <span className="kv-label">学院政策依据</span>
                      <div>
                        {policyRefs.length > 0 ? (
                          policyRefs.map((ref: any, i: number) => {
                            const refYear = ref.applicable_year ?? ref.policy_year;
                            const kindLabel = NOTICE_KIND_LABELS[ref.notice_kind] || '';
                            const clauses = Array.isArray(ref.clauses) ? ref.clauses : [];
                            return (
                              <div className="policy-ref-item" key={`${ref.policy_id || 'policy'}-${i}`}>
                                <strong>{ref.title || ref.document_title || '政策文件'}</strong>
                                <span className="chip">{ref.scope === 'college' ? '学院级' : '校级参考'}</span>
                                <span className="small">
                                  适用年份：{refYear ?? '未标注'}
                                  {kindLabel ? ` · ${kindLabel}` : ''}
                                </span>
                                {ref.official_url && (
                                  <SafeLink href={ref.official_url} className="policy-link">
                                    {ref.official_url}
                                  </SafeLink>
                                )}
                                {ref.source_name && <span className="small muted">来源：{ref.source_name}</span>}
                                {ref.scope_note && <span className="small muted">{ref.scope_note}</span>}
                                {clauses.length > 0 && (
                                  <span className="small">
                                    条文摘要：{clauses.slice(0, 4).map((clause: any) => clause.text).filter(Boolean).join('；')}
                                  </span>
                                )}
                              </div>
                            );
                          })
                        ) : (
                          <div className="policy-gap">
                            <span>{gapNote}</span>
                            {verification.verification_status && (
                              <span className="small muted">
                                {' '}（{POLICY_VERIFICATION_LABELS[verification.verification_status] || '政策待核对'}）
                              </span>
                            )}
                            {verification.queue_status && QUEUE_STATUS_LABELS[verification.queue_status] && (
                              <span className="small muted">（{QUEUE_STATUS_LABELS[verification.queue_status]}）</span>
                            )}
                          </div>
                        )}
                        {policyRefs.length > 0 && verification.verification_status && (
                          <span className="small muted">
                            {POLICY_VERIFICATION_LABELS[verification.verification_status] || '政策待核对'}
                            {verification.queue_status && QUEUE_STATUS_LABELS[verification.queue_status]
                              ? ` · ${QUEUE_STATUS_LABELS[verification.queue_status]}`
                              : ''}
                          </span>
                        )}
                        {verification.coverage_note && (
                          <div className="small muted">{verification.coverage_note}</div>
                        )}
                      </div>
                    </div>

                    {(matchedPoints.length > 0 || unmetPoints.length > 0 || unknownPoints.length > 0) && (
                      <div className="kv-row policy-match-block">
                        <span className="kv-label">政策条件对照</span>
                        <div className="policy-match-grid">
                          {matchedPoints.length > 0 && (
                            <div>
                              <strong className="small">满足条件</strong>
                              <ul className="small-list">
                                {matchedPoints.map((point: string, i: number) => <li key={i}>{point}</li>)}
                              </ul>
                            </div>
                          )}
                          {unmetPoints.length > 0 && (
                            <div>
                              <strong className="small">未满足条件</strong>
                              <ul className="small-list">
                                {unmetPoints.map((point: string, i: number) => <li key={i}>{point}</li>)}
                              </ul>
                            </div>
                          )}
                          {unknownPoints.length > 0 && (
                            <div>
                              <strong className="small">待核对条件</strong>
                              <ul className="small-list">
                                {unknownPoints.slice(0, 6).map((point: string, i: number) => <li key={i}>{point}</li>)}
                              </ul>
                            </div>
                          )}
                        </div>
                      </div>
                    )}

                  </div>
                  </div>
                  );
                })}
              </div>
              );
            })}
          </div>
          {result.profile_factors && (
            <section className="card">
              <h2>你的个人条件（共性，仅供对照）</h2>
              <div className="two-col">
                <div>
                  <h4>个人优势</h4>
                  <ul className="small-list">
                    {(result.profile_factors.advantages || []).map((adv: string, i: number) => <li key={i}>{adv}</li>)}
                  </ul>
                </div>
                <div>
                  <h4>个人待补充项</h4>
                  <ul className="small-list">
                    {(result.profile_factors.gaps || []).map((gap: string, i: number) => <li key={i}>{gap}</li>)}
                  </ul>
                </div>
              </div>
              {result.profile_factors.background_competence && (() => {
                const competence = result.profile_factors.background_competence;
                const dims = competence.dimensions || {};
                return (
                  <div className="kv-row" data-testid="background-competence">
                    <span className="kv-label">背景竞争力口径</span>
                    <span>
                      <span className="chip">{competence.level_label || '待补充'}</span>
                      <span className="small">
                        {' '}依据：背景评估规则{competence.rubric_version ? `（${competence.rubric_version}）` : ''}
                      </span>
                      <div className="small">
                        {Object.entries(DIMENSION_LABELS).map(([key, label]) => (
                          <span key={key} className="value-token">
                            {label}：{dims[key]?.level_label || '待补充'}
                          </span>
                        ))}
                      </div>
                      {Array.isArray(competence.unknown_dimensions) && competence.unknown_dimensions.length > 0 && (
                        <div className="small muted">
                          未填写维度：{competence.unknown_dimensions.map((key: string) => DIMENSION_LABELS[key] || key).join('、')}（不计为弱项）
                        </div>
                      )}
                      {competence.completeness !== undefined && (
                        <div className="small muted">
                          档案完整度：{Math.round(Number(competence.completeness || 0) * 100)} / 100
                        </div>
                      )}
                    </span>
                  </div>
                );
              })()}
            </section>
          )}
          {result.narrative && (
            <section className="card">
              <h2>定位说明</h2>
              <MarkdownView content={result.narrative} />
              <CitationsList citations={citations} />
            </section>
          )}
        </>
      )}
    </div>
  );
}
