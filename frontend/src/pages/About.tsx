/* 关于页：展示运营控制台维护的社群群聊二维码、收款码与打赏说明；无图时显示中性占位。 */
import { useEffect, useState } from 'react';
import { formatLocalDateTime } from '../utils/time';
import { apiFetch, ApiError } from '../api/client';
import type { AboutContentResponse } from '../api/aboutTypes';

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  return formatLocalDateTime(value);
}

/** 关于页面组件：读取公开运营内容（需登录），仅渲染 data URL 图片，不加载外链资源。 */
export default function About() {
  const [data, setData] = useState<AboutContentResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = async () => {
    setLoading(true);
    setError('');
    try {
      const result = await apiFetch<AboutContentResponse>('/about');
      setData(result);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '加载关于页内容失败，请稍后重试');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    document.title = '关于 · 研途智策';
    load();
  }, []);

  return (
    <div className="page about-page">
      <div className="page-head">
        <div>
          <h1>关于</h1>
          <p className="muted">了解研途智策的运营说明与交流方式，欢迎通过打赏支持我们持续维护。</p>
        </div>
      </div>

      {error && (
        <div className="banner-stack">
          <div className="alert alert-error" role="alert">{error}</div>
          <button className="btn btn-secondary btn-sm" type="button" onClick={() => load()}>
            重试
          </button>
        </div>
      )}

      {loading && !data && <div className="page-loading">正在加载关于页内容…</div>}

      {data && (
        <>
          <section className="card about-github-card">
            <h2>开源仓库</h2>
            <p className="about-github-text">
              如果觉得有效帮助到了保研规划，希望用户能点一个 star。
            </p>
            <div className="inline-actions">
              <a
                className="btn btn-primary"
                href="https://github.com/BoW-R/YanTu-AI"
                target="_blank"
                rel="noopener noreferrer"
                aria-label="一键点个 star：打开 GitHub 仓库"
              >
                一键点个 star
              </a>
              <a
                className="btn btn-ghost"
                href="https://github.com/BoW-R/YanTu-AI"
                target="_blank"
                rel="noopener noreferrer"
              >
                github.com/BoW-R/YanTu-AI
              </a>
            </div>
          </section>

          <section className="card about-donation-card">
            <h2>关于打赏</h2>
            <p className="about-donation-text">{data.donation_text}</p>
          </section>

          <div className="about-grid">
            <article className="card about-qr-card">
              <h2>社群群聊二维码</h2>
              <div className="about-qr-stage">
                {data.community_qr.present && data.community_qr.data_url ? (
                  <img className="about-qr-image" src={data.community_qr.data_url} alt="社群群聊二维码" />
                ) : (
                  <div className="about-qr-placeholder">暂未上传社群群聊二维码</div>
                )}
              </div>
              {data.community_qr.present && data.community_qr.updated_at && (
                <p className="muted small about-qr-meta">更新于 {formatTime(data.community_qr.updated_at)}</p>
              )}
            </article>

            <article className="card about-qr-card">
              <h2>收款码（打赏）</h2>
              <div className="about-qr-stage">
                {data.payment_qr.present && data.payment_qr.data_url ? (
                  <img className="about-qr-image" src={data.payment_qr.data_url} alt="收款码" />
                ) : (
                  <div className="about-qr-placeholder">暂未上传收款码</div>
                )}
              </div>
              {data.payment_qr.present && data.payment_qr.updated_at && (
                <p className="muted small about-qr-meta">更新于 {formatTime(data.payment_qr.updated_at)}</p>
              )}
            </article>
          </div>
        </>
      )}
    </div>
  );
}
