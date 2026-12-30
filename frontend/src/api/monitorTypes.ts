/* 运营监控接口响应类型：与后端 services/monitor_service.py 字段保持一致。 */

export interface MonitorSummary {
  generated_at: string;
  window: { today_start_utc: string; now_utc: string };
  users: {
    total: number;
    new_today: number;
    new_7d: number;
    new_30d: number;
    with_profile: number;
    with_conversation: number;
    with_service_run: number;
    active_7d: number;
    active_30d: number;
  };
  usage: {
    conversations_total: number;
    messages_total: number;
    service_runs_total: number;
    service_runs_by_service: Record<string, number>;
  };
  content: {
    entries_total: number;
    entries_visible: number;
    curated_links_total: number;
    curated_links_visible: number;
    sources_total: number;
    sources_enabled: number;
    sources_failed: number;
  };
  operations: {
    sync_tasks_total: number;
    sync_tasks_enabled: number;
    sync_records_total: number;
    sync_records_failed: number;
    sync_records_last_7d: number;
    publish_records_total: number;
    publish_records_pending_manual: number;
    publish_records_recorded_manual: number;
    audit_logs_total: number;
    admin_users_total: number;
    admin_users_active: number;
  };
  config_flags: {
    llm_configured: boolean;
    vote_explore_enabled: boolean;
    runtime_config_secret_configured_count: number;
  };
  definitions: Record<string, string>;
}

export interface MonitorUserItem {
  id: string;
  username: string;
  student_no?: string | null;
  full_name?: string | null;
  college?: string | null;
  major?: string | null;
  created_at: string | null;
  updated_at?: string | null;
  has_profile: boolean;
  conversation_count: number;
  message_count: number;
  service_run_count: number;
  last_active_at: string | null;
  vote_hash_status?: 'saved' | 'missing' | 'none';
  vote_hash_saved_at?: string | null;
  vote_hash_masked?: string | null;
}

export interface MonitorUserPage {
  items: MonitorUserItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface MonitorTrendItem {
  date: string;
  new_users: number;
  active_users: number;
  messages: number;
  service_runs: number;
}

export interface MonitorTrends {
  days: number;
  items: MonitorTrendItem[];
}
