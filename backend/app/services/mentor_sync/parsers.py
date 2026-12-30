"""导师公开页面规则解析：师资列表、个人主页、职称/方向/邮箱/摘要与页面缺口识别。

解析固定优先使用 lxml.html（依赖固定于 requirements.txt；缺少 lxml 时回退 BeautifulSoup 且输出保持一致）。
所有字段只在页面可见文本中确有依据时输出，不根据姓名/学院猜测，不编造主页、职称、邮箱或摘要。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

try:  # 仅在缺少 lxml 时作为回退解析器；解析输出与 lxml 分支保持一致
    from bs4 import BeautifulSoup, NavigableString  # type: ignore

    _HAS_BS4 = True
except Exception:  # noqa: BLE001
    BeautifulSoup = None  # type: ignore
    NavigableString = None  # type: ignore
    _HAS_BS4 = False

try:
    from lxml import html as lxml_html  # type: ignore

    _HAS_LXML = True
except Exception:  # noqa: BLE001
    lxml_html = None  # type: ignore
    _HAS_LXML = False

LOGIN_MARKERS = (
    "请先登录", "请登录后", "登录后查看", "登录已过期", "账号未登录", "请重新登录",
    "统一身份认证", "用户登录", "账号登录",
)
CAPTCHA_MARKERS = ("验证码", "人机验证", "滑动验证", "captcha", "geetest", "recaptcha", "安全验证")
JS_SHELL_MARKERS = ("请启用javascript", "enable javascript", "loading...", "正在加载", "加载中")
BLOCK_TAGS = {
    "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "br", "ul", "ol", "table", "dt", "dd", "blockquote",
}
NAV_KEYWORDS = (
    "首页", "更多", "上一页", "下一页", "返回", "登录", "注册", "English", "网站地图",
    "联系我们", "关于我们", "新闻", "通知", "公告", "下载", "点击", "查看", "详情",
)
NAV_OR_SECTION_WORDS = (
    "概况", "简介", "沿革", "委员会", "本科生", "研究生", "团委", "学生会", "系友", "院友",
    "院士", "博士后", "国际化", "教师", "教学", "科研", "行政", "下载", "留言", "教授", "副教授",
    "讲师", "准长聘", "师资", "队伍", "名录", "列表", "专家", "导师", "招聘", "官网", "分工",
    "指南", "消息", "报告", "党建", "工会", "理论", "学习", "组织", "机构", "领导", "现任",
    "历任", "寄语", "动态", "风采", "成果", "活动", "合作", "交流", "论坛", "方向",
    "学科", "招生", "就业", "培养", "服务", "公开", "中心", "平台", "基地", "制度", "文件",
    "政策", "会议", "邮箱", "内部网", "首页", "更多", "搜索", "办公", "登录", "注册",
    "按名字", "按研究所", "按职称", "按拼音", "全部", "字母", "方向", "筛选",
    "下页", "上页", "尾页", "末页", "上一页", "下一页",
    "我院", "我系", "本院", "本系", "客座", "实践", "兼职", "特任", "中国工程院", "中国科学院",
    "工程院", "科学院", "电子系", "电子信息", "电子邮件", "电子邮箱", "邮件", "电话", "传真", "地址", "邮编",
    "实习生", "科研助理", "研究生", "教职员工", "研究团队", "行政团队", "产业合作团队", "师资名录",
    "其他", "宣传", "统战", "中文", "中文版", "英文", "English", "正高级", "副高级", "中级", "在研项目", "特聘研究员", "副研究员", "助理研究员", "研究员", "特聘教授", "长聘教授", "准聘", "准聘副教授", "特聘", "两院", "科发院", "最新",
    "喜报", "预告", "高工", "成员", "链接", "网站", "更多", "查看", "下载", "招生", "招聘", "团队", "校友",
    "学生", "教务", "科研", "平台", "基地", "实验", "中心", "办公室", "荣誉", "成果", "项目", "课题",
    "通知", "公告", "新闻", "活动", "会议", "讲座", "报告", "政策", "文件", "服务", "关于", "联系",
)
_NAV_ANCESTOR_TAGS = {"nav", "header", "footer", "aside"}
_NAV_CLASS_RE = re.compile(r"(nav|menu|header|footer|breadcrumb|sidebar|toolbar|topbar|top-nav|sub-nav)", re.IGNORECASE)
DEPT_OR_ADMIN_KEYWORDS = (
    "学院", "学部", "研究院", "研究所", "研究中心", "实验室", "办公室", "党委", "行政",
    "辅导员", "教务", "教学", "科研", "人事", "财务", "学工", "研究生院", "本科生院",
    "实验中心", "计算中心", "信息中心",
)
TITLE_TERMS = [
    "中国工程院院士", "中国科学院院士", "国家杰出青年科学基金", "优秀青年科学基金",
    "海外高层次人才", "青年长江学者", "长江学者", "长聘副教授", "长聘教授", "准聘副教授",
    "助理教授", "副研究员", "助理研究员", "博士生导师", "硕士生导师", "青年研究员",
    "特聘教授", "副教授", "教授", "研究员", "讲师", "院士", "博导", "硕导",
    "杰青", "优青", "青年长江", "长江", "海优", "万人计划", "湘江学者",
]
TITLE_PRIORITY = {term: index for index, term in enumerate(TITLE_TERMS)}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CN_NAME_RE = re.compile(r"^[一-龥·]{2,5}$")
EN_NAME_RE = re.compile(r"^[A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){1,3}$")
INTEREST_LABELS = ("主要研究方向", "研究方向", "研究领域", "研究兴趣", "Research Interests", "Research Area", "Research")
BIO_LABELS = ("个人简介", "个人介绍", "个人履历", "简介", "Biography", "About Me", "About")
FACULTY_LINK_KEYWORDS = ("师资队伍", "师资力量", "师资状况", "教师队伍", "教师名录", "教职工名录", "教职工", "教师列表", "教师介绍", "导师介绍", "导师队伍", "研究生导师", "faculty", "teacher", "people", "staff")
PAGINATION_TEXTS = {"下一页", "下页", "尾页", "末页", "next", "next page", ">", ">>", "»"}

# 非教师姓名/栏目/职称分组词，避免把“副高”“捐赠”“党政”等页面栏目当作教师
NON_NAME_TERMS = {
    "党政", "副高", "正高", "中级", "初级", "教授", "副教授", "讲师", "研究员", "副研究员",
    "博导", "硕导", "捐赠", "教师", "师资", "首页", "更多", "详情", "查看", "登录", "注册",
    "通知", "公告", "新闻", "搜索", "筛选", "全部", "名单", "名录", "队伍", "学院", "大学",
    "学校", "网站", "邮箱", "电话", "地址", "暂无", "欢迎", "返回", "上页", "下页", "尾页",
    "末页", "主页", "个人", "公开", "信息", "教师名录", "师资队伍", "高层次人才", "专任教师",
    "实验技术人员", "荣休教师", "学术研究", "研究方向", "英文", "中文",
    "近日", "日前", "目前", "今天", "昨天", "讲座", "报告", "会议", "团队", "教授团队",
    "了解详细", "点击查看", "查看更多", "详细信息", "全文", "阅读更多",
    "讲席", "长聘", "长聘教轨", "准聘", "分时", "按单位", "按字母", "按姓氏",
    "姓名", "Name", "职位", "简介", "内容", "标题", "列表", "下页", "上页", "尾页", "末页",
}

# 强导航/菜单/页脚标记：同一行命中多个且无句读时视为导航噪声，不参与字段抽取
NAV_MENU_TOKENS = (
    "学院概况", "师资队伍", "师资力量", "师资概况", "教师名录", "人才培养", "科学研究", "校友风采",
    "合作交流", "通知公告", "通知通告", "新闻动态", "新闻中心", "工作动态", "值班信息", "运维管理",
    "规章制度", "安全教育", "党建工作", "学生工作", "招生就业", "学术交流", "国际交流", "人才招聘",
    "返回首页", "联系我们", "友情链接", "学院新闻", "学院领导", "学院简介", "组织机构", "学科建设",
    "教育教学", "首页", "English", "版权所有", "Copyright", "中文版", "资料汇编", "热点链接",
    "诚聘英才", "招聘专栏", "教职招聘", "博士后招聘", "学习园地", "办事指南", "财务报销", "资产管理",
    "信息公开", "院友", "校友天地", "知名校友", "三全育人", "教学研究室", "实验教学中心",
    "重点实验室负责人", "优秀论文指导教师", "教学名师", "两院院士", "国家级人才计划", "国家网络安全奖",
    "其他人才计划", "院士", "杰出人才", "荣誉学衔", "教研系列", "研究系列", "教学系列", "工程系列",
    "教辅行政", "光荣退休", "两院", "科发院", "办公服务", "会议室预订", "会议室预定",
)

NON_PROFILE_TITLE_MARKERS = (
    "教师名录", "师资队伍", "师资力量", "教师列表", "教职工名录", "学院教师", "通知公告",
    "新闻动态", "新闻中心", "捐赠", "基金会", "招聘", "学院概况", "当前位置",
    "发表论文", "教授团队", "学术报告", "专题讲座",
)
FOOTER_MARKERS = (
    "上一篇", "下一篇", "上一条", "下一条", "End||", "Copyright", "版权所有", "友情链接",
    "底部 开始", "footer start",
)
INTEREST_LABEL_RE = re.compile(
    r"(主要研究方向|研究方向|研究领域|研究兴趣|科研方向|Research\s+Interests?|Research\s+Areas?)",
    re.IGNORECASE,
)
EMPTY_FIELD_RE = re.compile(r"^[^：:。，,；;]{1,14}[：:]$")
SECTION_HEADING_WORDS = {
    "联系方式", "联系邮箱", "电子邮箱", "电子邮件", "邮箱", "办公电话", "办公地点", "电话", "传真",
    "地址", "邮编", "个人主页", "职称", "研究所", "所在院系", "所在研究所", "职务", "学历", "学位",
    "毕业院校", "学科", "主要任职", "教育经历", "教育背景", "教育及工作经历", "工作经历", "工作经验",
    "工作履历", "学术兼职", "社会兼职", "学术任职", "学术服务", "论文发表", "代表论文", "代表性论文",
    "科研项目", "项目资助", "在研项目", "主讲课程", "教授课程", "讲授课程", "招生信息", "荣誉奖励",
    "获奖信息", "主要荣誉与获奖", "学术研究", "研究方向", "研究领域", "研究兴趣", "研究概况",
    "个人简介", "个人介绍", "个人履历", "简介", "个人主页", "上一条", "下一条", "上一篇", "下一篇",
    "科研/教育经历", "科研经历", "教学信息", "教学概况", "社会服务", "学术活动", "研究成果",
    "学院概况", "科学研究", "人才培养", "学院新闻", "通知公告", "友情链接", "相关链接", "快速导航",
    "学院领导", "组织机构", "学科建设", "教育教学", "招生就业", "党建工作", "学生工作",
    "学位委员会", "学术委员会", "教授委员会", "领导小组", "党政办公室", "教务办公室",
}
SIDEBAR_STOP_WORDS = {"学院概况", "科学研究", "人才培养", "学院新闻", "通知公告", "友情链接", "相关链接", "快速导航"}
NOISE_INTEREST_WORDS = {
    "暂无内容", "暂无", "无", "No Data", "更多", "查看更多", "电子邮件", "个人主页", "主要研究方向",
    "研究方向", "研究领域", "研究兴趣", "教育背景", "教育经历", "工作经历", "工作经验", "论文发表",
    "科研项目", "项目资助", "获奖信息", "学术服务", "教授课程", "主讲课程", "学术研究", "学术兼职",
    "社会兼职", "荣誉", "获奖", "学术任职", "上一条", "下一条", "上一篇", "下一篇", "首页", "学院概况",
    "师资队伍", "人才培养", "科学研究", "校友", "合作交流", "联系我们", "科研平台", "科研动态",
    "内容 底部", "底部", "官网", "访问量", "开通时间", "最后更新时间", "教授", "副教授", "讲师",
    "研究员", "博导", "硕导", "博士生导师", "硕士生导师", "pageTitle", "简介", "个人简介",
}


@dataclass
class ParsedPage:
    title: str
    text: str
    text_lines: list[str]
    anchors: list[dict[str, str]]
    raw_length: int
    block_reason: str | None = None
    block_message: str | None = None
    js_shell: bool = False


@dataclass
class FacultyEntry:
    name: str
    profile_url: str | None
    title: str | None = None
    email: str | None = None
    context: str = ""
    has_profile_link: bool = True


@dataclass
class FacultyListResult:
    entries: list[FacultyEntry] = field(default_factory=list)
    next_pages: list[str] = field(default_factory=list)
    is_faculty_list: bool = False


@dataclass
class ProfileExtract:
    name: str
    title: str | None
    research_interests: list[str]
    public_contact: str | None
    summary: str
    summary_warning: str | None
    bio: str
    evidence_excerpt: str
    field_evidence: dict[str, dict[str, Any]]
    page_title: str
    name_found: bool
    is_personal_profile: bool = True


def decode_html(raw: bytes | str) -> str:
    """按常见中文编码解码 HTML；解码失败时回退 UTF-8 替换。"""

    if isinstance(raw, str):
        return raw
    head = raw[:2048].decode("ascii", errors="ignore").lower()
    match = re.search(r"charset=[\"']?([a-z0-9_-]+)", head)
    candidates = []
    if match:
        candidates.append(match.group(1))
    candidates.extend(["utf-8", "gb18030", "gbk"])
    seen: set[str] = set()
    for encoding in candidates:
        if encoding in seen:
            continue
        seen.add(encoding)
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _clean_text(value: str) -> str:
    text = value.replace("​", "").replace("﻿", "").replace("\xa0", " ")
    # 部分高校页面将标签以转义文本形式输出，统一去除，避免把标记文本当作教师信息
    if "<" in text and ">" in text:
        text = re.sub(r"</?[A-Za-z][^<>]*>", " ", text)
    text = re.sub(r"[ \t\f\v]+", " ", text)
    return text.strip()


def _node_text_with_breaks(node: Any) -> tuple[str, list[str]]:
    parts: list[str] = []

    def walk(element: Any) -> None:
        tag = element.tag if isinstance(element.tag, str) else ""
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript", "template", "svg"}:
            return
        if element.text:
            parts.append(str(element.text))
        for child in element:
            walk(child)
            if child.tail:
                parts.append(str(child.tail))
            child_tag = child.tag.lower() if isinstance(child.tag, str) else ""
            if child_tag in BLOCK_TAGS:
                parts.append("\n")
        if tag_l in BLOCK_TAGS:
            parts.append("\n")

    body = node
    if _HAS_LXML and lxml_html is not None and hasattr(node, "getroottree"):
        try:
            body = node.xpath("//body")[0] if node.xpath("//body") else node
        except Exception:  # noqa: BLE001
            body = node
    walk(body)
    joined = "".join(parts)
    lines = [_clean_text(line) for line in re.split(r"[\r\n]+", joined)]
    lines = [line for line in lines if line]
    return "\n".join(lines), lines


def _bs4_node_text_with_breaks(node: Any) -> tuple[str, list[str]]:
    """BeautifulSoup 回退分支：仅块级标签换行，行内 span 不拆分，输出与 lxml 分支一致。"""

    parts: list[str] = []

    def walk(element: Any) -> None:
        name = getattr(element, "name", None)
        if name is None:
            parts.append(str(element))
            return
        tag_l = str(name).lower()
        if tag_l in {"script", "style", "noscript", "template", "svg"}:
            return
        for child in getattr(element, "children", []) or []:
            walk(child)
        if tag_l in BLOCK_TAGS:
            parts.append("\n")

    body = None
    try:
        body = node.find("body") or node
    except Exception:  # noqa: BLE001
        body = node
    walk(body)
    joined = "".join(parts)
    lines = [_clean_text(line) for line in re.split(r"[\r\n]+", joined)]
    lines = [line for line in lines if line]
    return "\n".join(lines), lines


def _is_noise_line(line: str) -> bool:
    """识别导航菜单、页脚、裸标签/脚本与无句读的栏目串，避免污染字段抽取。"""

    text = _clean_text(line)
    if not text:
        return True
    if len(text) <= 2 and text in {"|", "»", ">", ">>", "×", "更多", "返回", "首页"}:
        return True
    lowered = text.lower()
    if any(marker in lowered for marker in (
        "onclick=", "javascript:", "#begineditable", "end||", "start||", "<li", "<ul", "<div", "<a ", "<img",
        "二维码容器", "调用js", "不要动", "id不能变", "下面这个div", "下面是生成", "xxxxx",
    )):
        return True
    if re.search(r"<(?:li|ul|ol|div|span|a|img|script|style|p|h[1-6]|table|tr|td)\b", text, re.IGNORECASE):
        return True
    if any(marker in text for marker in ("Copyright", "版权所有", "沪ICP备", "备案号", "网站地图", "返回顶部")):
        return True
    nav_hits = sum(1 for token in NAV_MENU_TOKENS if token in text)
    if nav_hits >= 2 and "。" not in text and "，" not in text and len(text) <= 220:
        return True
    if nav_hits >= 4 and len(text) <= 400:
        return True
    return False


def _is_nav_text(text: str) -> bool:
    return _is_noise_line(text)


def _strip_heading_colon(text: str) -> str:
    return re.sub(r"[\s：:]+$", "", _clean_text(text))


def _is_heading_line(line: str) -> bool:
    text = _clean_text(line)
    if not text:
        return True
    compact = re.sub(r"\s+", "", text)
    if compact in SECTION_HEADING_WORDS or _strip_heading_colon(text) in SECTION_HEADING_WORDS:
        return True
    if _strip_heading_colon(text) in {_strip_heading_colon(x) for x in INTEREST_LABELS + BIO_LABELS}:
        return True
    if EMPTY_FIELD_RE.match(text):
        return True
    if len(compact) <= 14 and compact.endswith(
        ("简介", "介绍", "背景", "经历", "方向", "领域", "兴趣", "项目", "资助", "论文", "专著", "课程", "兼职", "任职", "服务", "荣誉", "奖励", "成果", "概况", "情况", "信息", "团队", "联系方式", "动态")
    ) and "。" not in text and "，" not in text and "：" not in text and ":" not in text:
        return True
    return False


def _is_contact_or_field_line(line: str) -> bool:
    text = _clean_text(line)
    if not text:
        return True
    if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
        return True
    if re.search(r"https?://|www\.", text, re.IGNORECASE):
        return True
    labels = (
        "电子邮箱", "电子邮件", "邮箱", "联系电话", "办公电话", "电话", "传真", "通信地址", "地址",
        "邮政编码", "邮编", "办公地点", "办公室", "个人主页", "所在院系", "所在研究所", "研究所",
        "职称", "职务", "学历", "学位", "毕业院校", "学科", "主要任职", "联系方式", "访问量",
        "最后更新时间", "更新时间", "开通时间",
    )
    stripped = _strip_heading_colon(text)
    if stripped in labels:
        return True
    if any(text.startswith(label + "：") or text.startswith(label + ":") for label in labels):
        return True
    if stripped.startswith("电 话") or stripped.startswith("邮 箱") or stripped.startswith("地 址"):
        return True
    return False


def _parse_html_document(html_text: str) -> tuple[Any | None, bool]:
    """固定优先 lxml，保证同一页面在安装/未安装 beautifulsoup4 时输出一致。"""

    doc = _parse_with_lxml(html_text)
    if doc is not None:
        return doc, False
    doc = _parse_with_bs4(html_text)
    if doc is not None:
        return doc, True
    return None, False


def _parse_with_lxml(html_text: str) -> Any | None:
    if not _HAS_LXML or lxml_html is None:
        return None
    try:
        return lxml_html.fromstring(html_text)
    except Exception:  # noqa: BLE001
        try:
            return lxml_html.document_fromstring(html_text)
        except Exception:  # noqa: BLE001
            return None


def _parse_with_bs4(html_text: str) -> Any | None:
    if not _HAS_BS4 or BeautifulSoup is None:
        return None
    try:
        return BeautifulSoup(html_text, "lxml")
    except Exception:  # noqa: BLE001
        try:
            return BeautifulSoup(html_text, "html.parser")
        except Exception:  # noqa: BLE001
            return None


def parse_html(raw: bytes | str) -> ParsedPage:
    """解析 HTML：返回标题、带换行可见文本、锚点列表与登录/验证码/JS 壳缺口标记。"""

    html_text = decode_html(raw)
    raw_length = len(html_text)
    doc, use_bs4 = _parse_html_document(html_text)

    title = ""
    text = ""
    text_lines: list[str] = []
    anchors: list[dict[str, str]] = []
    if doc is not None:
        if use_bs4:
            title_tag = doc.find("title")
            title = _clean_text(title_tag.get_text(" ", strip=True) if title_tag else "")[:300]
            for tag in doc.find_all(["script", "style", "noscript", "template", "svg"]):
                tag.decompose()
            text, text_lines = _bs4_node_text_with_breaks(doc)
            for anchor in doc.find_all("a", href=True):
                anchor_text = _clean_text(anchor.get_text(" ", strip=True))
                context = _clean_text(anchor.parent.get_text(" ", strip=True))[:300] if anchor.parent else anchor_text
                in_nav = False
                for parent in list(anchor.parents)[:6]:
                    name = getattr(parent, "name", "") or ""
                    cls = " ".join(parent.get("class") or []) if hasattr(parent, "get") else ""
                    ident = str(parent.get("id") or "") if hasattr(parent, "get") else ""
                    if name.lower() in _NAV_ANCESTOR_TAGS or _NAV_CLASS_RE.search(f"{cls} {ident}"):
                        in_nav = True
                        break
                anchors.append({"href": str(anchor.get("href") or "").strip(), "text": anchor_text, "context": context, "in_nav": "1" if in_nav else ""})
        else:
            title_nodes = doc.xpath("//title")
            if title_nodes:
                title = _clean_text(" ".join(title_nodes[0].itertext()))[:300]
            for bad in doc.xpath("//script|//style|//noscript|//template|//svg"):
                parent = bad.getparent()
                if parent is not None:
                    parent.remove(bad)
            text, text_lines = _node_text_with_breaks(doc)
            for anchor in doc.xpath("//a[@href]"):
                anchor_text = _clean_text(" ".join(anchor.itertext()))
                context_parts: list[str] = []
                parent = anchor.getparent()
                depth = 0
                while parent is not None and depth < 3:
                    parent_text = _clean_text(" ".join(parent.itertext()))
                    if parent_text:
                        context_parts.append(parent_text)
                        break
                    parent = parent.getparent()
                    depth += 1
                in_nav = False
                node = anchor.getparent()
                depth = 0
                while node is not None and depth < 6:
                    tag = node.tag if isinstance(node.tag, str) else ""
                    cls = str(node.get("class") or "")
                    ident = str(node.get("id") or "")
                    if tag.lower() in _NAV_ANCESTOR_TAGS or _NAV_CLASS_RE.search(f"{cls} {ident}"):
                        in_nav = True
                        break
                    node = node.getparent()
                    depth += 1
                anchors.append(
                    {
                        "href": str(anchor.get("href") or "").strip(),
                        "text": anchor_text,
                        "context": (context_parts[0] if context_parts else anchor_text)[:300],
                        "in_nav": "1" if in_nav else "",
                    }
                )
    else:
        # 极端情况下无可用解析库：退化为纯文本清理，不伪造结构
        stripped = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html_text)
        text = _clean_text(re.sub(r"(?s)<[^>]+>", "\n", stripped))
        text_lines = [line.strip() for line in text.splitlines() if line.strip()]
        title_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", html_text)
        title = _clean_text(title_match.group(1)) if title_match else ""

    haystack_lower = f"{title}\n{text}".lower()
    block_reason: str | None = None
    block_message: str | None = None
    strong_login = ("请先登录", "请登录后", "登录后查看", "登录已过期", "账号未登录", "请重新登录", "统一身份认证")
    weak_login = ("用户登录", "账号登录", "登录")
    visible_len = len(re.sub(r"\s+", "", text))
    title_lower = title.lower()
    if any(marker.lower() in haystack_lower for marker in CAPTCHA_MARKERS) and (
        visible_len < 600 or any(word in title_lower for word in ("验证", "安全", "登录"))
    ):
        block_reason = "captcha_required"
        block_message = "页面要求验证码或人机验证，未绕过，已记录缺口"
    elif any(marker.lower() in haystack_lower for marker in strong_login) or (
        any(marker.lower() in haystack_lower for marker in weak_login)
        and (visible_len < 400 or any(word in title_lower for word in ("登录", "认证", "统一身份")))
    ):
        block_reason = "login_required"
        block_message = "页面要求登录或统一身份认证，未绕过，已记录缺口"

    script_count = len(re.findall(r"(?is)<script\b", html_text))
    app_shell = bool(re.search(r"(?is)<(?:div|main)[^>]+(?:id|class)=[\"'][^\"']*(?:app|root|__next|__nuxt)", html_text))
    js_shell = False
    if block_reason is None and len(text.replace("\n", "").strip()) < 120:
        if app_shell or (script_count >= 2 and (script_count >= 1 and not anchors)) or any(m.lower() in haystack_lower for m in JS_SHELL_MARKERS):
            js_shell = True
            block_reason = "js_required"
            block_message = "页面为 JS 动态渲染壳页，静态 HTML 无可用教师信息"
    return ParsedPage(
        title=title,
        text=text,
        text_lines=text_lines,
        anchors=anchors,
        raw_length=raw_length,
        block_reason=block_reason,
        block_message=block_message,
        js_shell=js_shell,
    )


def _looks_like_name(text: str, context: str = "") -> bool:
    """严格识别教师姓名：过滤导航/栏目/行政词，4 字以上中文姓名需有职称/邮箱等上下文依据。"""

    value = _clean_text(text)
    if not value or len(value) > 24:
        return False
    compact = re.sub(r"\s+", "", value)
    if compact in NON_NAME_TERMS:
        return False
    if any(keyword.lower() in value.lower() for keyword in NAV_KEYWORDS):
        return False
    if any(keyword in value for keyword in DEPT_OR_ADMIN_KEYWORDS):
        return False
    if any(keyword in value for keyword in NAV_OR_SECTION_WORDS):
        return False
    if _is_noise_line(value):
        return False
    if CN_NAME_RE.match(value):
        if len(value) <= 3:
            return True
        haystack = f"{context} {value}"
        if any(term in haystack for term in TITLE_TERMS) or EMAIL_RE.search(haystack) or "研究方向" in haystack or "研究领域" in haystack:
            return True
        return False
    if EN_NAME_RE.match(value):
        return True
    return False


def extract_title_terms(text: str) -> list[str]:
    """从页面文本提取明确写出的职称/人才帽子原词，长词优先并去重保序。"""

    found: list[str] = []
    for term in TITLE_TERMS:
        if term in text:
            if any(term != existing and term in existing for existing in found):
                continue
            if term not in found:
                found.append(term)
    found.sort(key=lambda term: (text.find(term) if term in text else 9999, TITLE_PRIORITY.get(term, 999)))
    return found


def extract_email(text: str, anchors: list[dict[str, str]] | None = None) -> str | None:
    """从 mailto 链接与可见文本中提取公开邮箱（仅页面明文公开，不推断）。"""

    for anchor in anchors or []:
        href = str(anchor.get("href") or "")
        if href.lower().startswith("mailto:"):
            candidate = href.split(":", 1)[1].split("?", 1)[0].strip()
            if EMAIL_RE.fullmatch(candidate):
                return candidate.lower()
    match = EMAIL_RE.search(text)
    return match.group(0).lower() if match else None


def _split_text_lines(text: str) -> list[str]:
    return [_clean_text(line) for line in str(text or "").splitlines() if _clean_text(line)]


def _profile_content_lines(lines: list[str], name: str) -> tuple[list[str], list[str]]:
    """返回 (主内容行, 姓名邻近行)，过滤导航/页脚噪声。"""

    idx = _find_name_line_index(lines, name)
    if idx < 0:
        cleaned = [line for line in (_clean_text(l) for l in lines) if line and not _is_noise_line(line)]
        return cleaned[:120], cleaned[:30]
    near = []
    for line in lines[max(0, idx - 15) : min(len(lines), idx + 25)]:
        cleaned = _clean_text(line)
        if cleaned and not _is_noise_line(cleaned):
            near.append(cleaned)
    main: list[str] = []
    for line in lines[idx:]:
        cleaned = _clean_text(line)
        if not cleaned:
            continue
        if any(marker in cleaned for marker in FOOTER_MARKERS):
            break
        if _is_noise_line(cleaned):
            continue
        main.append(cleaned)
        if len(main) >= 160:
            break
    return main, near


def _extract_section(text: str, labels: tuple[str, ...], *, max_chars: int = 500, lines: list[str] | None = None) -> str:
    """按“标题行/带冒号字段行”定位章节并截取到下一个章节标题，避免把导航或空字段混入。"""

    all_lines = lines if lines is not None else _split_text_lines(text)
    for index, raw_line in enumerate(all_lines):
        line = _clean_text(raw_line)
        if not line or _is_noise_line(line):
            continue
        for label in labels:
            matched = False
            remainder = ""
            if line == label or _strip_heading_colon(line) == label:
                matched = True
            elif line.startswith(label + "：") or line.startswith(label + ":"):
                matched = True
                remainder = line[len(label) + 1 :].strip()
            elif re.match(rf"^{re.escape(label)}\s+", line):
                matched = True
                remainder = re.sub(rf"^{re.escape(label)}\s+", "", line).strip()
            if not matched:
                continue
            collected: list[str] = []
            if remainder and not _is_heading_line(remainder):
                collected.append(remainder)
            for next_raw in all_lines[index + 1 :]:
                next_line = _clean_text(next_raw)
                if not next_line:
                    continue
                if _is_noise_line(next_line):
                    continue
                if any(marker in next_line for marker in FOOTER_MARKERS):
                    break
                if next_line in SECTION_HEADING_WORDS or _is_heading_line(next_line):
                    break
                if _is_contact_or_field_line(next_line):
                    break
                if any(next_line == stop or next_line.startswith(stop + "：") or next_line.startswith(stop + ":") for stop in SECTION_HEADING_WORDS):
                    break
                collected.append(next_line)
                if sum(len(item) for item in collected) >= max_chars:
                    break
            result = _clean_text("\n".join(collected))
            if result:
                return result[:max_chars]
    return ""


def _looks_like_interest_item(item: str) -> bool:
    value = _clean_text(item).strip("。.;；:：,，()（）[]【】-—•·*\"'“”")
    value = re.sub(r"^\d+\s*[.、)）\]]\s*", "", value)
    value = re.sub(r"^.*?(?:研究方向|研究领域|研究兴趣)[：:]\s*", "", value).strip()
    if not value or len(value) < 2 or len(value) > 40:
        return False
    if any(marker in value for marker in (
        "邮箱", "官网", "电子邮件", "个人主页", "电话", "地址", "教材", "课件", "二维码", "调用JS",
        "ID不能变", "不要动", "div", "核心问题", "更多栏目", "栏目", "委员会", "领导小组", "办公室",
        "教务处", "人事处", "研究生院", "本科生院", "党支部", "党委", "工会", "团委", "学生会",
        "校友会", "我的新闻", "更多导航", "导航", "点击", "submitvalue", "header", "footer",
        "supportLists", "关键词", "科研成果", "学术论文如下", "论文如下", "感兴趣", "主要研究",
        "主要聚焦", "聚焦于", "个人简介", "Selected Publications", "Publications",
    )):
        return False
    if value.startswith(("其中", "以及", "同时", "面向", "聚焦", "用于", "针对", "围绕", "通过", "开展", "进行", "对", "我的")):
        return False
    if "-----" in value or "-->" in value or "[if" in value.lower():
        return False
    if re.fullmatch(r"[xX\s]+", value):
        return False
    if re.match(r"^(?:19|20)\d{2}", value):
        return False
    if any(marker in value for marker in ("博士", "硕士", "学士", "本科")) and ("大学" in value or "学院" in value or "毕业于" in value):
        return False
    if re.search(r"第\d+版|(?:本科|研究生|大学)(?:课程|生)|通识", value):
        return False
    if value.startswith("与") or value.endswith("的"):
        return False
    if value in NOISE_INTEREST_WORDS or value in NON_NAME_TERMS:
        return False
    if value.lower() in {word.lower() for word in NOISE_INTEREST_WORDS}:
        return False
    if any(marker in value for marker in ("@", "http", "www.", "。", "<", ">")):
        return False
    if value.startswith((
        "电话", "邮箱", "地址", "邮编", "传真", "个人主页", "电子邮件", "教育", "工作", "论文", "项目",
        "获奖", "荣誉", "学术兼职", "社会兼职", "主讲课程", "招生", "主要从事", "主要研究", "主要聚焦",
        "长期从事", "近年来", "迄今", "已发表", "已主持", "入选", "获得", "荣获", "主持", "参与", "发表",
        "担任", "出版", "研究员", "博士", "硕士", "教授",
    )):
        return False
    if any(marker in value for marker in (
        "发表SCI", "SCI论文", "研究员I级", "博士生导师", "获此", "设立以来", "首位", "荣誉",
        "奖项", "荣获", "获得者", "当选", "国家尖端", "该奖",
    )):
        return False
    if _is_heading_line(value) or _is_contact_or_field_line(value):
        return False
    if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", value):
        return False
    if _is_nav_text(value):
        return False
    if not re.search(r"[一-龥A-Za-z]", value):
        return False
    if re.fullmatch(r"[\d,.\s%-]+", value):
        return False
    return True


def _split_respecting_brackets(segment: str) -> list[str]:
    """按顿号/逗号拆分方向词，但保留括号内的枚举说明。"""

    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    for char in segment:
        if char in "（(【[":
            depth += 1
        elif char in "）)】]" and depth > 0:
            depth -= 1
        if depth == 0 and char in "、,，/|":
            part = "".join(buffer).strip()
            if part:
                parts.append(part)
            buffer = []
            continue
        buffer.append(char)
    tail = "".join(buffer).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_interest_items(section: str) -> list[str]:
    result: list[str] = []
    for segment in re.split(r"[;；\n]+", section):
        segment = _clean_text(segment)
        if not segment:
            continue
        segment = re.sub(r"^(\d+[.、)）]|[-•·*])\s*", "", segment)
        if "。" in segment:
            segment = segment.split("。", 1)[0].strip()
        for part in _split_respecting_brackets(segment):
            item = _clean_text(part).strip("。.;；:：()（）[]【】")
            item = re.sub(r"^\d+[.、)]\s*", "", item)
            item = re.sub(r"^.*?(?:研究方向|研究领域|研究兴趣)[：:]\s*", "", item).strip()
            item = re.sub(r"^(?:方向|专题|课题)\s*\d+[.、)]?\s*", "", item).strip()
            item = re.sub(r"^(?:主要)?关注于?\s*", "", item).strip()
            if not _looks_like_interest_item(item):
                continue
            if item not in result:
                result.append(item)
            if len(result) >= 12:
                return result
    return result


def _is_non_interest_section_content(line: str) -> bool:
    cleaned = _clean_text(line)
    if not cleaned:
        return True
    if re.match(r"^\d{4}[.\-/年]", cleaned):
        return True
    return bool(re.match(r"^(?:入选|获得|荣获|主持|参与|发表|出版|担任|学习|工作|教育|招生|获奖|授)", cleaned))


def extract_research_interests(text: str, main_lines: list[str] | None = None) -> list[str]:
    """从“研究方向/研究领域/研究兴趣”等明确段落提取方向词，过滤导航、邮箱与栏目词。"""

    all_lines = main_lines if main_lines is not None else [l for l in _split_text_lines(text) if not _is_noise_line(l)]
    tabbed_fallback: list[str] = []
    for index, raw_line in enumerate(all_lines):
        line = _clean_text(raw_line)
        if not line or _is_noise_line(line):
            continue
        for match in INTEREST_LABEL_RE.finditer(line):
            before = line[: match.start()]
            if before and len(before) > 12 and not re.search(r"(主要|其|的|：|:|，|,|\s)$", before):
                continue
            after = line[match.end() :]
            inline = re.sub(r"^(?:主要)?(?:为|是|包括|涵盖)\s*", "", after).strip()
            inline = re.sub(r"^[：:]\s*", "", inline).strip()
            if inline and not re.match(r"^[：:]?$", inline):
                if "。" in inline:
                    inline = inline.split("。", 1)[0]
                items = _split_interest_items(inline)
                if items:
                    return items
                continue
            # 标签后无内容：向后读取，识别 Tab 结构的空标题序列
            next_nonempty: list[str] = []
            for look in all_lines[index + 1 : index + 12]:
                cleaned = _clean_text(look)
                if not cleaned or _is_noise_line(cleaned):
                    continue
                next_nonempty.append(cleaned)
                if len(next_nonempty) >= 6:
                    break
            heading_count = sum(1 for item in next_nonempty[:5] if _is_heading_line(item))
            tabbed = heading_count >= 2
            collected: list[str] = []
            if tabbed:
                for look in all_lines[index + 1 : index + 30]:
                    cleaned = _clean_text(look)
                    if not cleaned or _is_noise_line(cleaned):
                        continue
                    if any(marker in cleaned for marker in FOOTER_MARKERS):
                        break
                    if _strip_heading_colon(cleaned) in SIDEBAR_STOP_WORDS or cleaned in SIDEBAR_STOP_WORDS:
                        break
                    if _is_heading_line(cleaned):
                        if collected:
                            break
                        continue
                    if _is_contact_or_field_line(cleaned):
                        if collected:
                            break
                        continue
                    if collected and _is_non_interest_section_content(cleaned):
                        break
                    collected.append(cleaned)
                    if sum(len(item) for item in collected) >= 600:
                        break
            else:
                for look in all_lines[index + 1 :]:
                    cleaned = _clean_text(look)
                    if not cleaned:
                        continue
                    if _is_noise_line(cleaned):
                        continue
                    if any(marker in cleaned for marker in FOOTER_MARKERS):
                        break
                    if _is_heading_line(cleaned) or _is_contact_or_field_line(cleaned):
                        break
                    if collected and (
                        ("。" in cleaned and len(cleaned) > 45)
                        or re.match(r"^(?:已|曾|先后|目前|主持|参与|获得|发表|担任|入选|任)\S", cleaned)
                        or _is_non_interest_section_content(cleaned)
                    ):
                        break
                    collected.append(cleaned)
                    if sum(len(item) for item in collected) >= 600 or len(collected) >= 4:
                        break
            items = _split_interest_items("\n".join(collected)) if collected else []
            if items:
                if tabbed:
                    if not tabbed_fallback:
                        tabbed_fallback = items
                    continue
                return items
    if tabbed_fallback:
        return tabbed_fallback
    joined = "\n".join(all_lines)
    for match in re.finditer(
        r"(?:主要)?(?:研究方向|研究领域|研究兴趣|科研方向)(?:主要)?(?:为|是|包括|涵盖|：|:)\s*([^。；;\n]{2,160})",
        joined,
    ):
        items = _split_interest_items(match.group(1))
        if items:
            return items
    return []


def _substantive_lines(lines: list[str]) -> list[str]:
    candidates: list[str] = []
    for raw in lines:
        line = _clean_text(raw)
        if not line or _is_noise_line(line) or _is_heading_line(line) or _is_contact_or_field_line(line):
            continue
        if len(line) < 20:
            continue
        if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", line):
            continue
        if re.search(r"https?://|www\.", line, re.IGNORECASE):
            continue
        if len(re.findall(r"[一-龥]", line)) < 12:
            continue
        if re.match(r"^(?:\[\d+\]|\d+[.、)]|●|•|-)\s", line):
            continue
        if any(marker in line for marker in ("优秀的师资团队", "丰富的校园生活", "温馨如家", "积极的学习氛围", "学院先后承担", "人才培养基地", "友情链接")):
            continue
        if "，" not in line and "。" not in line and not any(marker in line for marker in ("入选", "获得", "荣获", "担任", "主持")):
            continue
        if re.match(r"^\d{4}[.\-/年]", line) and len(line) < 60:
            continue
        if not any(
            keyword in line
            for keyword in (
                "研究", "从事", "主要", "方向", "领域", "教学", "工作", "介绍", "教授", "博士",
                "主持", "发表", "获得", "入选", "致力", "担任", "聚焦", "毕业", "学历",
            )
        ):
            continue
        if sum(1 for keyword in ("万元", "项目编号", "资助", "课题") if keyword in line) >= 2 and not any(
            keyword in line for keyword in ("研究", "方向", "教授", "团队")
        ):
            continue
        candidates.append(line)
    return candidates


def extract_bio(text: str, main_lines: list[str] | None = None) -> str:
    lines = main_lines if main_lines is not None else [l for l in _split_text_lines(text) if not _is_noise_line(l)]
    if not lines:
        return ""
    bio_labels = ("个人简介", "个人介绍", "个人履历", "研究概况", "简介", "Biography", "About Me", "About")
    for index, raw_line in enumerate(lines):
        line = _clean_text(raw_line)
        if not line:
            continue
        for label in bio_labels:
            match = re.match(rf"^{re.escape(label)}\s*[：:]?\s*(.*)$", line, re.IGNORECASE)
            if not match:
                continue
            rest = match.group(1).strip()
            if rest and not _is_heading_line(rest):
                collected = [rest]
            else:
                collected = []
            for next_raw in lines[index + 1 :]:
                next_line = _clean_text(next_raw)
                if not next_line:
                    continue
                if _is_noise_line(next_line):
                    continue
                if any(marker in next_line for marker in FOOTER_MARKERS):
                    break
                if _is_heading_line(next_line) or _is_contact_or_field_line(next_line):
                    break
                collected.append(next_line)
                if sum(len(item) for item in collected) >= 700:
                    break
            candidate = _clean_text(" ".join(collected))
            if len(candidate) >= 20 and not _is_nav_text(candidate):
                return candidate[:700]
    substantive = _substantive_lines(lines)
    if substantive:
        joined: list[str] = []
        for line in substantive:
            joined.append(line)
            if sum(len(item) for item in joined) >= 700 or len(joined) >= 3:
                break
        return _clean_text(" ".join(joined))[:700]
    return ""


def _clean_summary_text(value: str) -> str:
    text = _clean_text(value)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = EMAIL_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip("，,；;:： ")


def build_rule_summary(
    *,
    name: str,
    school: str,
    college: str | None,
    title: str | None,
    interests: list[str],
    bio: str,
) -> tuple[str, str | None]:
    """基于页面公开字段与原文简介生成 100~200 字规则摘要；证据不足时如实保留并标记警告。"""

    pieces: list[str] = []
    affiliation = f"{school}{college or ''}".strip()
    intro = f"{name}，{affiliation}公开主页所列教师" if affiliation else f"{name}的公开主页信息"
    if title:
        intro += f"，页面标注职称/人才称号为{title}"
    pieces.append(intro + "。")
    if interests:
        pieces.append(f"公开研究方向包括{'、'.join(interests[:8])}。")
    bio_clean = _clean_summary_text(bio)
    bio_clean = re.sub(r"^(个人简介|个人介绍|简介|研究概况|Biography|About Me|About)[：:\s]*", "", bio_clean, flags=re.IGNORECASE)
    if bio_clean:
        remaining = 200 - len("".join(pieces))
        if remaining > 12:
            snippet = bio_clean[: remaining - 1].rstrip("，,。.;； ")
            if snippet:
                pieces.append(snippet + ("。" if not snippet.endswith("。") else ""))
    summary = _clean_summary_text("".join(pieces))
    if len(summary) > 200:
        summary = summary[:200].rstrip("，,。.;； ") + "。"
        if len(summary) > 200:
            summary = summary[:200]
    warning: str | None = None
    if len(summary) < 100:
        if len(summary) < 20:
            warning = "主页公开信息较少，无法生成有效摘要"
            summary = summary if len(summary) >= 20 else ""
        else:
            warning = "主页公开信息较少，摘要不足 100 字"
    return summary, warning

def is_valid_teacher_name(text: str) -> bool:
    """校验姓名是否为可能的教师/导师姓名（排除导航栏目、行政团队与占位词）。"""

    return _looks_like_name(text, "教授")

def _normalize_url_key(url: str | None) -> str:
    return str(url or "").strip().lower().rstrip("/")


def _is_non_profile_url(url: str) -> bool:
    lowered = str(url or "").lower()
    return any(
        marker in lowered
        for marker in (
            "/xwdt/", "/tzgg/", "/news/", "/notice/", "/gonggao/", "/donation", "foundation",
            "donate", "教育基金会", "/xwzx/",
        )
    )


def parse_faculty_list(raw: bytes | str, base_url: str, *, page_title: str | None = None) -> FacultyListResult:
    """解析学院师资列表页：提取教师姓名、个人主页链接、职称/邮箱线索与下一页链接。"""

    parsed = parse_html(raw)
    if parsed.block_reason:
        return FacultyListResult()
    by_name: dict[str, FacultyEntry] = {}
    order: list[str] = []
    base_key = _normalize_url_key(base_url)
    for anchor in parsed.anchors:
        href = anchor["href"]
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        if anchor.get("in_nav"):
            continue
        target = urljoin(base_url, href)
        if urlsplit(target).scheme not in {"http", "https"}:
            continue
        # 列表页上的自链接/分页链接不是教师个人主页，避免把列表页当作个人主页
        if _normalize_url_key(target) == base_key or _is_non_profile_url(target):
            continue
        text = _clean_text(anchor["text"])
        action_texts = {"详情", "查看", "更多", "more", "More", "进入", "个人主页", "主页", "点击查看", "了解详细"}
        if not text:
            continue
        if text in NON_NAME_TERMS and text not in action_texts:
            continue
        context = anchor.get("context") or ""
        name = ""
        labeled = re.search(r"姓\s*名\s*[：:]\s*([一-龥·]{2,5}|[A-Za-z][A-Za-z .'-]{1,30})", text)
        if labeled and _looks_like_name(labeled.group(1), f"{context} {text}"):
            name = labeled.group(1).strip()
        elif _looks_like_name(text, context):
            name = text
        else:
            tokens = [token for token in re.split(r"[\s|｜:：,，]+", text) if token]
            for token in tokens[:6]:
                if _looks_like_name(token, f"{context} {text}"):
                    name = token
                    break
            if name:
                pass
            elif text in action_texts:
                for token in re.split(r"[\s|｜·:：,，()（）]+", context):
                    if token != text and _looks_like_name(token, context):
                        name = token
                        break
                if not name:
                    match = re.search(r"([一-龥·]{2,5})\s*[（(]?\s*(?:教授|副教授|讲师|研究员|副研究员|助理教授|助理研究员|博士生导师|硕士生导师)", context)
                    if match and _looks_like_name(match.group(1), context):
                        name = match.group(1)
        if not name:
            continue
        existing = by_name.get(name)
        if existing is not None:
            if not existing.profile_url:
                existing.profile_url = target
                existing.has_profile_link = True
            continue
        title = "、".join(extract_title_terms(context)) or None
        email = extract_email(context, [anchor])
        by_name[name] = FacultyEntry(
            name=name,
            profile_url=target,
            title=title,
            email=email,
            context=context,
            has_profile_link=True,
        )
        order.append(name)

    # 无个人主页链接的教师：列表卡片文本以姓名开头且紧跟职称/邮箱等依据，记为缺失主页而不是编造链接
    for line in parsed.text_lines:
        cleaned_line = _clean_text(line)
        if not cleaned_line or _is_noise_line(cleaned_line):
            continue
        name, rest = "", ""
        title_positions = []
        for term in TITLE_TERMS:
            pos = cleaned_line.find(term)
            if pos > 0:
                title_positions.append((pos, term))
        if title_positions:
            pos, _term = min(title_positions, key=lambda item: (item[0], -len(item[1])))
            candidate_name = cleaned_line[:pos].strip()
            candidate_rest = cleaned_line[pos:].strip()
            if 2 <= len(candidate_name) <= 5 and candidate_name not in by_name and _looks_like_name(candidate_name, candidate_rest):
                name, rest = candidate_name, candidate_rest
        if not name:
            email_match = EMAIL_RE.search(cleaned_line)
            if email_match and email_match.start() > 0:
                candidate_name = cleaned_line[: email_match.start()].strip(" |｜:：,，")
                if 2 <= len(candidate_name) <= 5 and candidate_name not in by_name and _looks_like_name(candidate_name, cleaned_line):
                    name, rest = candidate_name, cleaned_line[email_match.start() :]
        if not name:
            continue
        by_name[name] = FacultyEntry(
            name=name,
            profile_url=None,
            title="、".join(extract_title_terms(rest)) or None,
            email=extract_email(rest),
            context=rest[:300],
            has_profile_link=False,
        )
        order.append(name)

    next_pages: list[str] = []
    category_texts = {"教授", "副教授", "讲师", "讲师及其他", "研究员", "副研究员", "助理研究员", "助理教授", "专任教师", "博士生导师", "硕士生导师"}
    base_norm = _normalize_url_key(base_url)
    for anchor in parsed.anchors:
        text = _clean_text(anchor["text"]).lower()
        raw_text = _clean_text(anchor["text"])
        rel = str(anchor["href"]).lower()
        target = urljoin(base_url, anchor["href"])
        if urlsplit(target).scheme not in {"http", "https"}:
            continue
        if text in PAGINATION_TEXTS or "下一页" in text or ("next" in rel and "page" in rel):
            if target not in next_pages:
                next_pages.append(target)
            continue
        # 同师资页面的职称/类别切换标签（如“教授/副教授/讲师及其他”），按分页处理以覆盖全量教师
        if raw_text in category_texts and _normalize_url_key(target) != base_norm:
            if target not in next_pages and len(next_pages) < 20:
                next_pages.append(target)

    title_text = (page_title or parsed.title or "").lower()
    faculty_semantic = any(keyword.lower() in title_text for keyword in FACULTY_LINK_KEYWORDS + ("师资", "教师", "导师", "faculty", "people"))
    base_lower = str(base_url or "").lower()
    faculty_url_semantic = any(
        marker in base_lower
        for marker in ("/szdw/", "/szdw_", "/szgk", "/teacher", "/faculty", "/people", "/jsml", "/shizi", "/sbds/")
    )
    is_faculty_list = bool(order) and (len(order) >= 2 or faculty_semantic or faculty_url_semantic)
    return FacultyListResult(
        entries=[by_name[name] for name in order if is_faculty_list],
        next_pages=next_pages[:10],
        is_faculty_list=is_faculty_list,
    )


def _find_name_line_index(lines: list[str], name: str) -> int:
    best_score = 99
    best_index = -1
    for index, raw_line in enumerate(lines):
        line = _clean_text(raw_line)
        if not line or name not in line or _is_noise_line(line):
            continue
        if line == name:
            return index
        if re.match(rf"^{re.escape(name)}(?:[\s,，:：\-—|（(]|$)", line) and len(line) <= 50:
            score = 1
        elif len(line) <= 22:
            score = 2
        elif index < 5:
            score = 3
        else:
            score = 6
        if score < best_score:
            best_score = score
            best_index = index
        if score <= 1:
            return index
    return best_index


def extract_profile_title(
    name: str,
    text: str,
    lines: list[str],
    *,
    main_lines: list[str] | None = None,
    near_lines: list[str] | None = None,
) -> tuple[list[str], str]:
    """仅在姓名邻近内容与明确人才荣誉表述中提取职称/人才帽子，避免把导航栏目词当作职称。"""

    if near_lines is None:
        near_lines = [l for l in _split_text_lines(text) if not _is_noise_line(l)]
    context_lines = list(near_lines)
    if not context_lines:
        context_lines = [l for l in _split_text_lines(text) if not _is_noise_line(l)][:30]
    context = "\n".join(context_lines[:12])
    terms: list[str] = []

    def add(term: str) -> None:
        if term and term not in terms:
            terms.append(term)

    # 1) 明确“职称：xxx”字段（允许标签与值分两行）
    for index, line in enumerate(context_lines):
        cleaned = _clean_text(line)
        if not cleaned:
            continue
        match = re.search(r"(?:职称|职位|职务)\s*[：:]\s*(.+)", cleaned)
        if match:
            for term in extract_title_terms(match.group(1)):
                add(term)
            continue
        if _strip_heading_colon(cleaned) in {"职称", "职位", "职务"}:
            for next_line in context_lines[index + 1 : index + 3]:
                value = _clean_text(next_line)
                if value and not _is_heading_line(value):
                    for term in extract_title_terms(value):
                        add(term)
                    break

    # 2) 姓名后紧跟的短标题行（如“特聘教授、博导”“长聘副教授”）
    name_pos = next((index for index, line in enumerate(context_lines) if name in line), 0)
    for line in context_lines[name_pos : name_pos + 6]:
        cleaned = _clean_text(line)
        if not cleaned or cleaned == name or len(cleaned) > 80 or "。" in cleaned:
            continue
        if _is_noise_line(cleaned) or _is_noise_line(re.sub(r"\s+", "", cleaned)):
            continue
        if _is_heading_line(cleaned) and not re.search(r"(职称|职位|职务)", cleaned):
            continue
        if _is_contact_or_field_line(cleaned) and not re.search(r"(职称|职位|职务)", cleaned):
            continue
        for term in extract_title_terms(cleaned):
            add(term)

    # 3) 明确“入选/获得/当选”语境中的人才帽子（仅在正文范围内，排除导航）
    search_lines = main_lines if main_lines is not None else context_lines
    strong_talent = (
        "国家杰出青年科学基金", "杰青", "优秀青年科学基金", "优青", "长江学者", "青年长江",
        "海外高层次人才", "海优", "万人计划", "湘江学者", "院士",
    )
    talent_markers = ("入选", "获得", "荣获", "当选", "人才计划", "人才称号", "基金", "奖励", "荣誉", "长江学者", "优青", "杰青")
    for line in search_lines[:80]:
        cleaned = _clean_text(line)
        if len(cleaned) < 12 or _is_noise_line(cleaned):
            continue
        if not any(term in cleaned for term in strong_talent):
            continue
        if not any(marker in cleaned for marker in talent_markers):
            continue
        for term in extract_title_terms(cleaned):
            if term in ("中国科学院院士", "中国工程院院士"):
                add(term)
                continue
            if term in strong_talent:
                if term == "院士":
                    cn_academician = re.search(r"(?:中国科学院|中国工程院|中科院|两院)\s*院士", cleaned)
                    elected = re.search(r"(?:当选|评为|增选|入选)[^。\n]{0,15}院士", cleaned)
                    foreign = re.search(r"外籍|欧洲|日本|美国|英国|加拿大|澳大利亚|国际|发展中国家|IEEE|ACM", cleaned)
                    if not cn_academician and not (elected and not foreign):
                        continue
                if term in ("杰青", "优青", "青年长江", "长江学者"):
                    if re.search(rf"海外\s*{term}", cleaned) and not re.search(rf"(?:入选|获得|荣获|当选)\s*{term}", cleaned):
                        continue
                add(term)
    return terms, context


def split_title_terms(title: str | None) -> list[str]:
    if not title:
        return []
    return [term.strip() for term in re.split(r"[、,，/\s]+", title) if term.strip()]


def _build_evidence_excerpt(
    parsed_lines: list[str],
    *,
    name: str,
    title: str | None,
    interests: list[str],
    email: str | None,
    bio: str,
    summary: str,
    main_lines: list[str] | None = None,
    near_lines: list[str] | None = None,
) -> str:
    """构造与候选字段相关的证据摘录（优先姓名/职称/方向/邮箱/简介片段，避免被导航占满）。"""

    picked: list[str] = []
    for source in (near_lines or [], main_lines or []):
        for line in source:
            cleaned = _clean_text(line)
            if cleaned and not _is_noise_line(cleaned) and cleaned not in picked:
                picked.append(cleaned)
            if len(picked) >= 40:
                break
        if len(picked) >= 40:
            break
    search_lines = [l for l in (_clean_text(x) for x in (main_lines or parsed_lines)) if l and not _is_noise_line(l)]
    index = _find_name_line_index(parsed_lines, name)
    if index >= 0 and not picked:
        picked.extend(_clean_text(x) for x in parsed_lines[max(0, index - 1) : index + 10] if not _is_noise_line(_clean_text(x)))
    if title:
        for term in split_title_terms(title):
            for line in [*(near_lines or []), *search_lines]:
                if term in line and line not in picked:
                    snippet = line[:160] if len(line) <= 120 else _quote_around(line, term, 140)
                    if snippet:
                        picked.append(snippet)
                    break
    for interest in interests[:4]:
        for line in search_lines:
            if interest in line and line not in picked:
                picked.append(line[:200])
                break
    if email:
        for line in search_lines:
            if email in line and line not in picked:
                picked.append(line[:200])
                break
    if bio:
        for line in search_lines:
            if line and line in bio and line not in picked:
                picked.append(line[:200])
                break
    if not picked:
        picked = [_clean_text(x) for x in parsed_lines[:20] if not _is_noise_line(_clean_text(x))]
    text = _clean_text("\n".join(picked))
    return text[:1000]


def parse_profile(
    raw: bytes | str,
    *,
    url: str,
    expected_name: str,
    school: str,
    college: str | None,
) -> ProfileExtract:
    """解析导师个人主页并抽取字段；姓名未在页面出现时 name_found=False。"""

    parsed = parse_html(raw)
    text = parsed.text
    main_lines, near_lines = _profile_content_lines(parsed.text_lines, expected_name)
    title_terms, context = extract_profile_title(
        expected_name, text, parsed.text_lines, main_lines=main_lines, near_lines=near_lines
    )
    title = "、".join(title_terms) if title_terms else None
    interests = extract_research_interests(text, main_lines=main_lines)
    near_text = "\n".join(near_lines)
    main_text = "\n".join(main_lines)
    near_anchors = [
        anchor for anchor in parsed.anchors
        if anchor.get("context") and _clean_text(anchor["context"])[:30] in near_text
    ]
    email = extract_email(near_text, near_anchors)
    if not email:
        email = extract_email(main_text[:1200], near_anchors)
    if email:
        local_part = email.split("@", 1)[0].lower()
        if local_part in {
            "net", "fit", "cs", "scs", "webmaster", "admin", "postmaster", "service", "office",
            "contact", "info", "yjs", "jwc", "zsb", "xxgk", "support", "hr", "admission", "zs",
        }:
            email = None
    bio = extract_bio(text, main_lines=main_lines)
    summary, warning = build_rule_summary(
        name=expected_name,
        school=school,
        college=college,
        title=title,
        interests=interests,
        bio=bio,
    )
    name_found = any(expected_name in line for line in main_lines[:15]) or expected_name in parsed.title
    name_exact_line = False
    for raw_line in parsed.text_lines:
        cleaned = _clean_text(raw_line)
        if not cleaned or _is_noise_line(cleaned):
            continue
        compact = re.sub(r"\s+", "", cleaned)
        compact_name = re.sub(r"^(?:教师)?(?:姓名|Name)[：:]\s*", "", compact, flags=re.IGNORECASE)
        if compact_name.startswith(expected_name) and len(compact_name) <= 40:
            if not any(marker in compact_name for marker in ("名录", "概况", "新闻", "公告")):
                name_exact_line = True
                break
    page_title = parsed.title or ""
    personal_title = expected_name in page_title and not re.match(
        r"^(?:教师名录|师资队伍|学院教师|师资力量|教师列表)", page_title.strip()
    )
    title_blocked = any(marker in page_title for marker in NON_PROFILE_TITLE_MARKERS) and not personal_title
    has_signal = bool(title or interests or bio or email)
    is_personal_profile = bool(name_found and name_exact_line and not title_blocked and has_signal)

    excerpt = _build_evidence_excerpt(
        parsed.text_lines,
        name=expected_name,
        title=title,
        interests=interests,
        email=email,
        bio=bio,
        summary=summary,
        main_lines=main_lines,
        near_lines=near_lines,
    )
    evidence: dict[str, dict[str, Any]] = {}
    if name_found:
        quote_source = main_text or near_text or text
        evidence["name"] = {"quote": _quote_around(quote_source, expected_name, 80), "url": url}
    if title:
        quote_source = main_text or "\n".join(near_lines) or text
        quote = _quote_around(quote_source, title_terms[0], 80)
        if not quote:
            quote = _quote_around(text, title_terms[0], 80)
        evidence["title"] = {"quote": quote, "url": url}
    for interest in interests[:4]:
        evidence.setdefault("research_interests", {"quote": _quote_around(main_text or text, interest, 80), "url": url})
    if email:
        evidence["public_contact"] = {"quote": _quote_around(near_text or main_text or text, email, 80), "url": url}
    if summary:
        quote_source = bio[:120] if bio else _quote_around(main_text or text, expected_name, 120)
        evidence["summary"] = {"quote": quote_source or excerpt[:120], "url": url}
    return ProfileExtract(
        name=expected_name,
        title=title,
        research_interests=interests,
        public_contact=email,
        summary=summary,
        summary_warning=warning,
        bio=bio,
        evidence_excerpt=excerpt,
        field_evidence=evidence,
        page_title=parsed.title,
        name_found=name_found,
        is_personal_profile=is_personal_profile,
    )

def _quote_around(text: str, needle: str, radius: int = 80) -> str:
    index = text.find(needle)
    if index == -1:
        return ""
    start = max(0, index - radius // 2)
    end = min(len(text), index + len(needle) + radius)
    return _clean_text(text[start:end].replace("\n", " "))[:300]


def find_faculty_links(raw: bytes | str, base_url: str) -> list[str]:
    """在学院官网导航中寻找“师资队伍/教师名录/研究生导师/faculty”等入口链接。"""

    parsed = parse_html(raw)
    if parsed.block_reason:
        return []
    scored: list[tuple[int, str]] = []
    for anchor in parsed.anchors:
        href = anchor["href"]
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        text = _clean_text(anchor["text"])
        if len(text) > 30:
            continue
        if any(word in text for word in ("新闻", "举办", "讲座", "沙龙", "会议", "通知", "公示", "报道", "招聘", "招生", "退休", "荣休")):
            continue
        haystack = f"{text} {href}".lower()
        score = 0
        for keyword in FACULTY_LINK_KEYWORDS:
            if keyword.lower() in haystack:
                score = max(score, 10 if keyword in text else 6)
        if "导师" in text:
            score = max(score, 8)
        if "教职工" in text or "师资状况" in text:
            score = max(score, 9)
        if any(word in text for word in ("名录", "列表", "按职称", "按拼音")):
            score += 4
        if any(word in text for word in ("兼职", "双聘", "行政", "教辅", "博士后")):
            score -= 5
        if any(token in href.lower() for token in ("szdw", "jsdw", "jsml", "faculty", "teacher", "people")):
            score += 2
        if "/info/" in href.lower() or "page.htm" in href.lower():
            score -= 6
        if score <= 0:
            continue
        target = urljoin(base_url, href)
        if urlsplit(target).scheme not in {"http", "https"}:
            continue
        scored.append((score, target))
    scored.sort(key=lambda item: -item[0])
    result: list[str] = []
    for _score, url in scored:
        if url not in result:
            result.append(url)
        if len(result) >= 10:
            break
    return result


def find_college_links(raw: bytes | str, base_url: str) -> list[dict[str, str]]:
    """从学校官方“院系设置/学院列表”页提取学院链接。"""

    parsed = parse_html(raw)
    if parsed.block_reason:
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for anchor in parsed.anchors:
        href = anchor["href"]
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        text = _clean_text(anchor["text"])
        if not (2 <= len(text) <= 40):
            continue
        if not any(keyword in text for keyword in ("学院", "学部", "研究院", "研究所", "学系", "中心", "系")):
            continue
        target = urljoin(base_url, href)
        if urlsplit(target).scheme not in {"http", "https"} or target in seen:
            continue
        seen.add(target)
        result.append({"name": text, "url": target})
        if len(result) >= 120:
            break
    return result


def is_faculty_page_title(title: str) -> bool:
    """判断页面标题是否明确属于师资队伍/教师名录类页面。"""

    lowered = _clean_text(title).lower()
    return any(keyword.lower() in lowered for keyword in FACULTY_LINK_KEYWORDS + ("师资", "教师", "导师", "教职工", "faculty", "people"))
