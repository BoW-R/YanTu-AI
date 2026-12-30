/* 精选链接兼容页面：合并入知识库中心后仅作为“评价”视图的兼容入口。 */
import KnowledgeHub from './KnowledgeHub';

export default function CuratedLinks() {
  return <KnowledgeHub initialTab="reviews" />;
}
