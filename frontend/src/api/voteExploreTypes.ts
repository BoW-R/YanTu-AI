/* vote /explore 接入类型：字段与后端 vote_explore_service 白名单归一化结果一致。 */

/** 客户端内网页转接信息：目标地址、如实说明与失败时可执行动作。 */
export interface SiteTransferInfo {
  target_url: string;
  notice?: string;
  fallback_actions?: string[];
}

export interface VoteSubmissionOptions {
  schoolTier: string[];
  englishType: string[];
  awardCategory: string[];
  awardScope: string[];
  awardRank: string[];
  conferenceTier: string[];
  researchResult: string[];
  authorPosition: string[];
  targetTier: string[];
  targetAdvisor: string[];
  targetDegree: string[];
}

export interface VoteExploreMeta {
  enabled: boolean;
  site_url: string;
  explore_url: string;
  probed_at: string;
  sort_options: { value: string; label: string }[];
  vote_options: string[];
  comment_options: Record<string, string[]>;
  submission_options?: VoteSubmissionOptions;
  notice: string;
  /** 运行模式：页内代访问（in_platform）；旧客户端可读 transfer_only/transfer 兼容字段。 */
  mode?: string;
  /** 兼容字段：仅显式 true 且存在 transfer.target_url 时才视为旧版转接元数据。 */
  transfer_only?: boolean;
  transfer?: SiteTransferInfo | null;
  /** 投稿转发能力说明：默认可用；管理员关闭后不可用。 */
  submit?: VoteSubmitMeta;
}

/** 服务端投稿转发配置状态（不触网、不含敏感词）。 */
export interface VoteSubmitMeta {
  available: boolean;
  configured: boolean;
  adapter: string;
  notice: string;
}

export interface VoteSessionStatus {
  authenticated: boolean;
  expires_at: string | null;
}

export type VoteSavedHashStatus = 'saved' | 'missing' | 'none';

/** 当前学生账号与站点会话的同步快照；saved_hash 仅账号本人可见，仅用于保研定位页长期展示。 */
export interface VoteAccountStatus {
  enabled: boolean;
  student_username: string;
  authenticated: boolean;
  expires_at: string | null;
  source: 'login' | 'register' | null;
  created_at: string | null;
  last_sync_at: string | null;
  last_list_total: number | null;
  saved_hash?: string | null;
  saved_hash_status?: VoteSavedHashStatus;
  saved_hash_source?: 'register' | 'owner_set' | 'admin_set' | 'login_bind' | null;
  saved_hash_source_label?: string | null;
  saved_hash_saved_at?: string | null;
  saved_hash_notice?: string | null;
}

/** 新用户注册领取 Hash 并建立站点会话的结果（后端不回传 Hash/Cookie）。 */
export interface VoteRegisterResult {
  authenticated: boolean;
  expires_at: string | null;
  source?: 'register';
}

export interface VoteAward {
  category: string;
  name: string;
  scope: string;
  rank: string;
}

export interface VoteResearch {
  conferenceName: string;
  conferenceTier: string;
  result: string;
  authorPosition: string;
  direction: string;
  title?: string;
  description?: string;
}

export interface VoteTargetSchool {
  tier: string;
  advisor: string;
  direction: string;
  degree: string;
  name: string;
}

/** 投稿表单五分区标识，顺序与目标站点表单一致。 */
export type VoteOtherInfoSectionKey = 'school' | 'rank' | 'awards' | 'research' | 'intention';

/** 分区内可新增/填写/删除的其他信息条目。 */
export interface VoteOtherInfoEntry {
  label: string;
  content: string;
}

/** 按学校/排名/获奖/科研/意向五分区的其他信息条目集合。 */
export type VoteSectionOtherInfo = Record<VoteOtherInfoSectionKey, VoteOtherInfoEntry[]>;

/** 目标院校归一化状态：structured=结构化字段、text=纯文本、invalid=格式异常、empty=无信息。 */
export type VoteTargetSchoolStatus = 'structured' | 'text' | 'invalid' | 'empty';

export interface VoteSubmission {
  id: number;
  schoolTier: string;
  schoolName: string;
  englishType: string;
  englishScore: number;
  rank: number;
  totalStudents: number;
  awards: VoteAward[];
  research: VoteResearch[];
  otherInfo: Record<string, string>;
  sectionOtherInfo?: VoteSectionOtherInfo;
  targetSchools: string;
  createdAt: string;
  editedAt: string | null;
  targetSchool: VoteTargetSchool;
  targetSchoolStatus?: VoteTargetSchoolStatus;
  votes: { OQ: number; 刚好: number; 不行: number; total: number } & Record<string, number>;
  likeCount: number;
  commentCount: number;
  isLiked: boolean;
  myVote: string | null;
  title?: string;
  description?: string;
}

export interface VoteExploreList {
  items: VoteSubmission[];
  total: number;
  sort: string;
  fetched_at: string;
}

export interface VoteComment {
  id: number;
  content: string;
  createdAt: string;
}

export interface VoteSubmissionDetail {
  item: VoteSubmission;
  comments: VoteComment[];
  comment_total: number;
  fetched_at: string;
}

export interface VoteActionResponse {
  distribution: { OQ: number; 刚好: number; 不行: number; total: number } & Record<string, number>;
  myVote: string | null;
}

export interface VoteLikeResponse {
  isLiked: boolean;
  likeCount: number;
}

export interface VoteAwardInput {
  category: string;
  name: string;
  scope: string;
  rank: string;
}

export interface VoteResearchInput {
  conferenceName: string;
  conferenceTier: string;
  result: string;
  authorPosition: string;
  direction: string;
  title: string;
  description: string;
}

export interface VoteTargetSchoolInput {
  tier: string;
  name: string;
  direction: string;
  advisor: string;
  degree: string;
}

/** 学生在客户端填写的投稿内容（不含 Hash/Cookie/只读字段）。 */
export interface VoteSubmissionCreatePayload {
  client_request_id?: string;
  schoolTier: string;
  schoolName: string;
  englishType: string;
  rank: number;
  totalStudents: number;
  awards: VoteAwardInput[];
  research: VoteResearchInput[];
  /** 旧九键其他信息仅保留类型兼容；新表单不再发送该字段。 */
  otherInfo?: Record<string, string>;
  sectionOtherInfo: VoteSectionOtherInfo;
  targetSchool: VoteTargetSchoolInput;
}

export type VoteSubmissionStatus = 'submitting' | 'forwarded' | 'failed' | 'unknown';

export interface VoteMySubmissionFeedbackAvailable {
  available: true;
  votes: { OQ: number; 刚好: number; 不行: number; total: number } & Record<string, number>;
  likeCount: number;
  commentCount: number;
  isLiked: boolean;
  myVote: string | null;
  fetched_at: string;
}

export interface VoteMySubmissionFeedbackUnavailable {
  available: false;
  reason: string;
  notice: string;
}

export type VoteMySubmissionFeedback =
  | VoteMySubmissionFeedbackAvailable
  | VoteMySubmissionFeedbackUnavailable;

/** 本地投稿映射记录与站点反馈（仅本人可见）。 */
export interface VoteMySubmission {
  id: string;
  status: VoteSubmissionStatus;
  site_submission_id: number | null;
  site_base_url: string;
  adapter: string;
  payload: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  forwarded_at: string | null;
  error_code: string | null;
  error_message: string | null;
  retryable: boolean;
  feedback?: VoteMySubmissionFeedback;
}

export interface VoteMySubmissionsResponse {
  items: VoteMySubmission[];
  total: number;
  feedback_notice?: string | null;
  fetched_at?: string;
}

export interface VoteSubmissionCreateResponse {
  record: VoteMySubmission;
  replayed: boolean;
  notice: string;
}
