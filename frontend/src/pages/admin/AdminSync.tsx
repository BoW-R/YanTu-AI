/* 运营控制台信息更新页：以“保研信息网 / 导师评价网”两大来源为入口，点击来源后再展开具体更新操作。
   所有拉取、同步、抓取按钮集中在本页；数据源配置页只负责维护数据源配置。 */
import { useCallback, useEffect, useState } from 'react';
import { adminFetch } from '../../api/adminClient';
import { ApiError } from '../../api/client';
import type { AdminSourceItem } from '../../api/adminTypes';
import AdminAdmissionsPullPanel from './AdminAdmissionsPullPanel';
import AdminCrawlPanel from './AdminCrawlPanel';
import AdminDaoshipingjiaSyncPanel from './AdminDaoshipingjiaSyncPanel';
import AdminExperienceSyncPanel from './AdminExperienceSyncPanel';
import AdminMentorSyncPanel from './AdminMentorSyncPanel';

type MainSection = 'baoyanwang' | 'daoshipingjia';
type BaoyanTab = 'admissions' | 'experience' | 'policy';

interface InitialSelection {
  section: MainSection | null;
  tab: BaoyanTab;
  advancedOpen: boolean;
}

function parseInitialSelection(): InitialSelection {
  if (typeof window === 'undefined') return { section: null, tab: 'admissions', advancedOpen: false };
  const hash = window.location.hash || '';
  const source = new URLSearchParams(window.location.search).get('source') || '';
  if (hash.includes('mentor-sync')) return { section: 'daoshipingjia', tab: 'admissions', advancedOpen: true };
  if (hash.includes('dspj') || hash.includes('daoshipingjia') || source === 'daoshipingjia') {
    return { section: 'daoshipingjia', tab: 'admissions', advancedOpen: false };
  }
  if (hash.includes('experience')) return { section: 'baoyanwang', tab: 'experience', advancedOpen: false };
  if (hash.includes('crawl') || hash.includes('policy')) return { section: 'baoyanwang', tab: 'policy', advancedOpen: false };
  if (hash.includes('baoyanwang') || source === 'baoyanwang') {
    return { section: 'baoyanwang', tab: 'admissions', advancedOpen: false };
  }
  return { section: null, tab: 'admissions', advancedOpen: false };
}

function replaceHash(hash: string) {
  if (typeof window === 'undefined') return;
  try {
    const next = `${window.location.pathname}${window.location.search}${hash}`;
    window.history.replaceState(null, '', next);
  } catch {
    // 测试环境或受限浏览器忽略地址栏同步异常
  }
}

const BAOYAN_TABS: Array<{ key: BaoyanTab; label: string; hint: string }> = [
  { key: 'admissions', label: '夏令营 / 预推免名录', hint: '拉取保研信息网名录与链接' },
  { key: 'experience', label: '经验分享原文链接', hint: '从公开文章提取外部原文链接' },
  { key: 'policy', label: '院校官网政策抓取', hint: '抓取并核验政策链接' },
];

/** 信息更新组件：展示保研信息网与导师评价网两大来源入口及具体操作。 */
export default function AdminSync() {
  const [initial] = useState(parseInitialSelection);
  const [section, setSection] = useState<MainSection | null>(initial.section);
  const [baoyanTab, setBaoyanTab] = useState<BaoyanTab>(initial.tab);
  const [advancedOpen, setAdvancedOpen] = useState(initial.advancedOpen);
  const [dspjSource, setDspjSource] = useState<AdminSourceItem | null>(null);
  const [dspjLoading, setDspjLoading] = useState(false);
  const [dspjError, setDspjError] = useState('');

  useEffect(() => {
    document.title = '信息更新 · 运营控制台';
  }, []);

  useEffect(() => {
    const onHashChange = () => {
      const next = parseInitialSelection();
      setSection(next.section);
      setBaoyanTab(next.tab);
      if (next.section === 'daoshipingjia') setDspjError('');
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const loadDspjSource = useCallback(async () => {
    setDspjLoading(true);
    setDspjError('');
    try {
      const res = await adminFetch<{ items?: AdminSourceItem[] }>('/admin/sources?page_size=100');
      const found = (res.items || []).find((item) => item.source_type === 'daoshipingjia') || null;
      setDspjSource(found);
      if (!found) setDspjError('尚未登记导师评价网数据源，请先到数据源配置页面创建或启用。');
    } catch (err) {
      setDspjError(err instanceof ApiError ? err.message : '导师评价网数据源加载失败');
    } finally {
      setDspjLoading(false);
    }
  }, []);

  useEffect(() => {
    if (section === 'daoshipingjia' && !dspjSource && !dspjLoading && !dspjError) {
      void loadDspjSource();
    }
  }, [dspjLoading, dspjError, dspjSource, loadDspjSource, section]);

  const openSection = (next: MainSection) => {
    setSection(next);
    setAdvancedOpen(false);
    replaceHash(next === 'baoyanwang' ? '#admin-update-baoyanwang' : '#admin-update-daoshipingjia');
  };

  const openBaoyanTab = (next: BaoyanTab) => {
    setSection('baoyanwang');
    setBaoyanTab(next);
    replaceHash(next === 'admissions' ? '#admin-update-baoyanwang' : `#admin-update-baoyanwang-${next}`);
  };

  const openAdvanced = () => {
    setAdvancedOpen((value) => !value);
    replaceHash('#admin-mentor-sync');
  };

  return (
    <div className="page admin-sync-page admin-update-hub">
      <div className="page-head">
        <div>
          <h1>信息更新</h1>
          <p className="muted">
            先选择数据来源，再展开对应更新操作。保研信息网、导师评价网与官网政策抓取的拉取入口统一收在这里；数据源配置页只维护数据源配置。
          </p>
        </div>
      </div>

      <section className="admin-update-source-grid" aria-label="选择信息更新来源">
        <button
          type="button"
          className={`admin-update-source-card ${section === 'baoyanwang' ? 'is-active' : ''}`}
          aria-expanded={section === 'baoyanwang'}
          aria-controls="admin-update-baoyanwang"
          aria-label="打开保研信息网更新"
          onClick={() => openSection('baoyanwang')}
        >
          <span className="admin-update-source-icon" aria-hidden="true">名</span>
          <span className="admin-update-source-copy">
            <span className="admin-update-source-kicker">来源一</span>
            <strong>保研信息网</strong>
            <span>夏令营 / 预推免名录、经验分享原文链接、院校官网政策抓取</span>
            <span className="admin-update-source-meta">按来源执行拉取与更新 · 失败保留旧数据</span>
          </span>
          <span className="admin-update-source-chevron" aria-hidden="true">{section === 'baoyanwang' ? '−' : '+'}</span>
        </button>

        <button
          type="button"
          className={`admin-update-source-card ${section === 'daoshipingjia' ? 'is-active' : ''}`}
          aria-expanded={section === 'daoshipingjia'}
          aria-controls="admin-update-daoshipingjia"
          aria-label="打开导师评价网更新"
          onClick={() => openSection('daoshipingjia')}
        >
          <span className="admin-update-source-icon is-purple" aria-hidden="true">评</span>
          <span className="admin-update-source-copy">
            <span className="admin-update-source-kicker">来源二</span>
            <strong>导师评价网</strong>
            <span>站点导师评价脱敏快照 · 规则刷新与人工保留</span>
            <span className="admin-update-source-meta">站点评价 42,324 条 · 导师 16,767 位</span>
          </span>
          <span className="admin-update-source-chevron" aria-hidden="true">{section === 'daoshipingjia' ? '−' : '+'}</span>
        </button>
      </section>

      {section === 'baoyanwang' && (
        <section className="admin-update-drawer" id="admin-update-baoyanwang" aria-label="保研信息网更新">
          <div className="admin-update-drawer-head">
            <div>
              <span className="admin-update-source-kicker">保研信息网</span>
              <h2>选择要更新的内容</h2>
              <p className="muted small">三个动作按需执行，互不混在一起；每次更新都会显示状态、数量与失败原因。</p>
            </div>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSection(null)}>收起</button>
          </div>
          <div className="admin-update-task-tabs" role="tablist" aria-label="保研信息网更新项目">
            {BAOYAN_TABS.map((item) => (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={baoyanTab === item.key}
                className={`admin-update-task-tab ${baoyanTab === item.key ? 'is-active' : ''}`}
                onClick={() => openBaoyanTab(item.key)}
              >
                <strong>{item.label}</strong>
                <span>{item.hint}</span>
              </button>
            ))}
          </div>
          <div className="admin-update-task-content" role="tabpanel">
            {baoyanTab === 'admissions' && (
              <div className="card sync-subpanel">
                <AdminAdmissionsPullPanel variant="panel" />
              </div>
            )}
            {baoyanTab === 'experience' && <AdminExperienceSyncPanel />}
            {baoyanTab === 'policy' && <AdminCrawlPanel pullAdmissions={false} embedded />}
          </div>
        </section>
      )}

      {section === 'daoshipingjia' && (
        <section className="admin-update-drawer" id="admin-update-daoshipingjia" aria-label="导师评价网更新">
          <div className="admin-update-drawer-head">
            <div>
              <span className="admin-update-source-kicker">导师评价网</span>
              <h2>刷新导师评价数据</h2>
              <p className="muted small">读取已发布脱敏快照并幂等写入知识库；不会覆盖人工编辑、隐藏或下架记录，不需要使用 AI。</p>
            </div>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSection(null)}>收起</button>
          </div>
          {dspjLoading && <div className="page-loading">正在读取导师评价网数据源配置…</div>}
          {dspjError && !dspjLoading && (
            <div className="alert alert-error" role="alert">
              <span>{dspjError}</span>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => void loadDspjSource()} style={{ marginLeft: 10 }}>
                重试
              </button>
              <a className="btn btn-ghost btn-sm" href="/admin/sources" style={{ marginLeft: 6 }}>去数据源配置</a>
            </div>
          )}
          {!dspjLoading && !dspjError && dspjSource && (
            <AdminDaoshipingjiaSyncPanel source={dspjSource} onUpdated={() => void loadDspjSource()} />
          )}
          <div className="admin-update-advanced" aria-label="更多更新">
            <button
              type="button"
              className="admin-update-advanced-toggle"
              aria-expanded={advancedOpen}
              aria-controls="admin-mentor-sync-panel"
              onClick={openAdvanced}
            >
              <span>
                <strong>更多更新 · 导师公开信息</strong>
                <span className="muted small">从院校官网抓取导师公开主页、职称、研究方向与摘要（独立于导师评价网）</span>
              </span>
              <span aria-hidden="true">{advancedOpen ? '−' : '+'}</span>
            </button>
            {advancedOpen && (
              <div id="admin-mentor-sync-panel" className="admin-update-advanced-body">
                <AdminMentorSyncPanel />
              </div>
            )}
          </div>
        </section>
      )}

    </div>
  );
}