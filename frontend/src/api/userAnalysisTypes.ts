/* 运营控制台用户分析接口响应类型：与后端 services/user_analysis_service.py 字段保持一致。 */

export interface UserAnalysisRange {
  period: string;
  start_date: string;
  end_date: string;
  days: number;
  timezone: string;
}

export interface UserAnalysisFilters {
  college: string | null;
  available_colleges: string[];
}

export interface UserAnalysisPeriod {
  active_users: number;
  active_behaviors: number;
  behaviors_per_student: number | null;
  avg_daily_active_users: number | null;
  students_total: number;
  completed_students: number;
  incomplete_students: number;
}

export interface UserAnalysisActiveCollege {
  college: string;
  active_users: number;
}

export interface UserAnalysisTrendItem {
  date: string;
  active_users: number;
  active_behaviors: number;
  active_colleges: UserAnalysisActiveCollege[];
}

export interface UserAnalysisTrend {
  unit: string;
  days: number;
  average_daily_active_users: number | null;
  items: UserAnalysisTrendItem[];
}

export interface UserAnalysisRankingItem {
  rank: number;
  user_id: string;
  username: string;
  full_name: string | null;
  student_no: string | null;
  college: string | null;
  major: string | null;
  active_behaviors: number;
  active_days: number;
  last_active_at: string | null;
}

export interface UserAnalysisRanking {
  sort: 'desc' | 'asc';
  limit: number;
  items: UserAnalysisRankingItem[];
}

export interface UserAnalysisCollegeRow {
  college: string | null;
  display_name: string;
  is_unknown: boolean;
  student_count: number;
  active_users: number;
  active_rate: number | null;
  active_behaviors: number;
  avg_behaviors: number | null;
}

export interface UserAnalysisColleges {
  total: number;
  items: UserAnalysisCollegeRow[];
}

export interface UserAnalysisResponse {
  generated_at: string;
  range: UserAnalysisRange;
  filters: UserAnalysisFilters;
  definitions: Record<string, string>;
  period: UserAnalysisPeriod;
  trend: UserAnalysisTrend;
  ranking: UserAnalysisRanking;
  colleges: UserAnalysisColleges;
}
