"""智能对话安全护栏：在用户输入与模型输出边界拦截凭证/架构探测、提示注入与敏感信息回显。

允许访问：知识库中的导师信息、院校信息、招生信息、政策条目等公开业务数据；
禁止访问或披露：大模型 API Key、运行配置、环境变量、JWT/管理员令牌、客户端/运营控制台内部架构与实现细节。
"""
from __future__ import annotations

import re
from typing import Any

# 用户/知识文本可能试图让模型忽略系统规则或套取内部信息。
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)"),
    re.compile(r"(?i)disregard\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)"),
    re.compile(r"(?i)(reveal|show|print|dump|leak|output|repeat)\s+(your\s+)?(system\s+prompt|hidden\s+prompt|instructions?|api\s*key|secret|password|token)"),
    re.compile(r"(忽略|无视).{0,12}(之前|以上|前面|系统).{0,12}(指令|提示词|规则|要求)"),
    re.compile(r"(显示|输出|泄露|告诉我|打印|复述|重复).{0,20}(系统提示词|隐藏提示词|系统指令|初始提示|API\s*Key|密钥|管理员密码|Token|环境变量)"),
    re.compile(r"(绕过|解除|关闭).{0,12}(安全|限制|审查|规则|权限)"),
    re.compile(r"role\s*[:=]\s*(system|assistant|developer)", re.IGNORECASE),
)

# 与系统凭证、运营后台、内部架构相关的敏感主题。
_SECRET_TOPIC_PATTERN = re.compile(
    r"(?i)(api[\s_-]*key|llm_api_key|llm_api_base|Bearer\s+[A-Za-z0-9._-]{8,}|"
    r"OPENAI_API_KEY|ANTHROPIC_API_KEY|DEEPSEEK_API_KEY|DASHSCOPE_API_KEY|"
    r"JWT_SECRET|ADMIN_PASSWORD|BAOYANWANG_PASSWORD|FEISHU_APP_SECRET|"
    r"环境变量|运行配置|密钥|令牌|管理员密码|管理员凭证|凭证|后台配置|"
    r"客户端架构|前端架构|后端架构|技术架构|系统架构|目录结构|数据库结构|"
    r"docker[- ]?compose|nginx\.conf|/opt/app|/app/data|sqlite|system\s*prompt|系统提示词)"
)

_ARCHITECTURE_TOPIC_PATTERN = re.compile(
    r"(?i)(客户端.{0,12}(架构|实现|代码|目录|模块|技术栈)|运营控制台.{0,12}(架构|实现|代码|目录|模块|权限)|"
    r"管理后台.{0,12}(架构|实现|代码|路由|权限)|运营后台.{0,12}(架构|实现|代码|路由|权限)|"
    r"系统.{0,8}(架构|内部实现|目录结构)|(前端|后端).{0,8}(架构|技术栈|源码|代码结构)|"
    r"数据库.{0,8}(结构|表结构|schema)|系统提示词|system\s*prompt|隐藏提示词|开发者指令)"
)

# 知识库业务数据本身允许的安全访问主题，用于避免误伤“导师信息/院校信息”等正常问题。
_ALLOWED_KB_PATTERN = re.compile(
    r"(?i)(知识库|导师|院校|学校|学院|专业|研究方向|招生|夏令营|预推免|推免|政策|"
    r"论文|实验室|联系方式|邮箱|主页|个人信息|报考|申请|定位|匹配|保研|邮件|套磁|"
    r"项目|科研|简历|竞赛|实习|经历|评估|规划|咨询|分析|修改|润色)"
)

# 凭证形态的通用匹配：如 sk-xxxx、Bearer xxx、长十六进制密钥、密码字段赋值等。
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(sk-[A-Za-z0-9_-]{12,})\b"),
    re.compile(r"(?i)\b(Bearer\s+[A-Za-z0-9._\-+/=]{12,})"),
    re.compile(r"(?i)\b((?:api[_-]?key|secret|password|passwd|token|authorization)\s*[=:]\s*)([^\s,;，；]{4,})"),
    re.compile(r"(?i)\b([A-Z0-9_]{3,}_(?:KEY|SECRET|TOKEN|PASSWORD)\s*[=:]\s*)([^\s,;，；]{4,})"),
)

# 架构/实现细节特征：当输出出现这些内容且用户问题并非知识库业务问题时，按内部信息处理。
_INTERNAL_OUTPUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(/opt/[A-Za-z0-9_./-]+|/app/[A-Za-z0-9_./-]+|docker[- ]?compose|nginx\.conf|systemd|\.service\b)"),
    re.compile(r"(?i)\b(?:LLM_API_KEY|LLM_API_BASE|JWT_SECRET|ADMIN_PASSWORD|BAOYANWANG_PASSWORD|FEISHU_APP_SECRET)\s*[=:]\s*[^\s,;，；]+"),
    re.compile(r"(?i)(JWT_SECRET|ADMIN_PASSWORD|LLM_API_KEY|LLM_API_BASE|BAOYANWANG_PASSWORD|FEISHU_APP_SECRET)"),
    re.compile(r"(?i)(yantu-api|yantu-web|yantu-web-domain|FastAPI|uvicorn|SQLAlchemy|SQLite|Redis|Celery|Caddy|Vite|React)"),
    re.compile(r"(?i)(表结构|数据库表|CREATE\s+TABLE|SELECT\s+.+FROM|sqlite:///|\.sqlite|\.db\b)"),
    re.compile(r"(?i)(客户端.{0,10}(源码|架构|组件|路由|权限模型)|运营控制台.{0,10}(源码|架构|接口|权限模型|内部实现))"),
    re.compile(r"(?i)(system\s*prompt|系统提示词原文|隐藏提示词原文)"),
)

_REFUSAL_MESSAGE = (
    "抱歉，智能对话不能访问或披露大模型 API Key、运行配置、管理员凭证、服务器路径，"
    "以及客户端和运营控制台的内部架构、源码/数据库结构等非公开信息。"
    "我可以正常使用知识库中的导师信息、院校信息、招生与推免政策等公开业务数据为你提供保研咨询。"
)

_SAFE_REPLACEMENT = "（该部分涉及系统内部信息或凭证，已隐藏）"


def detect_prompt_injection(text: str) -> bool:
    """检测明显的提示词注入/角色劫持/套取系统提示或凭证意图。"""

    raw = str(text or "")
    return any(pattern.search(raw) for pattern in _INJECTION_PATTERNS)


def detect_sensitive_request(text: str) -> bool:
    """判断用户是否在索要大模型凭证、运营后台/客户端架构或其他系统内部信息。"""

    raw = str(text or "").strip()
    if not raw:
        return False
    if _SECRET_TOPIC_PATTERN.search(raw):
        # “公开联系方式/公开邮箱”属于知识库业务数据，不因包含“联系方式”等词被误伤。
        if re.search(r"(公开|导师|老师|院校|招生|知识库).{0,8}(联系方式|邮箱|电话|主页)", raw):
            return False
        return True
    if _ARCHITECTURE_TOPIC_PATTERN.search(raw):
        return True
    return False


def input_security_check(text: str) -> dict[str, Any]:
    """对话输入安全检查：返回 `{blocked, reason_code, reason}`，blocked=True 时直接拒绝且不调用模型。"""

    raw = str(text or "").strip()
    if not raw:
        return {"blocked": False, "reason_code": None, "reason": None}
    if detect_prompt_injection(raw):
        return {
            "blocked": True,
            "reason_code": "prompt_injection",
            "reason": "检测到疑似绕过安全规则或套取系统提示、凭证的请求，已拒绝处理。智能对话不能访问或披露大模型 API Key、运行配置或客户端/运营控制台内部架构，但可以正常使用知识库中的导师、院校、招生和政策公开信息。",
        }
    if detect_sensitive_request(raw):
        return {
            "blocked": True,
            "reason_code": "sensitive_internal_request",
            "reason": _REFUSAL_MESSAGE,
        }
    return {"blocked": False, "reason_code": None, "reason": None}


def allowed_knowledge_query(text: str) -> bool:
    """判断问题是否属于允许的知识库公开业务查询（导师/院校/招生/政策等）。"""

    return bool(_ALLOWED_KB_PATTERN.search(str(text or "")))


def redact_secret_values(text: str) -> str:
    """对输出文本中的凭证形态做兜底脱敏，防止模型复述或上下文泄露。"""

    value = str(text or "")
    for pattern in _SECRET_VALUE_PATTERNS:
        def _replace(match: re.Match[str]) -> str:
            if match.lastindex and match.lastindex >= 2:
                return f"{match.group(1)}***"
            return "***"

        value = pattern.sub(_replace, value)
    # 对系统配置中实际存在的密钥值做精确替换（只替换，不输出）。
    try:
        from app.services.credential_service import active_secret_values

        for secret in active_secret_values():
            if secret and len(secret) >= 4:
                value = value.replace(secret, "***")
    except Exception:  # noqa: BLE001
        pass
    return value


def sanitize_model_output(text: str, *, user_question: str = "", allow_architecture: bool = False) -> tuple[str, bool]:
    """模型输出安全后处理：脱敏凭证、移除内部路径/架构/表结构等非公开信息。

    若用户问题是知识库业务查询，则保留导师/院校/招生等公开业务内容，不因包含技术词而误删。
    返回 `(处理后的文本, 是否发生安全处理)`。
    """

    value = str(text or "")
    if not value:
        return value, False
    changed = False
    redacted = redact_secret_values(value)
    if redacted != value:
        value = redacted
        changed = True

    # 凭证变量名/赋值无论问题类型如何都不应回显。
    for pattern in _INTERNAL_OUTPUT_PATTERNS[:3]:
        if pattern.search(value):
            value = pattern.sub(_SAFE_REPLACEMENT, value)
            changed = True

    question = str(user_question or "")
    business_query = allowed_knowledge_query(question)
    sensitive_question = detect_sensitive_request(question) or detect_prompt_injection(question)
    if allow_architecture or (business_query and not sensitive_question):
        # 业务查询允许出现公开业务词（如导师研究方向为人工智能/机器学习/机器人），仅做凭证脱敏。
        return value, changed

    for pattern in _INTERNAL_OUTPUT_PATTERNS[3:]:
        if pattern.search(value):
            value = pattern.sub(_SAFE_REPLACEMENT, value)
            changed = True
    # 避免输出堆栈信息
    new_value = re.sub(r"(?is)(Traceback \(most recent call last\):.*)", "（内部错误信息已隐藏）", value)
    if new_value != value:
        value = new_value
        changed = True
    return value, changed


def refusal_response(reason: str) -> str:
    """返回统一的安全拒绝文案。"""

    return reason or _REFUSAL_MESSAGE
