/* 目标院校结构化展示：中文标签分项与分组层级，院校名称拆分标签，空值与解析失败显示中文兜底；
   所有内容均通过 React 纯文本节点输出，不渲染 HTML，不暴露英文字段名或原始 JSON。 */
import { resolveTargetSchoolInfo } from '../utils/targetSchool';

interface TargetSchoolInfoProps {
  targetSchool?: unknown;
  targetSchools?: unknown;
  status?: string;
}

const PREFERENCE_FIELDS = [
  { key: 'direction', label: '方向' },
  { key: 'advisor', label: '导师' },
  { key: 'degree', label: '学位' },
] as const;

/** 目标院校信息面板：列表卡片与投稿详情共用。 */
export default function TargetSchoolInfo({ targetSchool, targetSchools, status }: TargetSchoolInfoProps) {
  const info = resolveTargetSchoolInfo({ targetSchool, targetSchools, status });

  return (
    <section className="target-school-panel" aria-label="目标院校信息">
      <div className="target-school-head">
        <h4>目标院校</h4>
      </div>

      {info.status === 'invalid' ? (
        <p className="target-school-notice" role="note">
          {info.notice || '目标院校信息格式异常，暂无法展示'}
        </p>
      ) : info.status === 'empty' ? (
        <p className="target-school-empty">暂无目标院校信息</p>
      ) : (
        <div className="target-school-groups">
          <div className="target-school-primary">
            <div className="target-school-group-label">院校与层次</div>
            <dl className="target-school-primary-grid">
              <div className="target-school-field target-school-field-names">
                <dt>院校名称</dt>
                <dd>
                  {info.names.length > 0 ? (
                    <ul className="target-school-chips" aria-label="目标院校名称列表">
                      {info.names.map((name, index) => (
                        <li className="target-school-chip" key={`${name}-${index}`}>
                          {name}
                        </li>
                      ))}
                      {info.extraNameCount > 0 && (
                        <li className="target-school-chip target-school-chip-more">
                          等 {info.extraNameCount} 所
                        </li>
                      )}
                    </ul>
                  ) : (
                    <span className="target-school-placeholder">—</span>
                  )}
                </dd>
              </div>
              <div className="target-school-field">
                <dt>院校层次</dt>
                <dd>
                  {info.tier ? (
                    <span className="target-school-tier">{info.tier}</span>
                  ) : (
                    <span className="target-school-placeholder">—</span>
                  )}
                </dd>
              </div>
            </dl>
          </div>

          <div className="target-school-secondary">
            <div className="target-school-group-label">申请偏好</div>
            <dl className="target-school-fields">
              {PREFERENCE_FIELDS.map((field) => {
                const value = info[field.key];
                return (
                  <div className="target-school-field" key={field.key}>
                    <dt>{field.label}</dt>
                    <dd>
                      {value ? value : <span className="target-school-placeholder">—</span>}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </div>
        </div>
      )}
    </section>
  );
}
