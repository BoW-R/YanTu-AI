/* 学生反馈与运营控制台反馈管理数据契约：字段与后端 feedback_service 序列化保持一致。 */

/** 反馈处理状态数据层枚举（展示文案由后端 status_label 提供）。 */
export type FeedbackStatus = 'pending' | 'in_progress' | 'resolved' | 'closed';

export interface FeedbackImage {
  id?: string | null;
  original_name?: string | null;
  mime?: string | null;
  size?: number | null;
  data_url?: string;
}

export interface FeedbackItem {
  id: string;
  content: string;
  status: FeedbackStatus | string;
  status_label: string;
  is_resolved: boolean;
  admin_note: string | null;
  created_at: string | null;
  updated_at: string | null;
  handled_at: string | null;
  resolved_at: string | null;
  images?: FeedbackImage[];
}

export interface FeedbackListResponse {
  items: FeedbackItem[];
  total: number;
}

export interface AdminFeedbackItem extends FeedbackItem {
  user_id: string;
  username: string | null;
  student_no: string | null;
  full_name: string | null;
  handled_by_username: string | null;
}

export interface AdminFeedbackListResponse {
  items: AdminFeedbackItem[];
  total: number;
  page: number;
  page_size: number;
}
