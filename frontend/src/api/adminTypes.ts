/* 本轮新增前后端数据契约类型：公开知识库条目/精选链接/数据源状态、定位求助流程与运营控制台各实体。
   字段名与后端 services/entry_service.py、help_publish_service.py、api/routers/admin.py 响应保持一致。 */

/** 通用分页包装。 */
export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  meta?: Record<string, any>;
}

export interface AdminUser {
  id: string;
  username: string;
  role: string;
  is_active: boolean;
  created_at?: string | null;
  last_login_at?: string | null;
}

export interface AdminAuthResponse {
  token: string;
  admin: AdminUser;
}

/** 数据源公开状态（不含凭证配置）。 */
export interface PublicSourceStatus {
  id: string;
  name: string;
  source_type: string;
  source_type_label?: string;
  url: string;
  display_status: string;
  enabled?: boolean;
  last_sync_at: string | null;
  last_success_at: string | null;
  last_sync_status: string;
  notice: string | null;
}

/** 知识库 meta：sync 状态、降级提示与来源列表。 */
export interface KnowledgeMeta {
  stale?: boolean;
  last_sync_at?: string | null;
  last_success_at?: string | null;
  notice?: string | null;
  notices?: string[];
  sources?: PublicSourceStatus[];
  contact_visibility?: string;
}

/** 归一化知识条目（公开/管理共用，联系方式永不返回原文）。 */
export interface KnowledgeEntryItem {
  id: string;
  source_id: string | null;
  external_id: string;
  entry_type: string;
  entry_type_label?: string;
  title: string;
  summary: string | null;
  content: string | null;
  school: string | null;
  college: string | null;
  teacher: string | null;
  research_directions: string[];
  assessment_result: string | null;
  notes: string | null;
  reputation: string | null;
  discovery_channel: string | null;
  extra_fields: Record<string, any>;
  missing_fields: string[];
  source_url: string | null;
  source_name: string | null;
  applicable_year: number | null;
  source_updated_at: string | null;
  fetched_at: string | null;
  credibility: string;
  credibility_label: string;
  confidence_note: string | null;
  tags: string[];
  display_status: string;
  display_status_label?: string;
  contact_masked: string | null;
  contact_hidden: boolean;
  contact_present: boolean;
  contact_note?: string;
  contact_visibility?: string;
  created_at?: string | null;
  updated_at?: string | null;
}

/** 公开/管理精选链接。 */
export interface CuratedLinkItem {
  id: string;
  title: string;
  url: string;
  source_name: string;
  source_note: string;
  applicable_year: number | null;
  updated_date: string | null;
  credibility: string;
  credibility_label: string;
  note: string;
  tags: string[];
  access_status: string;
  access_status_label: string;
  display_status: string;
  display_status_label?: string;
  school?: string | null;
  college?: string | null;
  teacher?: string | null;
  direction?: string | null;
  degree?: string | null;
  teacher_title?: string | null;
  extra_fields?: Record<string, any>;
  entry_kind?: string;
  entry_kind_label?: string;
  homepage_url?: string | null;
  public_contact?: string | null;
  review_payload?: Record<string, any>;
  builtin_key?: string | null;
  manual_override?: boolean;
  source_batch?: string | null;
  import_batch_id?: string | null;
  created_by?: string | null;
  updated_by?: string | null;
  source_origin?: string | null;
  source_origin_label?: string | null;
  submitted_by_username?: string | null;
  match_status?: string | null;
  mentor_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface CredentialStatus {
  configured: boolean;
  env_keys: string[];
  hint: string;
}

/** 管理端数据源（含凭证配置状态，不含凭证值）。 */
export interface AdminSourceItem {
  id: string;
  name: string;
  source_type: string;
  url: string;
  config: Record<string, any>;
  credential_env_keys: string[];
  credential_status: CredentialStatus;
  enabled: boolean;
  display_status: string;
  sync_enabled: boolean;
  interval_minutes: number;
  last_sync_at: string | null;
  last_success_at: string | null;
  last_sync_status: string;
  last_error_code: string | null;
  last_error_message: string | null;
  last_error_retryable: boolean;
  applicable_year: number | null;
  default_credibility: string;
  syncing?: boolean;
}

export interface SyncTaskItem {
  id: string;
  source_id: string;
  source_name?: string | null;
  source_type?: string | null;
  name: string;
  enabled: boolean;
  trigger_mode: string;
  interval_minutes: number;
  last_run_at: string | null;
  last_status: string;
  next_run_at: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface SyncRecordItem {
  id: string;
  task_id: string | null;
  source_id: string | null;
  source_name?: string | null;
  trigger_type: string;
  operator_admin_id?: string | null;
  started_at: string | null;
  finished_at: string | null;
  status: string;
  items_fetched: number;
  items_created: number;
  items_updated: number;
  items_unchanged: number;
  items_offline: number;
  items_skipped: number;
  summary: string;
  error_code: string | null;
  error_message: string | null;
  retryable: boolean;
  manual_action_hint: string | null;
}

export interface PublishRecordItem {
  id: string;
  user_id: string | null;
  publisher?: {
    user_id: string;
    username: string;
    student_no?: string | null;
    full_name?: string | null;
    college?: string | null;
    major?: string | null;
    vote_hash_status?: string;
    vote_hash_saved_at?: string | null;
    vote_hash_masked?: string | null;
  } | null;
  created_by_admin_id?: string | null;
  title: string;
  content_summary: string;
  content?: string;
  contact_note_masked: string | null;
  target_site_url: string;
  mode: string;
  mode_label: string;
  auto_submit?: boolean;
  status: string;
  status_label: string;
  external_url: string | null;
  receipt_code: string | null;
  result_message: string | null;
  error_code?: string | null;
  retryable?: boolean;
  confirmed_at: string | null;
  completed_at: string | null;
  user_receipt_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface AuditLogItem {
  id: string;
  actor_type: string;
  actor_id: string | null;
  actor_username: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  detail: Record<string, any>;
  created_at: string | null;
}

export interface SiteInfo {
  site_url: string;
  mode: 'manual' | 'api' | 'disabled';
  auto_submit: boolean;
  probed_at: string;
  capability_evidence_summary: string;
  instructions: string[];
  disclaimer: string;
  notice: string | null;
  /** 本轮返工新增可选字段：客户端内网页转接与历史探测记录降级标注。 */
  transfer_only?: boolean;
  transfer?: {
    target_url: string;
    notice?: string;
    fallback_actions?: string[];
  };
  degraded_notice?: string | null;
  evidence_status?: string;
}

export interface DraftPreview {
  record_id: string;
  title: string;
  content: string;
  content_summary: string;
  contact_note_masked: string | null;
  sensitive_warnings: string[];
  target_site_url: string;
  mode: string;
  record_mode: string;
  auto_submit: boolean;
  requires_confirmation: boolean;
  instructions: string[];
  disclaimer: string;
  notice: string | null;
  status: string;
  status_label: string;
}

export interface PublishConfirmResult {
  record: PublishRecordItem;
  result: string;
  auto_submitted: boolean;
  notice: string;
  instructions: string[];
  disclaimer: string;
  target_site_url: string;
  copy_content?: { title: string; content: string };
}

/** 飞书导出文件导入的逐行错误（最多返回前 50 条）。 */
export interface KnowledgeImportError {
  row: number;
  sheet?: string | null;
  message: string;
}

/** 知识条目 CSV/XLSX 导入结果。 */
export interface GenericImportResult {
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  errors: { row: number; reason: string }[];
  batch_id: string;
}

export interface ImportRecordItem {
  id: string;
  kind: 'mentor' | 'private_review';
  action: string;
  actor_username: string | null;
  created_at: string | null;
  detail: Record<string, any>;
}

export interface AdmissionsPullMeta {
  credentials_configured: boolean;
  enabled: boolean;
  base_url_configured?: boolean;
  last_run: {
    id: string;
    status: string;
    started_at: string | null;
    finished_at: string | null;
    summary: string;
    error_code: string | null;
    error_message: string | null;
    manual_action_hint: string | null;
    items_fetched?: number;
    items_created?: number;
    items_updated?: number;
    items_unchanged?: number;
    items_skipped?: number;
  } | null;
  counts: Record<string, number>;
  last_pull_at?: string | null;
  last_success_at?: string | null;
  last_status?: string;
  notice?: string | null;
  stale?: boolean;
}

export interface AdmissionsPullRun {
  id: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  items_fetched: number;
  items_created: number;
  items_updated: number;
  items_unchanged: number;
  items_skipped: number;
  error_code: string | null;
  error_message: string | null;
  retryable: boolean;
  manual_action_hint: string | null;
  summary: string;
}

export interface KnowledgeImportResult {
  source_id: string;
  source_name: string;
  filename: string;
  total_rows: number;
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  errors: KnowledgeImportError[];
}

/** 导师评价列表项（与“寻找目标导师”共用 /api/knowledge/mentors 数据源，include_reviews=1 附加 reviews）。 */
export interface MentorReviewSummary {
  id: string;
  review_no: number;
  reputation: string;
  source_name?: string | null;
  updated_date?: string | null;
  created_by?: string | null;
  created_at?: string | null;
  mentor_profile?: {
    profile_source?: string | null;
    summary?: string | null;
    lab?: string | null;
    recruitment_info?: string | null;
    recent_publications?: unknown;
  };
}

export interface MentorCatalogItem {
  id: string;
  mentor_id?: string;
  title: string;
  category?: string;
  applicable_year?: number | null;
  credibility?: string;
  credibility_label?: string;
  source?: { name?: string; url?: string | null; published_at?: string | null; note?: string | null };
  tags?: string[];
  data: {
    name: string;
    school: string;
    college?: string | null;
    title?: string | null;
    research_interests?: string[];
    lab?: string | null;
    recent_publications?: Array<Record<string, any>>;
    public_contact?: string | null;
    recruitment_info?: string | null;
    profile_source?: string | null;
    homepage_status?: string | null;
    homepage_source?: string | null;
    homepage_note?: string | null;
    summary?: string | null;
    notes?: string | null;
    direction?: string | null;
    record_origin?: string | null;
    missing_fields?: string[];
    [key: string]: any;
  };
  reviews?: MentorReviewSummary[];
  review_count?: number;
  match_status?: string;
  record_origin?: string | null;
}

/** 运营控制台经验分析（经验链接）管理条目。 */
export interface AdminExperienceLinkItem {
  id: string;
  title: string;
  url: string;
  source_name?: string | null;
  source_host?: string | null;
  summary?: string | null;
  updated_date?: string | null;
  tags?: string[];
  source_url?: string | null;
  link_label?: string | null;
  link_kind?: string | null;
  discovered_via?: string | null;
  source_note?: string | null;
  confidence_note?: string | null;
  display_status: string;
  display_status_label?: string;
  manual_override?: boolean;
  created_by?: string | null;
  updated_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  deleted_at?: string | null;
}

/** 院校评价两级目录：学校 → 学院。 */
export interface DepartmentFacetCollege {
  college: string;
  total: number;
  com_values: string[];
}

export interface DepartmentFacetSchool {
  school: string;
  total: number;
  colleges: DepartmentFacetCollege[];
}

export interface DepartmentFacets {
  total: number;
  school_count: number;
  schools: DepartmentFacetSchool[];
}

/** 院校评价卡片：在 CuratedLinkItem 基础上保证学校/院系/强弱 com/备注字段。 */
export interface DepartmentReviewItem extends CuratedLinkItem {
  school: string;
  college: string;
  note: string;
}
