/* 保研定位合并页：默认在平台页内提供站点账号 Hash 登录/一键注册、定位投稿列表与互动，
   不再内嵌目标站点网页 iframe；页面不包含任何图片元素。 */
import VoteExplore from './VoteExplore';

/** 保研定位页面壳：直接渲染页内保研定位内容（/help-publish 重定向到此页）。 */
export default function PositioningHub() {
  return <VoteExplore />;
}
