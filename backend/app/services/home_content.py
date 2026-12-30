"""首页固定内容：欢迎语、六个快捷入口、十个快捷提问（与设计文档一致）。"""
from __future__ import annotations

WELCOME = (
    "你好，我是研途智策。你的AI保研规划师。"
    "你可以告诉我目前的情况，我会帮你分析保研条件、定位院校、寻找导师和制定申请计划。"
)

QUICK_ENTRIES = [
    {
        "key": "profile_assess",
        "title": "保研背景评估",
        "subtitle": "我目前的背景适合保研吗？",
        "mode": "profile",
        "icon": "🎯",
        "target": "/profile",
        "service": "profile_assess",
    },
    {
        "key": "positioning",
        "title": "院校智能定位",
        "subtitle": "我适合申请哪些学校？",
        "mode": "positioning",
        "icon": "🧭",
        "target": "/positioning",
        "service": "positioning",
    },
    {
        "key": "admissions",
        "title": "夏令营信息查询",
        "subtitle": "有哪些适合我的申请机会？",
        "mode": "admissions",
        "icon": "📅",
        "target": "/admissions",
        "service": "admissions_search",
    },
    {
        "key": "policy",
        "title": "苏大政策咨询",
        "subtitle": "我的学院推免条件是什么？",
        "mode": "policy",
        "icon": "📜",
        "target": "/policy",
        "service": "policy_analysis",
    },
    {
        "key": "mentor",
        "title": "寻找目标导师",
        "subtitle": "帮我寻找匹配的研究方向和导师。",
        "mode": "mentor",
        "icon": "🔬",
        "target": "/mentors",
        "service": "mentor_match",
    },
    {
        "key": "email",
        "title": "导师套磁辅导",
        "subtitle": "帮我写一封个性化套磁邮件。",
        "mode": "email",
        "icon": "✉️",
        "target": "/email",
        "service": "email_draft",
    },
]

QUICK_PROMPTS = [
    {
        "id": "qp01",
        "group": "背景评估",
        "text": "我是苏大计算机大二学生，专业排名前20%，帮我分析保研竞争力。",
        "mode": "profile",
        "service": "profile_assess",
        "auto_send": True,
    },
    {
        "id": "qp02",
        "group": "政策查询",
        "text": "请帮我分析苏大计算机学院最新推免政策。",
        "mode": "policy",
        "service": "policy_analysis",
        "auto_send": True,
    },
    {
        "id": "qp03",
        "group": "资格分析",
        "text": "根据我的成绩和学院政策，我目前还差哪些条件？",
        "mode": "policy",
        "service": "policy_analysis",
        "auto_send": True,
    },
    {
        "id": "qp04",
        "group": "院校定位",
        "text": "我想保研人工智能方向，帮我推荐冲刺、匹配和拓展院校。",
        "mode": "positioning",
        "service": "positioning",
        "auto_send": True,
    },
    {
        "id": "qp05",
        "group": "背景提升",
        "text": "我目前没有论文，大二应该如何提升科研竞争力？",
        "mode": "profile",
        "service": "planning",
        "auto_send": True,
    },
    {
        "id": "qp06",
        "group": "夏令营查询",
        "text": "帮我查找今年计算机相关专业的夏令营通知。",
        "mode": "admissions",
        "service": "admissions_search",
        "auto_send": True,
    },
    {
        "id": "qp07",
        "group": "预推免查询",
        "text": "帮我筛选适合我的预推免项目及截止时间。",
        "mode": "admissions",
        "service": "admissions_search",
        "auto_send": True,
    },
    {
        "id": "qp08",
        "group": "导师匹配",
        "text": "帮我寻找南京大学人工智能方向的相关导师。",
        "mode": "mentor",
        "service": "mentor_match",
        "auto_send": True,
    },
    {
        "id": "qp09",
        "group": "导师分析",
        "text": "帮我分析这位导师的研究方向和我的经历是否匹配。",
        "mode": "mentor",
        "service": "mentor_match",
        "auto_send": False,
    },
    {
        "id": "qp10",
        "group": "套磁邮件",
        "text": "根据我的科研经历和导师近期论文，帮我写一封套磁邮件。",
        "mode": "email",
        "service": "email_draft",
        "auto_send": True,
    },
]

QUICK_CAPABILITIES = [
    {"key": "profile_assess", "title": "个人保研画像", "description": "分维度评估学业、科研、竞赛、英语、专业匹配与综合竞争力"},
    {"key": "policy_analysis", "title": "苏大推免政策分析", "description": "区分学校资格、学院推荐、校外接收与个人竞争力"},
    {"key": "positioning", "title": "保研院校定位", "description": "按冲刺/匹配/拓展给出定性定位与材料建议"},
    {"key": "admissions_search", "title": "夏令营及预推免信息", "description": "检索公开资料中的通知，标注年份与来源"},
    {"key": "mentor_match", "title": "导师匹配与套磁辅导", "description": "基于公开导师信息匹配方向，生成中英文套磁邮件草稿"},
]
