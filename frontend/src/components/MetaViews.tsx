/* 来源展示组件：DegradedBanner 保留导出但学生端不再展示模型/降级说明；
   CitationsList 展示每条引用的标题、适用年份、来源链接（有链接时整条可点击打开官网）与可见 URL。 */
import type { Meta } from '../api/types';
import { safeHttpUrl } from '../utils/url';
import ExternalCardLink from './ExternalCardLink';

/** 降级横幅：学生端不再展示模型配置或降级说明，保留导出以兼容既有引用。 */
export default function DegradedBanner(_props: { meta?: Meta | null; notice?: string | null }) {
  return null;
}

/** 引用来源列表：展示条目标题、适用年份、来源名称与可见链接地址；有合法链接时整条可点击打开官网。 */
export function CitationsList({ citations = [] }: { citations?: any[] }) {
  if (!citations.length) {
    return <p className="muted small">暂无引用来源。</p>;
  }
  return (
    <ul className="citations-list">
      {citations.map((citation, index) => {
        const source = citation.source || {};
        const sourceUrl = safeHttpUrl(source.url);
        return (
          <li key={`${citation.data_id || index}-${index}`} className="citation-item-wrap">
            <ExternalCardLink
              href={sourceUrl}
              className="citation-item"
              ariaLabel={`打开来源：${citation.title || '未命名条目'}`}
            >
              <div className="citation-head">
                <strong>{citation.title || '未命名条目'}</strong>
              </div>
              <div className="citation-meta">
                <span>适用年份：{citation.year ?? '未标注'}</span>
                <span>来源：{source.name || sourceUrl || '未注明'}</span>
              </div>
              {sourceUrl && <span className="card-url-text">{sourceUrl}</span>}
            </ExternalCardLink>
          </li>
        );
      })}
    </ul>
  );
}
