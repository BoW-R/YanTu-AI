/* 首页：加载 /api/home 后展示欢迎语、六个快捷入口、十个快捷提问与六个保研进度概览项。 */
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { apiFetch, ApiError } from '../api/client';
import type { HomeData, QuickPrompt } from '../api/types';
import Icon, { entryIconName } from '../components/Icon';

const WELCOME_BREAK = '你好，我是研途智策。';
const PROMO_VIDEO_FILE = '研途智策_UI交互动画宣发_1080P.mp4';
const PROMO_COVER_FILE = '研途智策_UI交互动画宣发_封面.jpg';

function promoMediaUrl(filename: string): string {
  const base = (import.meta.env.BASE_URL || '/').replace(/\/$/, '');
  return `${base}/media/promo/${encodeURIComponent(filename)}`;
}

const PROMO_VIDEO_SRC = promoMediaUrl(PROMO_VIDEO_FILE);
const PROMO_COVER_SRC = promoMediaUrl(PROMO_COVER_FILE);

/** 将欢迎语在固定问候语后拆为两行；没有该前缀时保留完整文本。 */
function splitWelcome(text: string): { first: string; rest: string } {
  const source = (text || '').trim();
  const index = source.indexOf(WELCOME_BREAK);
  if (index < 0) return { first: source, rest: '' };
  const end = index + WELCOME_BREAK.length;
  return { first: source.slice(0, end).trim(), rest: source.slice(end).trim() };
}

/** 首页组件：
 * - 六个快捷入口由后端 quick_entries 提供并映射到 /profile、/positioning、/admissions、/policy、/mentors、/email；
 * - 十个快捷提问 qp01-qp10 中 qp09（auto_send=false）跳转导师页提示先选导师，其余跳到 /chat 并自动发送；
 * - 展示六个保研进度概览项。
 */
export default function Home() {
  const navigate = useNavigate();
  const [data, setData] = useState<HomeData | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [typedLength, setTypedLength] = useState(0);

  useEffect(() => {
    document.title = '首页 · 研途智策';
    let cancelled = false;
    apiFetch<HomeData>('/home')
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof ApiError ? err.message : '加载首页失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 快捷提问映射：auto_send=true 进入对话页并自动发送；qp09 等需先选导师的提示跳转导师页
  const handlePrompt = (prompt: QuickPrompt) => {
    if (prompt.auto_send) {
      navigate(`/chat?mode=${encodeURIComponent(prompt.mode)}&prompt=${encodeURIComponent(prompt.text)}&auto=1`);
    } else {
      navigate(`/mentors?prompt=${encodeURIComponent(prompt.text)}&mode=mentor`);
    }
  };

  const welcomeParts = splitWelcome(data?.welcome || '');

  // 每次进入首页（含重新登录）逐字显示问候语后半段，完成后保留完整文本。
  useEffect(() => {
    if (!welcomeParts.rest) {
      setTypedLength(0);
      return;
    }
    setTypedLength(0);
    let cursor = 0;
    const timer = window.setInterval(() => {
      cursor += 1;
      setTypedLength(cursor);
      if (cursor >= welcomeParts.rest.length) window.clearInterval(timer);
    }, 24);
    return () => window.clearInterval(timer);
  }, [welcomeParts.rest]);

  if (loading) return <div className="page-loading">正在加载首页…</div>;
  if (error) return <div className="alert alert-error">{error}</div>;
  if (!data) return null;

  return (
    <div className="page home-page">
      <section className="hero">
        <div className="hero-orbs" aria-hidden="true">
          <span className="hero-orb hero-orb-one" />
          <span className="hero-orb hero-orb-two" />
        </div>
        <div className="hero-inner">
          <div className="hero-copy">
            <div className="hero-badge">苏州大学本科生保研规划</div>
            <h1 className="hero-title" aria-label={data.welcome}>
              <span className="hero-title-first">{welcomeParts.first}</span>
              {welcomeParts.rest && (
                <>
                  <br />
                  <span className="hero-title-rest">
                    {welcomeParts.rest.slice(0, typedLength)}
                    <span className={`typing-caret ${typedLength >= welcomeParts.rest.length ? 'is-complete' : ''}`} aria-hidden="true" />
                  </span>
                </>
              )}
              <span className="sr-only">{data.welcome}</span>
            </h1>
            <p className="hero-sub">
              覆盖保研背景评估、苏大推免政策咨询、院校定位、夏令营/预推免查询、导师匹配与套磁邮件草稿，并持续记录你的保研准备进度。
            </p>
          </div>
        </div>
      </section>

      <section className="section home-promo-section" aria-labelledby="home-promo-title">
        <div className="section-head">
          <div>
            <h2 id="home-promo-title">研途智策 · UI 交互动画</h2>
            <p className="muted">45 秒快速了解从背景评估到套磁辅导的完整保研规划体验。</p>
          </div>
          <span className="home-promo-badge">1080P · 45 秒</span>
        </div>
        <div className="home-promo-frame">
          <video
            className="home-promo-video"
            controls
            preload="metadata"
            poster={PROMO_COVER_SRC}
            playsInline
            aria-label="研途智策 UI 交互动画宣发视频"
          >
            <source src={PROMO_VIDEO_SRC} type="video/mp4" />
            您的浏览器暂不支持视频播放，请使用下方“打开原始视频”链接观看。
          </video>
        </div>
        <div className="home-promo-foot">
          <span>研途智策_UI交互动画宣发_1080P.mp4</span>
          <a href={PROMO_VIDEO_SRC} target="_blank" rel="noopener noreferrer">打开原始视频</a>
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2>我能帮你做什么</h2>
          <p className="muted">六个快捷入口，直接进入对应任务</p>
        </div>
        {/* 六个快捷入口：由后端 home_content.QUICK_ENTRIES 定义，点击进入对应功能页 */}
        <div className="quick-entries">
          {data.quick_entries.map((entry) => (
            <Link key={entry.key} to={entry.target} className="entry-card" data-entry-key={entry.key}>
              <span className="entry-icon" aria-hidden="true">
                <Icon name={entryIconName(entry.key, entry.mode)} />
              </span>
              <div>
                <h3>{entry.title}</h3>
                <p>{entry.subtitle}</p>
              </div>
              <span className="entry-arrow">→</span>
            </Link>
          ))}
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2>常用提问</h2>
          <p className="muted">十个高频场景，点击即可开始多轮对话</p>
        </div>
        {/* 十个快捷提问：展示分组与是否直接询问，点击后按 auto_send 路由 */}
        <div className="quick-prompts">
          {data.quick_prompts.map((prompt) => (
            <button key={prompt.id} className="prompt-card" onClick={() => handlePrompt(prompt)} data-prompt-id={prompt.id}>
              <div className="prompt-group-row">
                <span className="prompt-group">{prompt.group}</span>
                <span className="prompt-tag">{prompt.auto_send ? '直接询问' : '选择导师后分析'}</span>
              </div>
              <p>{prompt.text}</p>
            </button>
          ))}
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2>我的保研进度</h2>
          <Link to="/progress" className="link-more">
            管理全部进度 →
          </Link>
        </div>
        <div className="progress-summary-card">
          <div className="progress-overview">
            <strong>
              {data.progress.completed} / {data.progress.total}
            </strong>
            <span>项已完成</span>
          </div>
          <ul className="progress-mini-list">
            {data.progress.items.map((item) => (
              <li key={item.key}>
                <Link to="/progress" className="progress-mini-item">
                  <span className={`status-dot status-${item.status}`} />
                  <span className="progress-mini-title">{item.title}</span>
                  <span className={`status-pill status-${item.status}`}>{item.status_label}</span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      </section>
    </div>
  );
}
