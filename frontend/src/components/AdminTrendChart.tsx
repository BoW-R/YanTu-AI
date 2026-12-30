/* 用户分析活跃趋势折线图：纯内联 SVG 绘制（无第三方图表库、无图片、无外链），
   提供可访问标题、悬停/聚焦数据提示与可读数据表。 */
import type { UserAnalysisTrendItem } from '../api/userAnalysisTypes';

interface AdminTrendChartProps {
  items: UserAnalysisTrendItem[];
}

const WIDTH = 760;
const HEIGHT = 250;
const PAD_LEFT = 44;
const PAD_RIGHT = 18;
const PAD_TOP = 20;
const PAD_BOTTOM = 36;

function formatDateLabel(value: string): string {
  return value.length >= 10 ? value.slice(5, 10) : value;
}

/** 活跃趋势折线图组件：展示每日去重活跃人数折线与坐标轴。 */
export default function AdminTrendChart({ items }: AdminTrendChartProps) {
  if (items.length === 0) {
    return <p className="muted">暂无活跃趋势数据。</p>;
  }
  const maxValue = Math.max(1, ...items.map((item) => item.active_users));
  const plotWidth = WIDTH - PAD_LEFT - PAD_RIGHT;
  const plotHeight = HEIGHT - PAD_TOP - PAD_BOTTOM;

  const tickValues = Array.from(
    new Set([0, 0.25, 0.5, 0.75, 1].map((ratio) => Math.round(maxValue * ratio)).concat(maxValue)),
  ).sort((a, b) => b - a);

  const xAt = (index: number) =>
    items.length === 1 ? PAD_LEFT + plotWidth / 2 : PAD_LEFT + (plotWidth * index) / (items.length - 1);
  const yAt = (value: number) => PAD_TOP + plotHeight - (Math.max(0, value) / maxValue) * plotHeight;

  const points = items.map((item, index) => ({ x: xAt(index), y: yAt(item.active_users), item, index }));
  const polyline = points.map((point) => `${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' ');
  const labelStep = items.length > 10 ? Math.ceil(items.length / 7) : 1;

  const summary = `活跃趋势折线图，共 ${items.length} 天，每日活跃人数最高 ${maxValue} 人`;

  return (
    <div className="admin-trend-chart">
      <div className="admin-trend-chart-canvas">
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          role="img"
          aria-label={summary}
          preserveAspectRatio="xMidYMid meet"
        >
          <title>{summary}</title>
          {tickValues.map((tick) => (
            <g key={`tick-${tick}`}>
              <line
                x1={PAD_LEFT}
                x2={WIDTH - PAD_RIGHT}
                y1={yAt(tick)}
                y2={yAt(tick)}
                className="admin-trend-grid"
              />
              <text x={PAD_LEFT - 8} y={yAt(tick) + 4} textAnchor="end" className="admin-trend-axis-label">
                {tick}
              </text>
            </g>
          ))}
          {points
            .filter((point) => point.index % labelStep === 0 || point.index === points.length - 1)
            .map((point) => (
              <text
                key={`x-label-${point.item.date}`}
                x={point.x}
                y={HEIGHT - 12}
                textAnchor="middle"
                className="admin-trend-axis-label"
              >
                {formatDateLabel(point.item.date)}
              </text>
            ))}
          <polyline points={polyline} className="admin-trend-line" fill="none" />
          {points.map((point) => {
            const collegeText = point.item.active_colleges.length
              ? point.item.active_colleges
                  .map((entry) => `${entry.college} ${entry.active_users} 人`)
                  .join('、')
              : '无';
            const tip = `${point.item.date} 活跃 ${point.item.active_users} 人（按天去重）· 活跃行为 ${point.item.active_behaviors} 次 · 活跃学院：${collegeText}`;
            return (
              <g key={point.item.date} tabIndex={0} className="admin-trend-point-group" aria-label={tip}>
                <circle cx={point.x} cy={point.y} r={4.5} className="admin-trend-point" />
                <title>{tip}</title>
              </g>
            );
          })}
        </svg>
      </div>
      <details className="trend-details">
        <summary>查看活跃趋势数据表</summary>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>日期</th>
                <th>活跃人数（按天去重）</th>
                <th>活跃行为数</th>
                <th>活跃学院</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.date}>
                  <td>{item.date}</td>
                  <td>{item.active_users}</td>
                  <td>{item.active_behaviors}</td>
                  <td>
                    {item.active_colleges.length
                      ? item.active_colleges
                          .map((entry) => `${entry.college}（${entry.active_users}）`)
                          .join('、')
                      : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}
