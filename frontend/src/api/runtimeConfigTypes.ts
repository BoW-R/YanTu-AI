/* 运行配置接口响应类型：密钥类配置仅含 configured/source，不包含任何值。 */

export type RuntimeConfigValue = string | number | boolean | null;

export interface RuntimeConfigItem {
  key: string;
  label: string;
  type: string;
  secret: boolean;
  configured: boolean;
  value: RuntimeConfigValue;
  source: string;
  env_key: string;
  writeable: boolean;
  restart_required: boolean;
  updated_at: string | null;
  updated_by: string | null;
  hint?: string;
}

export interface RuntimeConfigGroup {
  id: string;
  label: string;
  items: RuntimeConfigItem[];
}

export interface RuntimeConfigView {
  groups: RuntimeConfigGroup[];
  encryption: { ready: boolean; mode: string };
  server_time: string;
}

export interface RuntimeConfigUpdateResult {
  ok: boolean;
  updated_keys: string[];
  cleared_keys: string[];
  restart_required_keys: string[];
  warnings: string[];
  config: RuntimeConfigView;
}
