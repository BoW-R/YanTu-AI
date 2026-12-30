/* 关于页内容与运营控制台关于管理数据契约：字段与后端 about_service 序列化保持一致。 */

export interface AboutAsset {
  present: boolean;
  mime: string | null;
  size: number | null;
  updated_at: string | null;
  data_url: string | null;
}

export interface AboutContentResponse {
  donation_text: string;
  payment_qr: AboutAsset;
  community_qr: AboutAsset;
  updated_at: string | null;
}

export interface AdminAboutItem extends AboutContentResponse {
  updated_by_username: string | null;
}

export interface AdminAboutResponse {
  item: AdminAboutItem;
}

export interface AdminAboutDeleteResponse extends AdminAboutResponse {
  removed: boolean;
}
