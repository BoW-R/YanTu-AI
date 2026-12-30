/* 运营控制台纯展示图表组件：全部使用 CSS 与真实数值渲染，不引入图表库、图片或外部资源。 */
export type AdminTone = 'blue' | 'orange' | 'green' | 'neutral';

export interface AdminDistributionDatum {
  key?: string;
  label: string;
  value: number;
  color?: AdminTone;
}

interface AdminDistributionBarsProps {
  data: AdminDistributionDatum[];
  emptyText?: string;
}

/** 横向分布条：按传入真实数值计算占比，总数为 0 或空数组时不渲染图形。 */
export function AdminDistributionBars({ data, emptyText }: AdminDistributionBarsProps) {
  const safe = data.map((item) => ({ ...item, value: Math.max(0, Number(item.value) || 0) }));
  const total = safe.reduce((sum, item) => sum + item.value, 0);
  if (total <= 0) {
    return emptyText ? <p className="muted">{emptyText}</p> : null;
  }
  return (
    <div className="admin-dist-bars">
      {safe.map((item) => {
        const percent = (item.value / total) * 100;
        return (
          <div className="admin-dist-row" key={item.key || item.label}>
            <span className="admin-dist-label">{item.label}</span>
            <div className="admin-dist-track">
              <span
                className={`admin-dist-fill admin-tone-bg-${item.color || 'blue'}`}
                style={{ width: `${Math.max(item.value > 0 ? 2 : 0, percent)}%` }}
              />
            </div>
            <span className="admin-dist-value">{item.value}</span>
          </div>
        );
      })}
    </div>
  );
}

export interface AdminHealthSegment {
  label: string;
  value: number;
  color: AdminTone;
}

interface AdminHealthBarProps {
  segments: AdminHealthSegment[];
}

/** 数据源健康占比条：仅使用真实计数，总数为 0 时不渲染。 */
export function AdminHealthBar({ segments }: AdminHealthBarProps) {
  const safe = segments.map((item) => ({ ...item, value: Math.max(0, Number(item.value) || 0) }));
  const total = safe.reduce((sum, item) => sum + item.value, 0);
  if (total <= 0) return null;
  return (
    <div className="admin-health">
      <div className="admin-health-bar" aria-hidden="true">
        {safe
          .filter((item) => item.value > 0)
          .map((item) => (
            <span
              key={item.label}
              className={`admin-health-seg admin-tone-bg-${item.color}`}
              style={{ width: `${(item.value / total) * 100}%` }}
            />
          ))}
      </div>
      <div className="admin-health-legend">
        {safe.map((item) => (
          <span className="admin-health-legend-item" key={item.label}>
            <i className={`admin-dist-swatch admin-tone-bg-${item.color}`} aria-hidden="true" />
            {item.label} {item.value}
          </span>
        ))}
      </div>
    </div>
  );
}
