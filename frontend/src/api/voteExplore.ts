/* vote /explore 接口封装：所有请求走研途智策后端 /api/vote-explore，不直接访问外部站点。 */
import { apiFetch } from './client';
import type {
  VoteAccountStatus,
  VoteActionResponse,
  VoteExploreList,
  VoteExploreMeta,
  VoteLikeResponse,
  VoteMySubmissionsResponse,
  VoteRegisterResult,
  VoteSessionStatus,
  VoteSubmissionCreatePayload,
  VoteSubmissionCreateResponse,
  VoteSubmissionDetail,
} from './voteExploreTypes';

export function fetchVoteExploreMeta(): Promise<VoteExploreMeta> {
  return apiFetch<VoteExploreMeta>('/vote-explore/meta');
}

export function fetchVoteSession(): Promise<VoteSessionStatus> {
  return apiFetch<VoteSessionStatus>('/vote-explore/session');
}

/** 查询当前学生账号与站点会话同步状态（仅账号本人响应包含已保存 Hash）。 */
export function fetchVoteAccount(): Promise<VoteAccountStatus> {
  return apiFetch<VoteAccountStatus>('/vote-explore/account');
}

/** 新用户注册并领取站点账号：由服务端与上游交互并持有会话，前端不接收 Hash/Cookie。 */
export function registerVoteAccount(): Promise<VoteRegisterResult> {
  return apiFetch<VoteRegisterResult>('/vote-explore/register', { method: 'POST' });
}

/** 提交站点 Hash：只通过 POST body 发送一次，不写入任何存储或 URL。 */
export function loginVoteSession(hash: string): Promise<VoteSessionStatus> {
  return apiFetch<VoteSessionStatus>('/vote-explore/session', {
    method: 'POST',
    body: JSON.stringify({ hash }),
  });
}

/** 使用当前账号已加密保存的站点 Hash 建立会话：请求与响应均不携带 Hash 明文。 */
export function loginVoteSessionWithSavedHash(): Promise<VoteSessionStatus> {
  return apiFetch<VoteSessionStatus>('/vote-explore/session/saved', { method: 'POST' });
}

export function logoutVoteSession(): Promise<VoteSessionStatus> {
  return apiFetch<VoteSessionStatus>('/vote-explore/session', { method: 'DELETE' });
}

export function fetchVoteExplore(sort: string): Promise<VoteExploreList> {
  return apiFetch<VoteExploreList>(`/vote-explore/explore?sort=${encodeURIComponent(sort)}`);
}

export function fetchVoteSubmission(id: number): Promise<VoteSubmissionDetail> {
  return apiFetch<VoteSubmissionDetail>(`/vote-explore/submissions/${id}`);
}

export function submitVote(id: number, vote: string): Promise<VoteActionResponse> {
  return apiFetch<VoteActionResponse>(`/vote-explore/submissions/${id}/vote`, {
    method: 'POST',
    body: JSON.stringify({ vote }),
  });
}

export function toggleVoteLike(id: number): Promise<VoteLikeResponse> {
  return apiFetch<VoteLikeResponse>(`/vote-explore/submissions/${id}/like`, { method: 'POST' });
}

export function postVoteComment(
  id: number,
  payload: Record<string, string>,
): Promise<{ item: { id: number; content: string; createdAt: string } }> {
  return apiFetch(`/vote-explore/submissions/${id}/comments`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/** 提交保研定位投稿：由同源后端转发至目标站点，请求体不含 Hash/Cookie/只读字段。 */
export function createVoteSubmission(
  payload: VoteSubmissionCreatePayload,
): Promise<VoteSubmissionCreateResponse> {
  return apiFetch<VoteSubmissionCreateResponse>('/vote-explore/submissions', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/** 读取本人投稿记录与站点回读反馈；refresh=true 时清服务端列表缓存重新拉取。 */
export function fetchMyVoteSubmissions(refresh = false): Promise<VoteMySubmissionsResponse> {
  return apiFetch<VoteMySubmissionsResponse>(
    `/vote-explore/my-submissions?refresh=${refresh ? 'true' : 'false'}`,
  );
}
