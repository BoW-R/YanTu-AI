/* 背景评估交互式图表：纯 SVG/CSS 实现，支持悬停/点击查看维度详情，不依赖第三方图表库。 */
import { useState } from 'react';
import { resolveLevelLabel } from '../utils/assessment';
import type { RadarPoint } from './AssessmentRadar';

export interface DimensionDetail {
  key: string;
  label: string;
  score: number;
  level?: string;
  band?: string;
  level_label?: string;
  summary?: string;
  evidence?: string[];
}

/** 维度条形图：悬停/点击高亮对应维度并展示摘要。 */
export function DimensionBars({ points, details = [] }: { points: RadarPoint[]; details?: DimensionDetail[] }) {
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const point = points.find((item) => (item.key || item.label) === activeKey) || points[0];
  const detail = details.find((item) => (item.key || item.label) === (point?.key || point?.label));
  if (!points.length) return null;
  return (
    <div className="interactive-bars">
      <div className="interactive-bars-list">
        {points.map((item, index) => {
          const key = item.key || item.label || String(index);
          const score = Math.max(0, Math.min(100, Number(item.score) || 0));
          const active = (point?.key || point?.label) === key;
          const itemDetail = details.find((entry) => (entry.key || entry.label) === key);
          const labelText = resolveLevelLabel(item.level, item.level_label || itemDetail?.level_label);
          return (
            <button
              key={key}
              type="button"
              className={`interactive-bar-row ${active ? 'is-active' : ''}`}
              onMouseEnter={() => setActiveKey(key)}
              onFocus={() => setActiveKey(key)}
              onClick={() => setActiveKey(key)}
              aria-pressed={active}
              title={`${item.label}：${Math.round(score)} 分${labelText ? `（等级：${labelText}）` : ''}`}
            >
              <span className="interactive-bar-label">
                {item.label}
                {labelText && <em>{labelText}</em>}
              </span>
              <span className="interactive-bar-track">
                <span className="interactive-bar-fill" style={{ width: `${score}%` }} />
                <span className="interactive-bar-score">{Math.round(score)}</span>
              </span>
            </button>
          );
        })}
      </div>
      {point && (
        <div className="interactive-bar-detail" aria-live="polite">
          <strong>
            {point.label} · {Math.round(Number(point.score) || 0)} 分
            {(detail?.level_label || point.level_label || point.level) && (
              ` · 等级：${resolveLevelLabel(point.level, point.level_label || detail?.level_label)}`
            )}
          </strong>
          <p>{detail?.summary || '暂无维度说明'}</p>
          {detail?.evidence && detail.evidence.length > 0 && (
            <ul className="small-list">
              {detail.evidence.slice(0, 3).map((line, idx) => <li key={idx}>{line}</li>)}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** 综合评分环形图：展示 0-100 定性评分，鼠标悬停/点击显示说明。 */
export function ScoreRing({ score, label = '综合评分', hint = '定性参考，不代表录取概率' }: { score?: number; label?: string; hint?: string }) {
  const [open, setOpen] = useState(false);
  if (score === undefined || score === null || Number.isNaN(Number(score))) return null;
  const value = Math.max(0, Math.min(100, Number(score)));
  const radius = 62;
  const circumference = 2 * Math.PI * radius;
  const dash = (circumference * value) / 100;
  const tone = value >= 85 ? 'excellent' : value >= 70 ? 'good' : value >= 55 ? 'medium' : 'weak';
  return (
    <button
      type="button"
      className={`score-ring-card tone-${tone} ${open ? 'is-open' : ''}`}
      onClick={() => setOpen((prev) => !prev)}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      aria-label={`${label} ${Math.round(value)} 分`}
      title={hint}
    >
      <svg viewBox="0 0 160 160" className="score-ring-svg" role="img" aria-hidden="true">
        <circle cx="80" cy="80" r={radius} className="score-ring-bg" />
        <circle
          cx="80"
          cy="80"
          r={radius}
          className="score-ring-value"
          strokeDasharray={`${dash} ${circumference - dash}`}
          transform="rotate(-90 80 80)"
        />
      </svg>
      <span className="score-ring-text">
        <strong>{Math.round(value)}</strong>
        <small>{label}</small>
      </span>
    </button>
  );
}
