"""应用配置：全部通过环境变量 / .env 注入（字段名大写即对应环境变量名）。

环境变量清单与用途：
- APP_NAME / APP_VERSION：应用展示名与健康检查版本号；
- JWT_SECRET / JWT_EXPIRE_DAYS：JWT HS256 签名密钥与有效期（生产必须替换默认密钥）；
- DATABASE_URL / KNOWLEDGE_DIR：SQLite 数据库地址与可替换知识数据源目录；
- LLM_PROVIDER / LLM_API_BASE / LLM_API_KEY / LLM_MODEL / LLM_TIMEOUT_SECONDS / LLM_MAX_TOKENS /
  LLM_TEMPERATURE / LLM_MAX_RETRIES：外部 OpenAI 兼容模型配置；任一凭证为空即走本地知识库降级生成；
- CORS_ORIGINS：允许的跨域来源；CURRENT_YEAR：业务年份（0 表示运行时 UTC 自然年）。
- 本轮新增配置（全部可选，默认均不触发外部网络调用，凭证仅从环境变量/未跟踪配置文件读取）：
  - 飞书知识库数据源：FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_USER_ACCESS_TOKEN（凭证，仅内存使用）、
    FEISHU_BITABLE_URL / FEISHU_DOC_URL / FEISHU_BITABLE_TABLE_ID / FEISHU_TIMEOUT_SECONDS /
    FEISHU_CONNECT_TIMEOUT_SECONDS / FEISHU_MAX_RETRIES / FEISHU_MAX_PAGES / FEISHU_MAX_TABLES；
  - 精选链接：CURATED_LINKS_FILE（可替换的种子 JSON 文件路径）；
  - 保研网账号同步：BAOYANWANG_BASE_URL / BAOYANWANG_USERNAME / BAOYANWANG_PASSWORD / BAOYANWANG_COOKIE /
    BAOYANWANG_CONFIG_FILE / BAOYANWANG_SYNC_ENABLED / BAOYANWANG_SYNC_INTERVAL_MINUTES /
    BAOYANWANG_TIMEOUT_SECONDS / BAOYANWANG_MAX_ITEMS；
  - 同步调度：SYNC_SCHEDULER_ENABLED / SYNC_SCHEDULER_POLL_SECONDS / SYNC_DEFAULT_INTERVAL_MINUTES；
  - 定位求助站点接入：VOTE_SITE_URL / VOTE_SITE_MODE / VOTE_SITE_API_URL / VOTE_SITE_API_TOKEN / VOTE_SITE_TIMEOUT_SECONDS；
  - 运营控制台：ADMIN_USERNAME / ADMIN_PASSWORD / ADMIN_TOKEN_EXPIRE_HOURS / CONTACT_VISIBILITY。
本模块不写入也不记录任何真实密钥，开发默认值仅用于本地开发。
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("yantu.config")


# 历史默认值仅用于检测“未替换旧默认密钥”的情况，绝不再作为可用签名密钥。
DEFAULT_JWT_SECRET = "dev-insecure-jwt-secret-change-me-in-production-0123456789"



class Settings(BaseSettings):
    """应用配置模型：从环境变量与 `.env` 读取全部配置项（`extra=ignore`）。


    字段与默认值：`APP_NAME=研途智策`、`APP_VERSION=1.0.0`、`JWT_SECRET`（开发默认值，生产必须替换）、
    `JWT_EXPIRE_DAYS=7`、`DATABASE_URL=sqlite:///./data/yantu.db`、`KNOWLEDGE_DIR=./data/knowledge`、
    `LLM_PROVIDER=disabled`、`LLM_API_BASE/LLM_API_KEY/LLM_MODEL` 为空、`LLM_TIMEOUT_SECONDS=60`、
    `LLM_MAX_TOKENS=2048`、`LLM_TEMPERATURE=0.3`、`LLM_MAX_RETRIES=1`、`CORS_ORIGINS=http://localhost:5173`、`CURRENT_YEAR=0`。
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # 环境变量 APP_NAME / APP_VERSION：页面标题与健康检查展示的版本号
    app_name: str = "研途智策"
    app_version: str = "1.0.0"

    # 环境变量 JWT_SECRET / JWT_EXPIRE_DAYS：JWT_SECRET 默认留空；未配置/仍为旧默认值/长度不足 32 时
    # 由安全模块生成进程级随机临时密钥并记录 CRITICAL 警告（多 worker/生产必须显式配置强密钥）
    jwt_secret: str = ""
    jwt_expire_days: int = 7

    # 环境变量 DATABASE_URL / KNOWLEDGE_DIR：容器内由 compose 覆盖为 /app/data/...；
    # KNOWLEDGE_DIR 是可替换知识数据源入口（data/knowledge 目录）
    database_url: str = "sqlite:///./data/yantu.db"
    knowledge_dir: str = "./data/knowledge"

    # 外部大模型配置：LLM_PROVIDER=disabled 或 LLM_API_BASE/LLM_API_KEY/LLM_MODEL 任一为空时不调用外部服务，
    # 所有 AI 接口返回 HTTP 200 的本地知识降级生成结果（meta.degraded=true、fallback_reason=not_configured）
    llm_provider: str = "disabled"
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    # 超时、生成上限、温度与网络/5xx 重试次数；上游失败最终降级为 upstream_error / timeout
    llm_timeout_seconds: float = 60.0
    llm_max_tokens: int = 2048
    llm_temperature: float = 0.3
    llm_max_retries: int = 1
    # 模型服务商余额/剩余额度查询（可选；默认空表示不启用，回退平台本地累计用量）
    llm_balance_api_url: str = ""
    llm_balance_api_key: str = ""
    llm_balance_timeout_seconds: float = 5.0

    # 环境变量 CORS_ORIGINS：逗号分隔；容器内默认置空，生产经 nginx 同源 /api 反代
    cors_origins: str = "http://localhost:5173"

    # 请求体大小上限（字节，默认 2MB，防止超大 JSON 造成内存/CPU 压力）
    max_request_body_bytes: int = 2_097_152

    # 环境变量 CURRENT_YEAR：0 表示使用运行时 UTC 自然年；测试可通过环境变量固定年份
    current_year: int = 0

    # ===== 飞书知识库数据源（可配置，默认仅挂载公开链接，不触发网络请求） =====
    # FEISHU_APP_ID / FEISHU_APP_SECRET：飞书应用凭证，用于换取 tenant_access_token；为空且未提供用户令牌时同步返回 credential_missing
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    # FEISHU_USER_ACCESS_TOKEN：可选的用户态访问令牌（优先于应用凭证），仅内存使用、不落库不落日志
    feishu_user_access_token: str = ""
    # 飞书同步已下线：以下链接配置仅保留字段兼容，默认均为空
    feishu_bitable_url: str = ""
    feishu_doc_url: str = ""
    # FEISHU_BITABLE_TABLE_ID：指定只同步某个 table_id；为空时自动列出并同步该 base 下全部表（受 FEISHU_MAX_TABLES 上限保护）
    feishu_bitable_table_id: str = ""
    # 请求超时、连接超时、网络/5xx 重试次数与分页上限；超限记错误并保留上次缓存，不无限重试
    feishu_timeout_seconds: float = 15.0
    feishu_connect_timeout_seconds: float = 5.0
    feishu_max_retries: int = 1
    feishu_max_pages: int = 20
    feishu_max_tables: int = 10

    # ===== 公开精选链接知识库 =====
    # CURATED_LINKS_FILE：精选链接种子 JSON 路径（可替换数据源入口）；文件缺失或非法时跳过导入并在日志提示，不阻断启动
    curated_links_file: str = "./data/knowledge/curated_links.json"
    # 私人评价链接种子文件（精选链接模块改造后默认种子，默认空清单；旧公开链接不再自动导入）
    private_review_links_file: str = "./data/knowledge/private_review_links.json"
    # 内置评价数据文件（四份附件归一化产物，随仓库交付；启动时按 builtin_key 补缺、不覆盖人工编辑）
    review_entries_file: str = "./data/knowledge/reviews/review_entries.json"

    # ===== 保研网账号同步（凭证仅从环境变量或独立未跟踪文件注入） =====
    baoyanwang_base_url: str = "http://pc.baoyanwang.com.cn/"
    # 保研网 PC 前端公开 API 根地址（账号密码登录与文章列表同步）
    baoyanwang_api_base_url: str = "http://api.baoyanwang.com.cn/api/v1/"
    baoyanwang_username: str = ""
    baoyanwang_password: str = ""
    # BAOYANWANG_COOKIE：人工登录后注入的有效 Cookie（优先于账号密码）；不落库、不写日志、不进接口响应
    baoyanwang_cookie: str = ""
    # BAOYANWANG_CONFIG_FILE：独立未跟踪凭证 JSON 文件路径（建议权限 600）
    baoyanwang_config_file: str = ""
    # BAOYANWANG_SYNC_ENABLED 控制默认保研网任务初始是否启用；间隔最小值 5 分钟，非法值回退默认
    baoyanwang_sync_enabled: bool = False
    baoyanwang_sync_interval_minutes: int = 1440
    baoyanwang_timeout_seconds: float = 20.0
    baoyanwang_max_items: int = 50
    # 默认禁止通过明文 HTTP 自动提交账号密码；如目标站点仅支持 HTTP 且业务明确接受风险，可显式开启
    baoyanwang_allow_insecure_login: bool = False

    # ===== 同步调度器（默认关闭，测试与本地开发仅手动触发） =====
    sync_scheduler_enabled: bool = False
    sync_scheduler_poll_seconds: int = 60
    sync_default_interval_minutes: int = 360

    # ===== 定位求助站点接入（执行阶段只读探测结论：目标站点需 Hash 身份登录，无匿名发布接口，默认 manual） =====
    vote_site_url: str = "https://vote.axi404.top/profile"
    vote_site_mode: str = "manual"
    vote_site_api_url: str = ""
    vote_site_api_token: str = ""
    vote_site_timeout_seconds: float = 15.0

    # ===== vote 站点 /explore 接入（服务端代登录与代理，会话仅存进程内存） =====
    vote_explore_base_url: str = "https://vote.axi404.top"
    vote_explore_enabled: bool = True
    vote_explore_timeout_seconds: float = 15.0
    vote_explore_cache_seconds: int = 5
    vote_explore_session_ttl_minutes: int = 120
    # 投稿转发默认启用：创建投稿接口按站点既有接口风格推断（尚未在真实站点验证），
    # 用户已接受可能提交失败或重复投稿的风险；管理员可显式设 disabled 或调整路径/编号字段
    vote_explore_submit_adapter: str = "generic_json"
    vote_explore_submit_path: str = "/api/submissions"
    vote_explore_submit_id_field: str = "id"

    # ===== 一键抓取更新（仅管理员手动触发，不挂后台调度器） =====
    crawl_enabled: bool = True
    crawl_target_schools: str = ""
    crawl_suda_college_sites: str = ""
    crawl_official_domains_file: str = "./data/knowledge/official_domains.json"
    crawl_max_candidates: int = 30
    crawl_timeout_seconds: float = 10.0
    crawl_max_pages_per_site: int = 5

    # ===== 定位学院政策在线核验（白名单只读抓取、失败降级为缺口标注） =====
    policy_verify_online_enabled: bool = True
    policy_verify_timeout_seconds: float = 8.0
    policy_verify_max_candidates: int = 5
    policy_verify_max_pages_per_college: int = 3
    policy_verify_cache_ttl_hours: int = 168
    # 单次定位在线核验预算与队列覆盖（缓存命中不占名额；保持既有安全抓取约束）
    policy_verify_total_budget_seconds: float = 15.0
    policy_verify_max_online_colleges: int = 12
    policy_verify_college_budget_seconds: float = 5.0

    # ===== 定位大模型判定与解释文案超时（参与判定时使用；未配置/超时按规则降级） =====
    positioning_llm_decision_timeout_seconds: float = 8.0
    positioning_llm_narrative_timeout_seconds: float = 15.0

    # ===== 导师公开信息同步（规则爬虫为主，大模型摘要为可选降级；不新增密钥类配置） =====
    mentor_sync_enabled: bool = True
    # 目标目录文件路径；为空时使用 KNOWLEDGE_DIR/mentor_sync_targets.json
    mentor_sync_targets_file: str = ""
    # 单站点最小请求间隔（强制不低于 1 秒）
    mentor_sync_min_interval_seconds: float = 1.0
    mentor_sync_timeout_seconds: float = 15.0
    mentor_sync_max_retries: int = 2
    mentor_sync_max_pages_per_unit: int = 20
    mentor_sync_max_profiles_per_unit: int = 120
    mentor_sync_cache_enabled: bool = True
    mentor_sync_cache_dir: str = "./data/mentor_sync_cache"
    mentor_sync_cache_ttl_list_hours: int = 24
    mentor_sync_cache_ttl_profile_hours: int = 168
    mentor_sync_enable_playwright: bool = True
    mentor_sync_user_agent: str = "YanTuAI-MentorSync/1.0"
    mentor_sync_max_import_bytes: int = 10 * 1024 * 1024
    mentor_sync_max_import_rows: int = 5000

    # ===== 导师评价网数据源（默认只刷新仓库内脱敏快照；运行时凭据仅用于可选联网采集，不落库） =====
    daoshipingjia_base_url: str = "https://daoshipingjia.net"
    daoshipingjia_sync_enabled: bool = False
    daoshipingjia_sync_interval_minutes: int = 1440
    # 默认定位到 KNOWLEDGE_DIR/reviews/daoshipingjia；显式配置时可覆盖
    daoshipingjia_snapshot_dir: str = ""
    # 仅在服务器进程环境变量注入时生效，用于可选联网采集；接口、审计、数据源配置均不保存
    daoshipingjia_github_login: str = ""
    daoshipingjia_github_password: str = ""

    # ===== 运行配置加密密钥（仅环境变量，不通过接口返回或写入） =====
    config_encryption_key: str = ""

    # ===== 运营控制台 =====
    # ADMIN_USERNAME / ADMIN_PASSWORD：仅用于首次引导创建管理员（密码 >=12 位）；为空则不创建，登录返回 admin_not_configured
    admin_username: str = "admin"
    admin_password: str = ""
    admin_token_expire_hours: int = 12
    # CONTACT_VISIBILITY：公开条目联系方式显示策略 hidden（默认）或 masked；任何取值都不公开明文
    contact_visibility: str = "hidden"

    @field_validator(
        "jwt_expire_days",
        mode="after",
    )
    @classmethod
    def _clamp_jwt_expire_days(cls, value: int) -> int:
        """JWT 有效期限制在 1-30 天，越界回退默认 7 天。"""
        return value if isinstance(value, int) and 1 <= value <= 30 else 7

    @field_validator("llm_timeout_seconds", mode="after")
    @classmethod
    def _clamp_llm_timeout(cls, value: float) -> float:
        """大模型请求超时限制在 1-600 秒，越界回退默认 60 秒。"""
        return value if isinstance(value, (int, float)) and 1 <= value <= 600 else 60.0

    @field_validator("llm_max_tokens", mode="after")
    @classmethod
    def _clamp_llm_max_tokens(cls, value: int) -> int:
        """大模型生成 token 上限限制在 1-32768，越界回退 2048。"""
        return value if isinstance(value, int) and 1 <= value <= 32768 else 2048

    @field_validator("llm_temperature", mode="after")
    @classmethod
    def _clamp_llm_temperature(cls, value: float) -> float:
        """采样温度限制在 0-2，越界回退 0.3。"""
        return value if isinstance(value, (int, float)) and 0 <= value <= 2 else 0.3

    @field_validator("llm_max_retries", "feishu_max_retries", mode="after")
    @classmethod
    def _clamp_retries(cls, value: int) -> int:
        """重试次数限制在 0-5，越界回退 1。"""
        return value if isinstance(value, int) and 0 <= value <= 5 else 1

    @field_validator(
        "feishu_timeout_seconds",
        "feishu_connect_timeout_seconds",
        "baoyanwang_timeout_seconds",
        "vote_site_timeout_seconds",
        "vote_explore_timeout_seconds",
        mode="after",
    )
    @classmethod
    def _clamp_timeouts(cls, value: float) -> float:
        """外部请求超时限制在 1-600 秒，越界回退默认 15 秒。"""
        return value if isinstance(value, (int, float)) and 1 <= value <= 600 else 15.0

    @field_validator("vote_explore_cache_seconds", mode="after")
    @classmethod
    def _clamp_vote_cache(cls, value: int) -> int:
        """vote 列表缓存秒数限制在 0-3600，越界回退 5 秒。"""
        return value if isinstance(value, int) and 0 <= value <= 3600 else 5

    @field_validator("vote_explore_session_ttl_minutes", mode="after")
    @classmethod
    def _clamp_vote_session_ttl(cls, value: int) -> int:
        """vote 内存会话有效期限制在 5-1440 分钟，越界回退 120 分钟。"""
        return value if isinstance(value, int) and 5 <= value <= 1440 else 120

    @field_validator("feishu_max_pages", mode="after")
    @classmethod
    def _clamp_feishu_pages(cls, value: int) -> int:
        """飞书分页上限限制在 1-200，越界回退 20。"""
        return value if isinstance(value, int) and 1 <= value <= 200 else 20

    @field_validator("feishu_max_tables", mode="after")
    @classmethod
    def _clamp_feishu_tables(cls, value: int) -> int:
        """飞书表数量上限限制在 1-100，越界回退 10。"""
        return value if isinstance(value, int) and 1 <= value <= 100 else 10

    @field_validator("baoyanwang_max_items", mode="after")
    @classmethod
    def _clamp_baoyanwang_items(cls, value: int) -> int:
        """保研网单次同步条数上限限制在 1-1000，越界回退 50。"""
        return value if isinstance(value, int) and 1 <= value <= 1000 else 50

    @field_validator("baoyanwang_sync_interval_minutes", mode="after")
    @classmethod
    def _clamp_baoyanwang_interval(cls, value: int) -> int:
        """保研网默认同步间隔最小 5 分钟，非法值回退 1440。"""
        return value if isinstance(value, int) and 5 <= value <= 525600 else 1440

    @field_validator("admin_token_expire_hours", mode="after")
    @classmethod
    def _clamp_admin_token_hours(cls, value: int) -> int:
        """管理员令牌有效期限制在 1-720 小时，越界回退 12。"""
        return value if isinstance(value, int) and 1 <= value <= 720 else 12

    @field_validator("sync_scheduler_poll_seconds", mode="after")
    @classmethod
    def _clamp_sync_poll(cls, value: int) -> int:
        """调度器轮询间隔最小 10 秒，越界回退 60。"""
        return value if isinstance(value, int) and 10 <= value <= 3600 else 60

    @field_validator("sync_default_interval_minutes", mode="after")
    @classmethod
    def _clamp_sync_default_interval(cls, value: int) -> int:
        """新建同步任务默认间隔最小 5 分钟，越界回退 360。"""
        return value if isinstance(value, int) and 5 <= value <= 525600 else 360

    @field_validator("llm_balance_timeout_seconds", mode="after")
    @classmethod
    def _clamp_llm_balance_timeout(cls, value: float) -> float:
        """余额查询超时限制在 1-30 秒，越界回退 5 秒。"""
        return value if isinstance(value, (int, float)) and 1 <= value <= 30 else 5.0

    @field_validator("crawl_max_candidates", mode="after")
    @classmethod
    def _clamp_crawl_max_candidates(cls, value: int) -> int:
        """抓取最大候选数限制在 1-100，越界回退 30。"""
        return value if isinstance(value, int) and 1 <= value <= 100 else 30

    @field_validator("crawl_timeout_seconds", mode="after")
    @classmethod
    def _clamp_crawl_timeout(cls, value: float) -> float:
        """抓取请求超时限制在 1-60 秒，越界回退 10 秒。"""
        return value if isinstance(value, (int, float)) and 1 <= value <= 60 else 10.0

    @field_validator("crawl_max_pages_per_site", mode="after")
    @classmethod
    def _clamp_crawl_max_pages(cls, value: int) -> int:
        """单站点抓取页数上限限制在 1-50，越界回退 5。"""
        return value if isinstance(value, int) and 1 <= value <= 50 else 5

    @field_validator("policy_verify_timeout_seconds", mode="after")
    @classmethod
    def _clamp_policy_verify_timeout(cls, value: float) -> float:
        """定位政策核验请求超时限制在 1-30 秒，越界回退 8 秒。"""

        return float(value) if isinstance(value, (int, float)) and 1 <= value <= 30 else 8.0

    @field_validator("policy_verify_max_candidates", mode="after")
    @classmethod
    def _clamp_policy_verify_candidates(cls, value: int) -> int:
        """单学院政策候选链接上限限制在 1-20，越界回退 5。"""

        return value if isinstance(value, int) and 1 <= value <= 20 else 5

    @field_validator("policy_verify_max_pages_per_college", mode="after")
    @classmethod
    def _clamp_policy_verify_pages(cls, value: int) -> int:
        """单学院核验页面数上限限制在 1-10，越界回退 3。"""

        return value if isinstance(value, int) and 1 <= value <= 10 else 3

    @field_validator("policy_verify_cache_ttl_hours", mode="after")
    @classmethod
    def _clamp_policy_verify_ttl(cls, value: int) -> int:
        """政策核验缓存有效期限制在 1-720 小时，越界回退 168。"""

        return value if isinstance(value, int) and 1 <= value <= 720 else 168

    @field_validator("policy_verify_total_budget_seconds", mode="after")
    @classmethod
    def _clamp_policy_total_budget(cls, value: float) -> float:
        """单次定位在线核验总预算限制在 3-30 秒，越界回退 15 秒。"""

        return float(value) if isinstance(value, (int, float)) and 3 <= value <= 30 else 15.0

    @field_validator("policy_verify_max_online_colleges", mode="after")
    @classmethod
    def _clamp_policy_max_online_colleges(cls, value: int) -> int:
        """单次定位最多在线尝试学院数限制在 1-40，越界回退 12。"""

        return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 40 else 12

    @field_validator("policy_verify_college_budget_seconds", mode="after")
    @classmethod
    def _clamp_policy_college_budget(cls, value: float) -> float:
        """单学院在线核验子预算限制在 1-15 秒，越界回退 5 秒。"""

        return float(value) if isinstance(value, (int, float)) and 1 <= value <= 15 else 5.0

    @field_validator("positioning_llm_decision_timeout_seconds", mode="after")
    @classmethod
    def _clamp_positioning_decision_timeout(cls, value: float) -> float:
        """定位模型判定超时限制在 1-20 秒，越界回退 8 秒。"""

        return float(value) if isinstance(value, (int, float)) and 1 <= value <= 20 else 8.0

    @field_validator("positioning_llm_narrative_timeout_seconds", mode="after")
    @classmethod
    def _clamp_positioning_narrative_timeout(cls, value: float) -> float:
        """定位模型解释文案超时限制在 1-30 秒，越界回退 15 秒。"""

        return float(value) if isinstance(value, (int, float)) and 1 <= value <= 30 else 15.0

    @field_validator("mentor_sync_min_interval_seconds", mode="after")
    @classmethod
    def _clamp_mentor_sync_interval(cls, value: float) -> float:
        """导师同步单站限速强制不低于 1 秒，上限 60 秒。"""

        if not isinstance(value, (int, float)) or value < 1.0:
            return 1.0
        return min(60.0, float(value))

    @field_validator("mentor_sync_timeout_seconds", mode="after")
    @classmethod
    def _clamp_mentor_sync_timeout(cls, value: float) -> float:
        """导师同步请求超时限制在 1-120 秒，越界回退 15 秒。"""

        return float(value) if isinstance(value, (int, float)) and 1 <= value <= 120 else 15.0

    @field_validator("mentor_sync_max_retries", mode="after")
    @classmethod
    def _clamp_mentor_sync_retries(cls, value: int) -> int:
        """导师同步重试次数限制在 0-4，越界回退 2。"""

        return value if isinstance(value, int) and 0 <= value <= 4 else 2

    @field_validator("mentor_sync_max_pages_per_unit", mode="after")
    @classmethod
    def _clamp_mentor_sync_pages(cls, value: int) -> int:
        """单学院列表页数上限限制在 1-100，越界回退 20。"""

        return value if isinstance(value, int) and 1 <= value <= 100 else 20

    @field_validator("mentor_sync_max_profiles_per_unit", mode="after")
    @classmethod
    def _clamp_mentor_sync_profiles(cls, value: int) -> int:
        """单学院主页抓取数量上限限制在 1-2000，越界回退 120。"""

        return value if isinstance(value, int) and 1 <= value <= 2000 else 120

    @field_validator("mentor_sync_max_import_bytes", mode="after")
    @classmethod
    def _clamp_mentor_sync_import_bytes(cls, value: int) -> int:
        return value if isinstance(value, int) and 1024 <= value <= 50 * 1024 * 1024 else 10 * 1024 * 1024

    @field_validator("mentor_sync_max_import_rows", mode="after")
    @classmethod
    def _clamp_mentor_sync_import_rows(cls, value: int) -> int:
        return value if isinstance(value, int) and 1 <= value <= 20000 else 5000

    @field_validator("max_request_body_bytes", mode="after")
    @classmethod
    def _clamp_body_limit(cls, value: int) -> int:
        """请求体上限限制在 1KB-20MB，越界回退 2MB。"""
        return value if isinstance(value, int) and 1024 <= value <= 20_971_520 else 2_097_152

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: object) -> str:
        """接受常见模型提供方写法并归一为代码识别的枚举值。"""
        raw = str(value or "disabled").strip().lower().replace("-", "_")
        if raw in {"openai_compatible", "openai", "deepseek", "compatible"}:
            return "openai_compatible"
        return "disabled"

    @property
    def llm_configured(self) -> bool:
        """判断外部大模型是否可用：仅当 `LLM_PROVIDER=openai_compatible` 且 `LLM_API_BASE`、`LLM_API_KEY`、`LLM_MODEL` 均非空时返回 True；

        任一为空即视为未配置并走本地知识库降级生成分支。
        """

        return (
            self.llm_provider == "openai_compatible"
            and bool(self.llm_api_base.strip())
            and bool(self.llm_api_key.strip())
            and bool(self.llm_model.strip())
        )

    @property
    def resolved_current_year(self) -> int:
        """解析当前业务年份：`CURRENT_YEAR=0` 时使用运行时 UTC 自然年，否则使用配置的固定年份（测试/固定场景可锁定）。"""

        if self.current_year:
            return self.current_year
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).year

    @property
    def cors_origin_list(self) -> list[str]:
        """将逗号分隔的 `CORS_ORIGINS` 解析为去空白来源列表；为空列表时不注册 CORS 中间件。

        非法来源（通配符 `*`、非 http/https、含空白/控制字符或无法解析主机）会被拒绝并记录警告，
        避免在 `allow_credentials=True` 下出现任意来源携带凭据的组合。
        """

        result: list[str] = []
        for item in (self.cors_origins or "").split(","):
            origin = item.strip()
            if not origin:
                continue
            if origin == "*":
                logger.warning("CORS_ORIGINS 中的通配来源 `*` 与凭证模式不兼容，已忽略该配置项")
                continue
            if any(ch.isspace() or ord(ch) < 32 for ch in origin) or "\\" in origin:
                logger.warning("CORS_ORIGINS 存在非法字符，已忽略该来源")
                continue
            try:
                parsed = urlsplit(origin)
            except ValueError:
                logger.warning("CORS_ORIGINS 来源无法解析，已忽略")
                continue
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                logger.warning("CORS_ORIGINS 来源必须为 http:// 或 https:// 且包含主机名，已忽略")
                continue
            if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                logger.warning("CORS_ORIGINS 来源不应包含路径/查询/片段，已忽略")
                continue
            normalized = f"{parsed.scheme}://{parsed.netloc}"
            if normalized not in result:
                result.append(normalized)
        return result

    @property
    def feishu_configured(self) -> bool:
        """飞书凭证是否可用：配置了用户令牌，或同时配置了应用 App ID 与 App Secret。

        任一缺失时飞书同步返回 `credential_missing` 并保留上次缓存，不发起外部请求。
        """

        return bool(self.feishu_user_access_token.strip()) or (
            bool(self.feishu_app_id.strip()) and bool(self.feishu_app_secret.strip())
        )

    @property
    def daoshipingjia_configured(self) -> bool:
        """导师评价网运行时采集凭据是否可用；未配置时仍可使用脱敏快照刷新。"""

        return bool(self.daoshipingjia_github_login.strip()) and bool(
            self.daoshipingjia_github_password.strip()
        )

    @property
    def baoyanwang_configured(self) -> bool:
        """保研网凭证是否可用：配置了 Cookie、账号密码，或指定了可读取的独立凭证文件。"""

        if self.baoyanwang_cookie.strip():
            return True
        if self.baoyanwang_username.strip() and self.baoyanwang_password.strip():
            return True
        if self.baoyanwang_config_file.strip():
            try:
                from pathlib import Path

                return Path(self.baoyanwang_config_file).expanduser().is_file()
            except OSError:
                return False
        return False

    @property
    def resolved_contact_visibility(self) -> str:
        """解析联系方式公开策略：仅接受 `hidden` / `masked`，非法值回退 `hidden`（绝不公开明文）。"""

        value = self.contact_visibility.strip().lower()
        return value if value in {"hidden", "masked"} else "hidden"

    @property
    def resolved_sync_poll_seconds(self) -> int:
        """调度器轮询间隔（秒）：最小 10 秒，非法值回退默认 60 秒。"""

        return max(10, self.sync_scheduler_poll_seconds or 60)

    @property
    def resolved_default_interval_minutes(self) -> int:
        """新建同步任务默认间隔（分钟）：最小 5 分钟，非法值回退默认 360 分钟。"""

        value = self.sync_default_interval_minutes
        if not isinstance(value, int) or value < 5:
            return 360
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取带缓存的全局配置单例（`lru_cache(maxsize=1)`），避免每次请求重复解析环境变量。"""

    return Settings()


def reset_settings_cache() -> None:
    """清空配置缓存，供测试或运行期重新读取环境变量后使用。"""

    get_settings.cache_clear()
    try:
        from app.services.runtime_config_service import invalidate_runtime_cache

        invalidate_runtime_cache()
    except Exception:  # noqa: BLE001
        pass
