/* 分页组件：展示总数与上一页/下一页，并提供输入页码直接跳转；越界自动夹到边界、非法输入给出提示，
   供知识库中心、寻找目标导师与运营控制台列表复用。 */
import { useEffect, useId, useState, type FormEvent } from 'react';

interface Props {
  page: number;
  pageSize: number;
  total: number;
  onChange: (page: number) => void;
}

/** 分页器：计算总页数并渲染页码信息、上一页/下一页与跳页表单。 */
export default function Pagination({ page, pageSize, total, onChange }: Props) {
  const totalPages = Math.max(1, Math.ceil(total / Math.max(1, pageSize)));
  const safePage = Math.min(Math.max(1, page), totalPages);
  const inputId = useId();
  const errorId = `${inputId}-error`;
  const [draft, setDraft] = useState(String(safePage));
  const [error, setError] = useState('');

  useEffect(() => {
    setDraft(String(safePage));
    setError('');
  }, [safePage, totalPages]);

  if (total <= pageSize) {
    return <div className="pagination muted small">共 {total} 条</div>;
  }

  const handleJump = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = draft.trim();
    if (!/^-?\d+$/.test(trimmed)) {
      setError(`请输入 1–${totalPages} 之间的整数页码`);
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) {
      setError(`请输入 1–${totalPages} 之间的整数页码`);
      return;
    }
    const target = Math.min(Math.max(1, parsed), totalPages);
    setError('');
    setDraft(String(target));
    if (target === safePage) return;
    onChange(target);
  };

  return (
    <nav className="pagination" aria-label="分页导航">
      <span className="muted small" aria-live="polite">
        共 {total} 条 · 第 {safePage} / {totalPages} 页
      </span>
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        disabled={safePage <= 1}
        onClick={() => onChange(safePage - 1)}
      >
        上一页
      </button>
      <form className="pagination-jump" noValidate onSubmit={handleJump}>
        <label htmlFor={inputId}>跳转到</label>
        <input
          id={inputId}
          type="number"
          inputMode="numeric"
          min={1}
          max={totalPages}
          step={1}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            if (error) setError('');
          }}
          aria-label="跳转页码"
          aria-describedby={error ? errorId : undefined}
        />
        <span>页</span>
        <button type="submit" className="btn btn-ghost btn-sm" disabled={!draft.trim()}>
          跳转
        </button>
      </form>
      {error && (
        <span id={errorId} className="pagination-error" role="alert">
          {error}
        </span>
      )}
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        disabled={safePage >= totalPages}
        onClick={() => onChange(safePage + 1)}
      >
        下一页
      </button>
    </nav>
  );
}
