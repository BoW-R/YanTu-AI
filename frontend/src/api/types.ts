/* 前后端共享数据契约类型：用户/认证、首页快捷入口与提示、进度、meta、引用、档案、
   对话消息、知识条目与服务响应；与后端 Pydantic schema 字段保持一致。 */
export interface User {
  id: string;
  username: string;
  created_at: string;
  student_no?: string | null;
  full_name?: string | null;
  college?: string | null;
  major?: string | null;
  requires_profile_completion?: boolean;
  missing_required_fields?: string[];
}

/** 注册请求：学号、学院、专业、姓名、用户名、密码六字段齐全。 */
export interface RegisterPayload {
  username: string;
  password: string;
  student_no: string;
  full_name: string;
  college: string;
  major: string;
}

/** 老用户学籍补齐请求：仅学号、学院、专业、姓名。 */
export interface CompleteProfilePayload {
  student_no: string;
  full_name: string;
  college: string;
  major: string;
}

export interface AuthResponse {
  token: string;
  user: User;
}

export interface QuickEntry {
  key: string;
  title: string;
  subtitle: string;
  mode: string;
  icon: string;
  target: string;
  service?: string;
}

export interface QuickPrompt {
  id: string;
  group: string;
  text: string;
  mode: string;
  service: string;
  auto_send: boolean;
}

export interface ProgressChecklistEntry {
  key: string;
  label: string;
  checked: boolean;
}

export interface ProgressMaterialSlot {
  key: string;
  label: string;
  accepted_extensions: string[];
  max_size_bytes: number;
}

export interface ProgressMaterialItem {
  id: string;
  slot: string;
  original_filename: string;
  size_bytes: number;
  mime_type: string;
  note: string;
  created_at: string | null;
  download_url: string;
  preview_url?: string;
  delete_allowed: boolean;
}

export interface ProgressItem {
  key: string;
  title: string;
  status: string;
  status_label: string;
  summary: string;
  guidance?: string;
  checklist?: ProgressChecklistEntry[];
  checklist_state?: Record<string, boolean>;
  material_slots?: ProgressMaterialSlot[];
  materials?: ProgressMaterialItem[];
  updated_at: string | null;
}

export interface ProgressPayload {
  items: ProgressItem[];
  completed: number;
  total: number;
}

/** 服务统一 meta 契约：degraded=true 表示未配置模型或上游失败已降级为本地知识库生成，
 * fallback_reason 取 not_configured / upstream_error / timeout，notice 为面向用户提示。
 */
export interface Meta {
  provider?: string;
  model?: string | null;
  degraded?: boolean;
  fallback_reason?: string | null;
  notice?: string | null;
  data_snapshot_at?: string;
  truncated_context?: boolean;
  credibility_adjusted?: boolean;
  probability_adjusted?: boolean;
}

export interface HomeData {
  welcome: string;
  quick_entries: QuickEntry[];
  quick_prompts: QuickPrompt[];
  progress: ProgressPayload;
  meta: Meta & { llm_configured: boolean; current_year?: number };
}

/** 引用条目：包含来源名称/链接、适用年份、可信度代码与中文标记及信度说明。 */
export interface Citation {
  data_id?: string | null;
  title?: string;
  category?: string;
  year?: number | null;
  source?: { name?: string; url?: string | null };
  credibility?: string;
  credibility_label?: string;
  confidence_note?: string;
}

/** 学生档案 12 项画像字段（含动态经历列表）；字段可为 null，列表为空数组。 */
export interface ProfileData {
  undergrad_school: string | null;
  college: string | null;
  major: string | null;
  grade: string | null;
  enrollment_year: number | null;
  gpa: number | null;
  gpa_scale: number | null;
  rank_percent: number | null;
  rank_text: string | null;
  cet4: number | null;
  cet6: number | null;
  research_experiences: Array<Record<string, string>>;
  publications: Array<Record<string, string>>;
  competitions: Array<Record<string, string>>;
  projects_internships: Array<Record<string, string>>;
  interests: string[];
  target_schools: string[];
  target_regions: string[];
  extra_notes: string | null;
  updated_at?: string | null;
}

export interface ProfileResponse {
  profile: ProfileData | null;
  completeness: number;
  missing_fields: string[];
  progress?: ProgressPayload;
}

/** 对话动作：结构化服务完成后可跳转到对应客户端完整功能页，不自动代替用户提交任何写操作。 */
export interface ChatAction {
  kind: string;
  service: string;
  route: string;
  label: string;
}

/** 对话消息：助手消息携带 mode、citations、credibility_flags、meta 与可跳转功能动作。 */
export interface ChatMessage {
  id: string;
  role: string;
  content: string;
  mode?: string | null;
  citations?: Citation[];
  credibility_flags?: string[];
  meta?: Meta;
  actions?: ChatAction[];
  created_at?: string;
}

export interface ConversationSummary {
  id: string;
  title: string;
  mode: string;
  created_at: string;
  updated_at: string;
}

export interface ChatResponse {
  conversation_id: string;
  user_message: ChatMessage;
  assistant_message: ChatMessage;
  meta: Meta;
  actions?: ChatAction[];
}

export interface ServiceResponse {
  meta: Meta;
  citations: Citation[];
  credibility_flags: string[];
  [key: string]: unknown;
}

/** 知识库统一包装：含 category、applicable_year、credibility/credibility_label、
 * credibility_note、source、tags 与原始 data；用于政策/院校/夏令营/导师列表展示。
 * 导师总表允许空字段（college/title/profile_source 等可为 null，research_interests 可空数组）。
 */
export interface KnowledgeItem {
  id: string;
  title: string;
  category: string;
  applicable_year: number | null;
  credibility: string;
  credibility_label: string;
  credibility_note: string;
  source: { name: string; url?: string | null; published_at?: string | null; note?: string | null };
  tags: string[];
  updated_at: string;
  mentor_id?: string;
  review_count?: number;
  record_origin?: string | null;
  data: Record<string, any>;
}

export interface ListResponse<T> {
  items: T[];
  total: number;
}
