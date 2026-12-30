/* 背景评估雷达图：使用纯 SVG 绘制五维能力雷达，无第三方图表依赖。 */
import { useState, type ReactNode } from 'react';
import { resolveLevelLabel } from '../utils/assessment';

export interface RadarPoint {
  key?: string;
  label: string;
  score: number;
  level?: string;
  band?: string;
  level_label?: string;
}

interface Props {
  points: RadarPoint[];
}

const VIEW_WIDTH = 380;
const VIEW_HEIGHT = 310;
const CENTER_X = 190;
const CENTER_Y = 148;
const RADIUS = 105;

function polarPoint(index: number, total: number, ratio: number): [number, number] {
  const angle = -Math.PI / 2 + (index * 2 * Math.PI) / Math.max(total, 1);
  return [CENTER_X + RADIUS * ratio * Math.cos(angle), CENTER_Y + RADIUS * ratio * Math.sin(angle)];
}

function polygonPoints(values: number[], total: number): string {
  return values.map((value, index) => polarPoint(index, total, Math.max(0, Math.min(1, value))).join(',')).join(' ');
}

/** 五维能力雷达图组件。 */
export default function AssessmentRadar({ points }: Props) {
  const [activeIndex, setActiveIndex] = useState<number | null>(null);
  if (!points.length) return null;
  const total = points.length;
  const activePoint = activeIndex !== null ? points[activeIndex] : points[0];
  const rings = [0.25, 0.5, 0.75, 1];
  const dataValues = points.map((point) => Math.max(0, Math.min(100, Number(point.score) || 0)) / 100);
  const dataPolygon = polygonPoints(dataValues, total);
  const dataCoordinates = dataValues.map((value, index) => polarPoint(index, total, value));
  const labels: ReactNode[] = points.map((point, index) => {
    const [x, y] = polarPoint(index, total, 1.16);
    const anchor = x < CENTER_X - 8 ? 'end' : x > CENTER_X + 8 ? 'start' : 'middle';
    return (
      <text key={`label-${point.key || index}`} x={x} y={y} textAnchor={anchor} className="radar-label">
        {point.label}
      </text>
    );
  });
  return (
    <div className="assessment-radar-wrap">
      <svg viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`} role="img" aria-label="背景评估雷达图" className="assessment-radar-svg">
        <title>背景评估雷达图</title>
        {rings.map((ring) => (
          <polygon
            key={`ring-${ring}`}
            points={polygonPoints(Array.from({ length: total }, () => ring), total)}
            className="radar-grid"
          />
        ))}
        {points.map((point, index) => {
          const [x, y] = polarPoint(index, total, 1);
          return <line key={`axis-${point.key || index}`} x1={CENTER_X} y1={CENTER_Y} x2={x} y2={y} className="radar-axis" />;
        })}
        <polygon points={dataPolygon} className="radar-data" />
        {dataCoordinates.map(([x, y], index) => {
          const point = points[index];
          const score = Math.round(Number(point.score) || 0);
          const active = activeIndex === index;
          return (
            <circle
              key={`point-${index}`}
              cx={x}
              cy={y}
              r={active ? 6 : 4}
              className={`radar-point ${active ? 'is-active' : ''}`}
              tabIndex={0}
              role="button"
              aria-label={`${point.label} ${score} 分`}
              onMouseEnter={() => setActiveIndex(index)}
              onFocus={() => setActiveIndex(index)}
              onClick={() => setActiveIndex(index)}
            />
          );
        })}
        {labels}
      </svg>
      <div className="radar-caption">
        {points.map((point, index) => (
          <button
            type="button"
            key={point.key || point.label}
            className={`radar-caption-item ${activeIndex === index ? 'is-active' : ''}`}
            onMouseEnter={() => setActiveIndex(index)}
            onFocus={() => setActiveIndex(index)}
            onClick={() => setActiveIndex(index)}
          >
            {point.label} {Math.round(Number(point.score) || 0)} 分
          </button>
        ))}
      </div>
      {activePoint && (
        <div className="radar-tooltip" aria-live="polite">
          <strong>{activePoint.label}：{Math.round(Number(activePoint.score) || 0)} 分</strong>
          {(activePoint.level_label || activePoint.level) && (
            <span className="radar-tooltip-level">等级：{resolveLevelLabel(activePoint.level, activePoint.level_label)}</span>
          )}
        </div>
      )}
    </div>
  );
}
