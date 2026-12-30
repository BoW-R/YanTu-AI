/* 智能对话页：左侧会话列表（选择/新建/删除），右侧多轮对话消息、模式选择、
   发送中/错误状态、引用来源；支持 URL 参数 mode/prompt/auto 自动发送。 */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { apiFetch, ApiError, postJson } from '../api/client';
import type { ChatAction, ChatMessage, ChatResponse, ConversationSummary, ListResponse, Meta } from '../api/types';
import MarkdownView from '../components/MarkdownView';
import { CitationsList } from '../components/MetaViews';
import Icon from '../components/Icon';
import { formatLocalDate } from '../utils/time';

/** 对话工作模式选项：与后端 ChatMode 枚举一一对应（通用 + A–G 七种保研服务模式）。 */
const MODE_OPTIONS = [
  { value: 'general', label: '通用咨询' },
  { value: 'policy', label: 'A · 保研政策咨询' },
  { value: 'profile', label: 'B · 保研背景评估' },
  { value: 'positioning', label: 'C · 保研院校定位' },
  { value: 'admissions', label: 'D · 夏令营/预推免检索' },
  { value: 'mentor', label: 'E · 导师匹配' },
  { value: 'email', label: 'F · 套磁邮件撰写' },
  { value: 'planning', label: 'G · 长期保研规划' },
];

/** 多轮对话页面组件：
 * - 支持会话列表加载、选择历史会话（/chat/:id）、新建与删除；
 * - 发送消息复用 conversation_id 实现多轮对话，历史上下文由后端按当前用户/会话拼装；
 * - URL 参数 mode/prompt/auto 用于首页快捷提问自动进入并发送；
 * - 助手消息展示模式、Markdown 正文与引用来源列表。
 */
export default function Chat() {
  const { id } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const initialMode = searchParams.get('mode') || 'general';
  const initialPrompt = searchParams.get('prompt') || '';
  const autoSend = searchParams.get('auto') === '1';

  const [conversationId, setConversationId] = useState<string | null>(id || null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [mode, setMode] = useState(initialMode);
  const [input, setInput] = useState(initialPrompt);
  const [lastMeta, setLastMeta] = useState<Meta | null>(null);
  const [sending, setSending] = useState(false);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [error, setError] = useState('');
  const autoSentRef = useRef(false);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const loadConversations = useCallback(() => {
    apiFetch<ListResponse<ConversationSummary>>('/conversations')
      .then((res) => setConversations(res.items))
      .catch(() => undefined);
  }, []);

  const loadMessages = useCallback(async (cid: string) => {
    setLoadingMessages(true);
    setError('');
    try {
      const res = await apiFetch<{ items: ChatMessage[] }>(`/conversations/${cid}/messages`);
      setMessages(res.items);
      const lastAssistant = [...res.items].reverse().find((item) => item.role === 'assistant');
      setLastMeta(lastAssistant?.meta || null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '加载会话失败');
    } finally {
      setLoadingMessages(false);
    }
  }, []);

  useEffect(() => {
    document.title = '智能对话 · 研途智策';
    loadConversations();
  }, [loadConversations]);

  useEffect(() => {
    if (id && id !== conversationId) {
      setConversationId(id);
      loadMessages(id);
    }
  }, [id, conversationId, loadMessages]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView?.({ behavior: 'smooth' });
  }, [messages, sending]);

  const sendMessage = useCallback(
    async (textOverride?: string) => {
      const text = (textOverride ?? input).trim();
      if (!text || sending) return;
      setSending(true);
      setError('');
      try {
        // 携带 conversationId 续聊；首次发送不传 id 时后端新建会话并返回 conversation_id
      const res = await postJson<ChatResponse>('/chat', {
          conversation_id: conversationId,
          mode,
          message: text,
          filters: {},
          // A–G 模式交由后端调用与客户端页面相同的结构化服务；general 仍走通用咨询。
          context: { use_client_services: true },
        });
        const assistantActionList: ChatAction[] = res.actions || res.assistant_message.actions || [];
        const assistantMessage: ChatMessage = {
          ...res.assistant_message,
          actions: assistantActionList,
        };
        setMessages((prev) => [...prev, res.user_message, assistantMessage]);
        setConversationId(res.conversation_id);
        setLastMeta(res.meta);
        setInput('');
        loadConversations();
      } catch (err) {
        setError(err instanceof ApiError ? err.message : '发送失败，请稍后重试');
      } finally {
        setSending(false);
      }
    },
    [conversationId, input, loadConversations, mode, sending],
  );

  // 首页快捷提问 auto=1：仅首次挂载自动发送一次，避免重复触发
  useEffect(() => {
    if (autoSend && initialPrompt && !autoSentRef.current) {
      autoSentRef.current = true;
      sendMessage(initialPrompt);
    }
  }, [autoSend, initialPrompt, sendMessage]);

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    sendMessage();
  };

  const handleNewChat = () => {
    setConversationId(null);
    setMessages([]);
    setLastMeta(null);
    setError('');
    setInput('');
    autoSentRef.current = true;
    navigate('/chat');
  };

  const handleSelectConversation = (cid: string) => {
    setConversationId(cid);
    setLastMeta(null);
    loadMessages(cid);
    navigate(`/chat/${cid}`);
  };

  const handleDelete = async (cid: string) => {
    try {
      await apiFetch(`/conversations/${cid}`, { method: 'DELETE' });
      if (cid === conversationId) handleNewChat();
      loadConversations();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '删除失败');
    }
  };

  return (
    <div className="chat-page">
      <aside className="chat-sidebar card">
        <div className="chat-sidebar-head">
          <h2>我的会话</h2>
          <button className="btn btn-primary btn-sm" onClick={handleNewChat}>
            + 新对话
          </button>
        </div>
        <div className="conversation-list">
          {conversations.length === 0 && <p className="muted small">还没有会话，直接提问开始吧。</p>}
          {conversations.map((conv) => (
            <div key={conv.id} className={`conversation-item ${conv.id === conversationId ? 'active' : ''}`}>
              <button className="conversation-main" onClick={() => handleSelectConversation(conv.id)}>
                <span className="conversation-title">{conv.title}</span>
                <span className="conversation-meta">
                  {conv.mode} · {conv.updated_at ? formatLocalDate(conv.updated_at) : ''}
                </span>
              </button>
              <button className="icon-btn" title="删除会话" onClick={() => handleDelete(conv.id)}>
                ×
              </button>
            </div>
          ))}
        </div>
      </aside>

      <section className="chat-main card">
        <div className="chat-head">
          <div>
            <h1>智能对话</h1>
            <p className="muted small">先了解你的情况再给出建议；回答会附上检索到的来源与年份。</p>
          </div>
          <label className="field inline-field">
            <span>工作模式</span>
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              {MODE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {error && (
          <div className="banner-stack">
            <div className="alert alert-error">{error}</div>
          </div>
        )}

        <div className="messages">
          {loadingMessages && <div className="page-loading">正在加载消息…</div>}
          {!loadingMessages && messages.length === 0 && (
            <div className="empty-chat">
              <div className="empty-chat-icon" aria-hidden="true">
                <Icon name="chat" />
              </div>
              <h3>你好，我是研途智策</h3>
              <p>可以告诉我你的本科院校、专业、年级和排名，或者说“帮我分析苏大计算机学院最新推免政策”。</p>
              <div className="empty-chat-tips">
                <button className="chip-btn" onClick={() => { setMode('profile'); setInput('我是苏大计算机大二学生，专业排名前20%，帮我分析保研竞争力。'); }}>
                  背景评估
                </button>
                <button className="chip-btn" onClick={() => { setMode('policy'); setInput('请帮我分析苏大计算机学院最新推免政策。'); }}>
                  苏大政策咨询
                </button>
                <button className="chip-btn" onClick={() => { setMode('positioning'); setInput('我想保研人工智能方向，帮我推荐冲刺、匹配和拓展院校。'); }}>
                  院校定位
                </button>
              </div>
            </div>
          )}
          {messages.map((message) => (
            <div key={message.id} className={`message-row ${message.role === 'user' ? 'user' : 'assistant'}`}>
              <div className="message-avatar">{message.role === 'user' ? '我' : '研'}</div>
              <div className="message-bubble">
                {message.role === 'assistant' && message.mode && (
                  <div className="message-mode">模式：{MODE_OPTIONS.find((m) => m.value === message.mode)?.label || message.mode}</div>
                )}
                {message.role === 'assistant' ? (
                  <>
                    <MarkdownView content={message.content} />
                    {message.actions && message.actions.length > 0 && (
                      <div className="message-actions">
                        {message.actions.map((action) => (
                          <button
                            key={`${message.id}-${action.kind}`}
                            type="button"
                            className="chip-btn message-action-btn"
                            onClick={() => navigate(action.route)}
                          >
                            {action.label} →
                          </button>
                        ))}
                      </div>
                    )}
                  </>
                ) : (
                  <p className="user-text">{message.content}</p>
                )}
                {message.role === 'assistant' && message.citations && message.citations.length > 0 && (
                  <details className="citation-details" open>
                    <summary>引用来源（{message.citations.length}）</summary>
                    <CitationsList citations={message.citations} />
                  </details>
                )}
              </div>
            </div>
          ))}
          {sending && (
            <div className="message-row assistant">
              <div className="message-avatar">研</div>
              <div className="message-bubble typing">正在整理资料并生成回答…</div>
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        <form className="chat-input-bar" onSubmit={handleSubmit}>
          <textarea
            rows={2}
            value={input}
            placeholder="输入你的问题，例如：根据我的成绩和学院政策，我目前还差哪些条件？"
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendMessage();
              }
            }}
          />
          <button className="btn btn-primary" type="submit" disabled={sending || !input.trim()}>
            {sending ? '发送中…' : '发送'}
          </button>
        </form>
      </section>
    </div>
  );
}
