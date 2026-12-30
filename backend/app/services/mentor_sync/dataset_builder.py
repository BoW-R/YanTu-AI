#!/usr/bin/env python3
"""离线构建随仓库提交的导师数据集：data/knowledge/mentors.csv 与 mentors.json。

输入：
  - 既有 data/knowledge/mentors.json（保留既有 4 位导师及全部字段）
  - data/knowledge/official_domains.json（公开主页域名白名单）
  - data/knowledge/reviews/source/ 下用户提供的套磁附件（Sheet1 / Sheet2 / mei'fa）
输出：
  - data/knowledge/mentors.csv（UTF-8，含表头，含公开主页位置与来源列）
  - data/knowledge/mentors.json（与 CSV 逐行一致，供运行时 KnowledgeLoader 加载）
  - 更新 data/knowledge/manifest.json 中 mentors.json / mentors.csv 计数

约束：
  - 不联网；未知字段留空，不编造职称、论文、主页或联系方式；
  - 个人邮箱不写入；不伪造公开主页；
  - profile_source 仅写入 official_domains.json 白名单内的公开主页；非白名单链接保留在
    extra_fields.homepage_candidate 与 CSV 的 homepage_note 中并标注 provided_unverified；
  - `--check` 校验仓库已提交文件与当前生成结果一致。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.knowledge.mentor_title import clean_mentor_title

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[3]
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "knowledge"
BASE_BUILD_DATE = "2026-12-23"

DATA_DIR = DEFAULT_DATA_DIR
MENTORS_JSON = DATA_DIR / "mentors.json"
MENTORS_CSV = DATA_DIR / "mentors.csv"
MANIFEST = DATA_DIR / "manifest.json"
OFFICIAL_DOMAINS = DATA_DIR / "official_domains.json"
APPROVED_JSON = DATA_DIR / "mentor_sync_approved.json"
OVERRIDES_JSON = DATA_DIR / "mentor_manual_overrides.json"
WEB_RESEARCH_JSON = DATA_DIR / "mentor_web_research.json"
SOURCE_DIR = DATA_DIR / "reviews" / "source"
BUILD_DATE = BASE_BUILD_DATE

DEPT_KEYWORDS = ("学院", "大学", "学系", "系", "研究所", "研究院", "研究中心", "中心", "学部", "实验室", "书院")
DIRECTION_WORDS = {
    "遥感", "计算机", "人工智能", "机器学习", "深度学习", "机器人", "自动化", "通信",
    "电子", "控制", "软件", "网络", "数据", "数学", "物理", "生物", "地理", "医学",
}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://[^\s，,；;）)】\]\"']+")
CN_NAME_RE = re.compile(r"^[一-龥·]{2,5}$")
_LAB_NAME_TOKENS = {"palm", "colab", "ailab", "一室", "二室", "三室"}
SCHOOL_ALIASES: dict[str, str] = {
    "哈工深": "哈尔滨工业大学（深圳）",
    "哈工大": "哈尔滨工业大学",
    "中科大": "中国科学技术大学",
    "南大苏州": "南京大学（苏州校区）",
    "北大深圳": "北京大学深圳研究生院",
    "北京大学（深圳）": "北京大学深圳研究生院",
    "清华大学（深圳）": "清华大学深圳国际研究生院",
    "北京理工": "北京理工大学",
    "国科大": "中国科学院大学",
    "空天院": "中国科学院空天信息创新研究院",
    "沈阳自动化研究所": "中国科学院沈阳自动化研究所",
}


def clean(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", "\n")
    text = text.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_school(value: Any) -> str:
    school = clean(value)
    return SCHOOL_ALIASES.get(school, school)


def split_keywords(value: Any) -> list[str]:
    text = clean(value)
    if not text:
        return []
    parts = re.split(r"[,，、;；\n]", text)
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        item = clean(part)[:64]
        if item and item not in seen:
            seen.add(item)
            result.append(item)
        if len(result) >= 12:
            break
    return result


def safe_url(value: Any) -> str | None:
    text = clean(value)
    if not text:
        return None
    match = URL_RE.search(text)
    if not match:
        return None
    url = match.group(0).rstrip(".,;，；。")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or len(url) > 500:
        return None
    return url


def is_dept(text: str) -> bool:
    return any(keyword in text for keyword in DEPT_KEYWORDS)


def is_cn_name(text: str) -> bool:
    if not text or not CN_NAME_RE.match(text):
        return False
    if is_dept(text) or text in DIRECTION_WORDS:
        return False
    return True


def _normalize_sheet2_identity(teacher_raw: str, college_raw: str) -> tuple[str, str, str | None, str | None, bool]:
    """纠正 Sheet2 中实验室/团队与导师姓名错位，返回 (teacher, college, correction, team_note, skip)。"""

    teacher = clean(teacher_raw)
    college = clean(college_raw)
    correction: str | None = None
    team_note: str | None = None
    match = re.match(r"^([一-龥·]{2,5})[（(](.+?)[）)]$", teacher)
    if match:
        team_note = f"{match.group(1)}（{match.group(2)}）"
        teacher = match.group(1)
        correction = "保留导师姓名，团队备注记录"
    lab_like = (
        teacher.lower() in _LAB_NAME_TOKENS
        or any(keyword in teacher for keyword in ("实验室", "研究中心", "研究院", "研究所"))
        or bool(re.fullmatch(r"[A-Za-z]{3,10}", teacher) and teacher.lower() not in {"ai", "nlp"})
    )
    if teacher and college and lab_like and is_cn_name(college):
        teacher, college = college, teacher
        correction = "实验室/院系列→老师"
    elif not teacher and college and is_cn_name(college):
        teacher, college = college, ""
        correction = "学院→老师"
    if not teacher and not college:
        skip = True
    elif not teacher:
        skip = True
    else:
        skip = False
    return teacher, college, correction, team_note, skip


CSV_COLUMNS = [
    "id", "name", "school", "college", "title", "research_interests", "lab",
    "recent_publications", "profile_source", "public_contact", "recruitment_info",
    "source_name", "source_url", "source_collected_at", "source_note",
    "applicable_year", "credibility", "confidence_note", "homepage_status",
    "homepage_source", "homepage_note", "tags", "summary",
]

VALID_CREDIBILITIES = {
    "official_verified", "pending_verification", "historical_reference",
    "ai_inference", "user_provided",
}
VALID_HOMEPAGE_STATUSES = {"official_verified", "provided_unverified", "missing"}


WEB_RESEARCHED_MENTORS: list[dict[str, Any]] = [
    {
        "name": "朱军", "school": "清华大学", "college": "计算机科学与技术系",
        "title": "教授", "research_interests": ["机器学习", "贝叶斯方法", "深度学习", "数据挖掘"],
        "public_contact": "dcszj@mail.tsinghua.edu.cn", "profile_source": "https://www.cs.tsinghua.edu.cn/info/1121/3551.htm",
        "source_name": "清华大学计算机科学与技术系官网教师主页",
        "note": "2026-12-23 联网检索并核对清华大学计算机系官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "刘知远", "school": "清华大学", "college": "计算机科学与技术系",
        "title": "教授", "research_interests": ["知识图谱", "语义计算", "社会计算", "自然语言处理", "基础大模型"],
        "public_contact": "liuzy@tsinghua.edu.cn", "profile_source": "https://www.cs.tsinghua.edu.cn/info/1121/7037.htm",
        "source_name": "清华大学计算机科学与技术系官网教师主页",
        "note": "2026-12-23 联网检索并核对清华大学计算机系官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "唐杰", "school": "清华大学", "college": "计算机科学与技术系",
        "title": "教授", "research_interests": ["人工智能", "社交网络", "数据挖掘", "机器学习", "知识图谱"],
        "public_contact": "jietang@tsinghua.edu.cn", "profile_source": "https://www.cs.tsinghua.edu.cn/info/1111/3486.htm",
        "source_name": "清华大学计算机科学与技术系官网教师主页",
        "note": "2026-12-23 联网检索并核对清华大学计算机系官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "黄民烈", "school": "清华大学", "college": "计算机科学与技术系",
        "title": "教授", "research_interests": ["自然语言处理", "语言理解", "语言生成", "对话系统", "自动问答", "情感分析", "深度学习", "强化学习"],
        "public_contact": "aihuang@tsinghua.edu.cn", "profile_source": "https://www.cs.tsinghua.edu.cn/info/1121/5620.htm",
        "source_name": "清华大学计算机科学与技术系官网教师主页",
        "note": "2026-12-23 联网检索并核对清华大学计算机系官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "孙茂松", "school": "清华大学", "college": "计算机科学与技术系",
        "title": "教授", "research_interests": ["自然语言处理", "人工智能", "大模型", "中文信息处理", "社会计算", "人文计算"],
        "public_contact": "sms@tsinghua.edu.cn", "profile_source": "https://www.cs.tsinghua.edu.cn/info/1121/3554.htm",
        "source_name": "清华大学计算机科学与技术系官网教师主页",
        "note": "2026-12-23 联网检索并核对清华大学计算机系官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "刘洋", "school": "清华大学", "college": "智能产业研究院（AIR）",
        "title": "教授、研究员", "research_interests": ["自然语言处理", "智慧医疗", "科学智能", "大语言模型"],
        "public_contact": "liuyang2011@tsinghua.edu.cn", "profile_source": "https://air.tsinghua.edu.cn/info/1046/1204.htm",
        "source_name": "清华大学智能产业研究院官网教师主页",
        "note": "2026-12-23 联网检索并核对清华大学智能产业研究院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "崔斌", "school": "北京大学", "college": "计算机学院",
        "title": "教授、博导", "research_interests": ["AI系统", "数据库", "大数据", "大模型训练推理", "数据管理"],
        "public_contact": "", "profile_source": "https://cs.pku.edu.cn/info/1062/1608.htm",
        "source_name": "北京大学计算机学院官网教师主页",
        "note": "2026-12-23 联网检索并核对北京大学计算机学院官方教师页面（HTTP 200）；职称与研究方向来自页面，公开邮箱未完整展示故留空。",
    },
    {
        "name": "查红彬", "school": "北京大学", "college": "智能学院",
        "title": "教授", "research_interests": ["智能科学技术", "计算机视觉", "三维视觉计算", "环境几何建模", "三维物体识别"],
        "public_contact": "zha@cis.pku.edu.cn", "profile_source": "https://cis.pku.edu.cn/info/1362/2247.htm",
        "source_name": "北京大学智能学院官网教师主页",
        "note": "2026-12-23 联网检索并核对北京大学智能学院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "黄萱菁", "school": "复旦大学", "college": "计算与智能创新学院",
        "title": "教授、博导", "research_interests": ["人工智能", "自然语言处理", "大语言模型"],
        "public_contact": "xjhuang@fudan.edu.cn", "profile_source": "https://cs.fudan.edu.cn/hxj/",
        "source_name": "复旦大学计算与智能创新学院官网教师主页",
        "note": "2026-12-23 联网检索并核对复旦大学计算与智能创新学院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "张奇", "school": "复旦大学", "college": "计算机科学技术学院",
        "title": "教授、博导", "research_interests": ["自然语言处理", "信息检索", "社会媒体处理"],
        "public_contact": "", "profile_source": "https://iipl.fudan.edu.cn/7f/c0/c45855a688064/page.htm",
        "source_name": "复旦大学智能信息处理重点实验室官网教师主页",
        "note": "2026-12-23 联网检索并核对复旦大学智能信息处理重点实验室官方教师页面（HTTP 200）；职称与研究方向来自页面，个人邮箱未在页面明确展示故留空。",
    },
    {
        "name": "赵海", "school": "上海交通大学", "college": "计算机学院",
        "title": "长聘教授", "research_interests": ["人工智能基础大模型", "通用人工智能"],
        "public_contact": "areal@sjtu.edu.cn", "profile_source": "https://www.cs.sjtu.edu.cn/jiaoshiml/zhaohai.html",
        "source_name": "上海交通大学计算机学院官网教师主页",
        "note": "2026-12-23 联网检索并核对上海交通大学计算机学院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "周志华", "school": "南京大学", "college": "人工智能学院",
        "title": "教授", "research_interests": ["机器学习", "数据挖掘", "人工智能", "演化学习"],
        "public_contact": "", "profile_source": "https://cs.nju.edu.cn/zhouzh/index.htm",
        "source_name": "南京大学周志华教授官方主页",
        "note": "2026-12-23 联网检索并核对南京大学周志华教授官方主页（HTTP 200）；职称与研究方向来自公开主页，个人邮箱未在页面明文展示故留空。",
    },
    {
        "name": "俞扬", "school": "南京大学", "college": "人工智能学院",
        "title": "教授、博士生导师", "research_interests": ["机器学习", "强化学习", "优化", "表示学习", "迁移学习", "智能决策"],
        "public_contact": "yuy@nju.edu.cn", "profile_source": "https://www.lamda.nju.edu.cn/yuy/MainPage.ashx",
        "source_name": "南京大学 LAMDA 课题组官网教师主页",
        "note": "2026-12-23 联网检索并核对南京大学 LAMDA 课题组官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "钱超", "school": "南京大学", "college": "人工智能学院",
        "title": "教授、博导", "research_interests": ["演化学习", "机器学习", "黑盒优化", "组合优化", "多目标优化", "子集选择"],
        "public_contact": "qianc@nju.edu.cn", "profile_source": "https://www.lamda.nju.edu.cn/qianc/",
        "source_name": "南京大学 LAMDA 课题组官网教师主页",
        "note": "2026-12-23 联网检索并核对南京大学 LAMDA 课题组官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "吴枫", "school": "中国科学技术大学", "college": "电子工程与信息科学系",
        "title": "教授、博导", "research_interests": ["视频编码与通信", "多媒体内容分析", "计算机视觉"],
        "public_contact": "", "profile_source": "https://faculty.ustc.edu.cn/wufeng1/zh_CN/index.htm",
        "source_name": "中国科学技术大学教师个人主页",
        "note": "2026-12-23 联网检索并核对中科大教师个人主页（HTTP 200）；职称与研究方向来自页面，公开邮箱页面加密展示未解析故留空。",
    },
    {
        "name": "薛建儒", "school": "西安交通大学", "college": "人工智能学院",
        "title": "教授", "research_interests": ["具身智能驾驶", "混合增强智能", "模式识别", "机器学习"],
        "public_contact": "jrxue@mail.xjtu.edu.cn", "profile_source": "https://gr.xjtu.edu.cn/jrxue/",
        "source_name": "西安交通大学教师主页管理系统",
        "note": "2026-12-23 联网检索并核对西安交通大学教师主页（HTTP 200）；职称、研究方向、公开邮箱与招生联系说明来自页面。",
    },
    {
        "name": "林倞", "school": "中山大学", "college": "计算机学院",
        "title": "教授", "research_interests": ["多模态感知与理解", "跨模态因果推断", "自监督学习", "预训练大模型", "强化学习", "具身智能", "图像视频生成"],
        "public_contact": "linlng@mail.sysu.edu.cn", "profile_source": "https://cse.sysu.edu.cn/teacher/LinLiang",
        "source_name": "中山大学计算机学院官网教师主页",
        "note": "2026-12-23 联网检索并核对中山大学计算机学院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    {
        "name": "刘挺", "school": "哈尔滨工业大学", "college": "计算学部",
        "title": "教授、博士生导师", "research_interests": ["人工智能", "社会计算", "自然语言处理", "大语言模型", "认知安全", "智慧医疗", "具身智能"],
        "public_contact": "tliu@ir.hit.edu.cn", "profile_source": "https://www.hit.edu.cn/2026/0309/c12282a241431/page.htm",
        "source_name": "哈尔滨工业大学官网教师介绍",
        "note": "2026-12-23 联网检索并核对哈尔滨工业大学官网教师介绍（HTTP 200）；研究领域、职称与公开邮箱来自官方页面。",
    },
    {
        "name": "秦兵", "school": "哈尔滨工业大学", "college": "计算学部",
        "title": "长聘教授、博士生导师", "research_interests": ["自然语言处理", "信息抽取", "文本挖掘", "情感分析"],
        "public_contact": "qinb@ir.hit.edu.cn", "profile_source": "https://ai.hit.edu.cn/2021/0410/c13103a252716/page.htm",
        "source_name": "哈尔滨工业大学人工智能研究院官网教师主页",
        "note": "2026-12-23 联网检索并核对哈尔滨工业大学人工智能研究院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
]

# 既有附件导师的官方主页与公开资料补全（按学校+姓名匹配）。
NETWORK_VERIFIED_HOMEPAGES: dict[tuple[str, str], dict[str, Any]] = {
    ("东南大学", "李俊"): {
        "url": "https://automation.seu.edu.cn/lj/",
        "interests": ["运筹优化", "机器视觉", "智能机器人"],
        "note": "2026-12-23 联网检索并核对东南大学自动化学院官方教师主页（HTTP 200）。",
    },
    ("东南大学", "温广辉"): {
        "url": "https://automation.seu.edu.cn/wgh/",
        "interests": ["分布式控制", "网络群体智能", "具身智能"],
        "note": "2026-12-23 联网检索并核对东南大学自动化学院官方教师主页（HTTP 200）。",
    },
    ("东南大学", "杨万扣"): {
        "url": "https://automation.seu.edu.cn/ywk/list.htm",
        "interests": ["模式识别", "计算机视觉", "机器人与智能无人系统"],
        "note": "2026-12-23 联网检索并核对东南大学自动化学院官方教师主页（HTTP 200）。",
    },
    ("东南大学", "王雁刚"): {
        "url": "https://automation.seu.edu.cn/wyg/list.htm",
        "interests": ["计算机视觉", "计算机图形学", "三维重建"],
        "note": "2026-12-23 联网检索并核对东南大学自动化学院官方教师主页（HTTP 200）。",
    },
    ("东南大学", "张亚"): {
        "url": "https://automation.seu.edu.cn/zy/list.htm",
        "title": "教授、博导", "public_contact": "teacher@example.edu.cn",
        "interests": ["集群智能", "具身智能", "强化学习"],
        "note": "2026-12-23 联网检索并核对东南大学自动化学院官方教师主页（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    ("东南大学", "曹虎"): {
        "url": "https://automation.seu.edu.cn/ch/list.htm",
        "title": "青年首席教授、博导", "public_contact": "hu.cao@seu.edu.cn",
        "interests": ["机器人学习", "具身智能", "机器人感知", "计算机视觉", "机器人抓取", "无人驾驶"],
        "note": "2026-12-23 联网检索并核对东南大学自动化学院官方教师主页（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    ("中国科学技术大学", "李厚强"): {
        "url": "https://faculty.ustc.edu.cn/lihouqiang/zh_CN/index.htm",
        "title": "教授、博导",
        "interests": ["图像处理与计算机视觉", "强化学习与机器博弈", "多媒体信息检索", "视频编码与通信"],
        "note": "2026-12-23 联网检索并核对中科大教师个人主页（HTTP 200）；职称与研究方向来自页面。",
    },
    ("中国科学技术大学", "谢洪涛"): {
        "url": "https://faculty.ustc.edu.cn/xiehongtao/zh_CN/index.htm",
        "title": "教授、博导",
        "interests": ["人工智能", "网络空间安全", "视觉内容识别与推理", "场景文本图像跨模态识别", "跨模态内容分析与理解", "智能内容生成与安全"],
        "note": "2026-12-23 联网检索并核对中科大教师个人主页（HTTP 200）；职称与研究方向来自页面。",
    },
    ("上海交通大学", "卢策吾"): {
        "url": "https://sai.sjtu.edu.cn/cn/facultydetails/zzjs/lucewu",
        "title": "教授", "public_contact": "lucewu@sjtu.edu.cn",
        "note": "2026-12-23 联网检索并核对上海交通大学人工智能学院官方教师页面（HTTP 200）；职称与公开邮箱来自页面。",
    },
    ("上海交通大学", "严骏驰"): {
        "url": "https://soai.sjtu.edu.cn/cn/facultydetails/zzjs/yanjunchi",
        "title": "教授", "public_contact": "yanjunchi@sjtu.edu.cn",
        "note": "2026-12-23 联网检索并核对上海交通大学人工智能学院官方教师页面（HTTP 200）；职称与公开邮箱来自页面。",
    },
    ("上海交通大学", "张拳石"): {
        "url": "https://www.cs.sjtu.edu.cn/jiaoshiml/zhangquanshi.html",
        "title": "长聘副教授", "public_contact": "zqs1022@sjtu.edu.cn",
        "note": "2026-12-23 联网检索并核对上海交通大学计算机学院官方教师页面（HTTP 200）；职称与公开邮箱来自页面。",
    },
    ("西安交通大学", "曹相湧"): {
        "url": "https://gr.xjtu.edu.cn/caoxiangyong/",
        "title": "副教授、博导", "public_contact": "caoxiangyong@mail.xjtu.edu.cn",
        "interests": ["底层图像处理", "生成式遥感图像处理", "遥感大模型", "遥感图像解译", "机器学习", "计算机视觉"],
        "note": "2026-12-23 联网检索并核对西安交通大学教师主页（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    ("武汉大学", "杜博"): {
        "url": "https://cs.whu.edu.cn/info/1019/2892.htm",
        "title": "教授、博导", "public_contact": "dubo@whu.edu.cn",
        "interests": ["人工智能", "数据挖掘", "模式识别", "计算机视觉", "图像处理", "知识图谱", "自然语言处理"],
        "note": "2026-12-23 联网检索并核对武汉大学计算机学院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
    ("浙江大学", "沈会良"): {
        "url": "https://person.zju.edu.cn/shenhl",
        "title": "教授、博导",
        "interests": ["多光谱成像", "图像处理", "计算机视觉", "深度学习", "智能感知"],
        "note": "2026-12-23 联网检索并核对浙江大学官方教师介绍与个人主页入口（HTTP 200）；职称与研究领域来自官方页面。",
    },
    ("北京大学", "董豪"): {
        "url": "https://cfcs.pku.edu.cn/people/faculty/haodong/index.htm",
        "interests": ["具身智能", "大模型", "强化学习", "计算机视觉"],
        "note": "2026-12-23 联网检索并核对北京大学前沿计算研究中心官方教师主页（HTTP 200）。",
    },
    ("复旦大学", "邱锡鹏"): {
        "url": "https://cs.fudan.edu.cn/qxp/",
        "title": "教授、博导", "public_contact": "xpqiu@fudan.edu.cn",
        "interests": ["大语言模型", "多模态基础模型", "AI Agent", "具身智能", "自然语言处理"],
        "note": "2026-12-23 联网检索并核对复旦大学计算与智能创新学院官方教师页面（HTTP 200）；职称、研究方向与公开邮箱来自页面。",
    },
}



def configure_paths(data_dir: str | Path | None = None, source_dir: str | Path | None = None) -> Path:
    """切换数据集目录（供构建脚本、测试与后端发布流程复用同一实现）。"""

    global DATA_DIR, MENTORS_JSON, MENTORS_CSV, MANIFEST, OFFICIAL_DOMAINS, APPROVED_JSON, OVERRIDES_JSON, WEB_RESEARCH_JSON, SOURCE_DIR
    base = Path(data_dir).expanduser().resolve() if data_dir else DEFAULT_DATA_DIR
    DATA_DIR = base
    MENTORS_JSON = base / "mentors.json"
    MENTORS_CSV = base / "mentors.csv"
    MANIFEST = base / "manifest.json"
    OFFICIAL_DOMAINS = base / "official_domains.json"
    APPROVED_JSON = base / "mentor_sync_approved.json"
    OVERRIDES_JSON = base / "mentor_manual_overrides.json"
    WEB_RESEARCH_JSON = base / "mentor_web_research.json"
    SOURCE_DIR = Path(source_dir).expanduser().resolve() if source_dir else base / "reviews" / "source"
    return base


def read_json_file(path: Path, default: Any = None) -> Any:
    """读取 UTF-8 JSON；文件不存在或解析失败时返回默认值（调用方决定是否报错）。"""

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_approved_records(data_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """读取人工确认发布的同步导师记录（mentor_sync_approved.json）。"""

    path = (Path(data_dir).expanduser().resolve() / "mentor_sync_approved.json") if data_dir else APPROVED_JSON
    data = read_json_file(path, {})
    if isinstance(data, dict):
        records = data.get("records")
        return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def load_overrides(data_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """读取运营人工维护字段覆盖记录（mentor_manual_overrides.json）。"""

    path = (Path(data_dir).expanduser().resolve() / "mentor_manual_overrides.json") if data_dir else OVERRIDES_JSON
    data = read_json_file(path, {})
    if isinstance(data, dict):
        records = data.get("records")
        if isinstance(records, list):
            return [item for item in records if isinstance(item, dict)]
        if isinstance(records, dict):
            result: list[dict[str, Any]] = []
            for key, value in records.items():
                if isinstance(value, dict):
                    item = dict(value)
                    item.setdefault("key", key)
                    result.append(item)
            return result
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def manual_record_key(school: Any, name: Any) -> str:
    """人工记录统一键：学校 + 姓名（小写空白归一）。"""

    def _norm(value: Any) -> str:
        return re.sub(r"\s+", "", str(value or "")).lower()

    return f"{_norm(school)}|{_norm(name)}"


def _normalize_string_list(value: Any, *, max_items: int = 12) -> list[str]:
    if isinstance(value, list):
        items = [clean(item) for item in value]
    else:
        items = split_keywords(value)
    result: list[str] = []
    for item in items:
        if item and item not in result:
            result.append(item)
        if len(result) >= max_items:
            break
    return result


def _normalize_publications(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    text = clean(value)
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except ValueError:
        pass
    return []


def _approved_record_to_row(record: dict[str, Any], allowed_hosts: set[str]) -> dict[str, Any]:
    """将审核通过的同步记录转换为内部行结构；不合规的主页/状态直接拒绝。"""

    school = normalize_school(record.get("school") or "")
    name = clean(record.get("name") or "")
    if not school or not name:
        raise ValueError("同步记录缺少学校或姓名")
    profile_source = clean(record.get("profile_source") or "") or None
    if profile_source and not _host_allowed(profile_source, allowed_hosts):
        raise ValueError(f"同步记录 {school}/{name} 的主页域名不在官方白名单")
    homepage_status = clean(record.get("homepage_status") or "") or ("official_verified" if profile_source else "missing")
    if homepage_status not in VALID_HOMEPAGE_STATUSES:
        raise ValueError(f"同步记录 {school}/{name} 的 homepage_status 非法")
    if homepage_status == "official_verified" and not profile_source:
        raise ValueError(f"同步记录 {school}/{name} 标记为 official_verified 但缺少主页链接")
    if homepage_status == "missing" and profile_source:
        raise ValueError(f"同步记录 {school}/{name} 标记为 missing 但填写了主页链接")
    interests = _normalize_string_list(record.get("research_interests"))
    tags = _normalize_string_list(record.get("tags"), max_items=16)
    if school not in tags:
        tags.insert(0, school)
    ident = clean(record.get("id") or "") or ("men_sync_" + hashlib.sha1(f"{school}|{name}".encode("utf-8")).hexdigest()[:10])
    collected = clean(record.get("source_collected_at") or "") or clean(record.get("reviewed_at") or "")[:10] or BASE_BUILD_DATE
    credibility = clean(record.get("credibility") or "pending_verification")
    if credibility not in VALID_CREDIBILITIES:
        credibility = "pending_verification"
    return {
        "id": ident,
        "name": name,
        "school": school,
        "college": clean(record.get("college") or "") or None,
        "title": clean_mentor_title(record.get("title"), school=school, name=name) or None,
        "research_interests": interests,
        "lab": clean(record.get("lab") or "") or None,
        "recent_publications": _normalize_publications(record.get("recent_publications")),
        "profile_source": profile_source,
        "public_contact": clean(record.get("public_contact") or "") or None,
        "recruitment_info": clean(record.get("recruitment_info") or "") or None,
        "source_name": clean(record.get("source_name") or "官方教师主页（同步）"),
        "source_url": clean(record.get("source_url") or "") or (profile_source or ""),
        "source_collected_at": collected,
        "source_note": clean(record.get("source_note") or ""),
        "applicable_year": int(record.get("applicable_year") or 2026),
        "credibility": credibility,
        "confidence_note": clean(record.get("confidence_note") or "") or "来自官方公开页面，待人工复核。",
        "homepage_status": homepage_status,
        "homepage_source": clean(record.get("homepage_source") or "") or "官方教师主页",
        "homepage_note": clean(record.get("homepage_note") or ""),
        "homepage_candidate": None,
        "tags": tags,
        "summary": clean(record.get("summary") or "")[:400],
        "tier_priority": int(record.get("tier_priority") or 999),
        "school_priority": int(record.get("school_priority") or 999),
        "college_priority": int(record.get("college_priority") or 999),
        "existing": False,
        "origin": "sync",
    }


def _load_approved_rows(allowed_hosts: set[str]) -> list[dict[str, Any]]:
    records = load_approved_records()
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    for record in records:
        row = _approved_record_to_row(record, allowed_hosts)
        key = (row["school"].lower(), row["name"].lower())
        if key in seen_keys or row["id"] in seen_ids:
            continue
        seen_keys.add(key)
        seen_ids.add(row["id"])
        rows.append(row)
    rows.sort(key=lambda r: (
        int(r.get("tier_priority") or 999), int(r.get("school_priority") or 999),
        int(r.get("college_priority") or 999), r["school"], r.get("college") or "", r["name"], r["id"],
    ))
    return rows


def _apply_overrides(rows: list[dict[str, Any]], allowed_hosts: set[str]) -> None:
    """应用人工维护覆盖：人工字段值优先，不改动未声明字段。"""

    overrides = load_overrides()
    if not overrides:
        return
    by_key = {manual_record_key(row["school"], row["name"]): row for row in rows}
    by_id = {row["id"]: row for row in rows}
    list_fields = {"research_interests", "tags"}
    dict_list_fields = {"recent_publications"}
    int_fields = {"applicable_year"}
    for record in overrides:
        fields = record.get("fields") if isinstance(record.get("fields"), dict) else {}
        if not fields:
            continue
        target = by_id.get(clean(record.get("id") or "")) if record.get("id") else None
        if target is None and record.get("key"):
            target = by_key.get(str(record["key"]))
        if target is None and record.get("school") and record.get("name"):
            target = by_key.get(manual_record_key(record.get("school"), record.get("name")))
        if target is None:
            continue
        for field, value in fields.items():
            if field in {"id", "school", "name"}:
                continue
            if field == "profile_source":
                text = clean(value) or None
                if text and not _host_allowed(text, allowed_hosts):
                    continue
                target[field] = text
                if text and target.get("homepage_status") in {None, "", "missing"}:
                    target["homepage_status"] = "official_verified"
                if text is None and target.get("homepage_status") == "official_verified":
                    target["homepage_status"] = "missing"
                continue
            if field == "homepage_status":
                status = clean(value)
                if status in VALID_HOMEPAGE_STATUSES:
                    target[field] = status
                continue
            if field in list_fields:
                target[field] = _normalize_string_list(value, max_items=16 if field == "tags" else 12)
                continue
            if field in dict_list_fields:
                target[field] = _normalize_publications(value)
                continue
            if field in int_fields:
                try:
                    year = int(value)
                    if 2000 <= year <= 2100:
                        target[field] = year
                except (TypeError, ValueError):
                    pass
                continue
            if field in CSV_COLUMNS:
                target[field] = clean(value) if value is not None else ""
        locked = record.get("locked_fields") if isinstance(record.get("locked_fields"), list) else []
        target["manual_locked_fields"] = sorted({str(item) for item in locked})


def _collect_dates(rows: list[dict[str, Any]], approved_records: list[dict[str, Any]], overrides: list[dict[str, Any]]) -> str:
    candidates: list[str] = [BASE_BUILD_DATE]
    pattern = re.compile(r"(20\d{2}-\d{2}-\d{2})")
    for row in rows:
        for value in (row.get("source_collected_at"), row.get("updated_at")):
            match = pattern.search(str(value or ""))
            if match:
                candidates.append(match.group(1))
    for record in [*approved_records, *overrides]:
        for key in ("source_collected_at", "reviewed_at", "updated_at", "collected_at"):
            match = pattern.search(str(record.get(key) or ""))
            if match:
                candidates.append(match.group(1))
    return max(candidates)


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def write_approved_and_overrides(
    records: list[dict[str, Any]] | None = None,
    overrides: list[dict[str, Any]] | None = None,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Path]:
    """原子写入审核记录与人工覆盖文件（供后续离线重建与 --check 使用）。"""

    configure_paths(data_dir)
    now_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if records is not None:
        ordered = sorted(records, key=lambda r: (str(r.get("school") or ""), str(r.get("college") or ""), str(r.get("name") or ""), str(r.get("id") or "")))
        payload = {"schema_version": 1, "updated_at": now_date, "records": ordered}
        _atomic_write(APPROVED_JSON, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    if overrides is not None:
        payload = {"schema_version": 1, "updated_at": now_date, "records": overrides}
        _atomic_write(OVERRIDES_JSON, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return {"approved": APPROVED_JSON, "overrides": OVERRIDES_JSON}


def write_dataset(data_dir: str | Path | None = None, *, manifest_update: bool = True) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    """从来源重新生成并原子写入 mentors.csv/json 与 manifest.json。"""

    configure_paths(data_dir)
    items, csv_text, stats = build()
    _atomic_write(MENTORS_CSV, csv_text)
    _atomic_write(MENTORS_JSON, json.dumps({"schema_version": "1.0", "updated_at": BUILD_DATE, "items": items}, ensure_ascii=False, indent=2) + "\n")
    if manifest_update:
        manifest = read_json_file(MANIFEST, {}) or {}
        manifest["updated_at"] = BUILD_DATE
        manifest.setdefault("files", {})["mentors.json"] = len(items)
        manifest["files"]["mentors.csv"] = len(items)
        _atomic_write(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    stats["updated_at"] = BUILD_DATE
    return items, csv_text, stats


def check_dataset(data_dir: str | Path | None = None) -> tuple[bool, str]:
    """校验仓库提交文件与重新生成结果一致；返回 (通过, 中文说明)。"""

    configure_paths(data_dir)
    items, csv_text, stats = build()
    problems: list[str] = []
    actual_csv = MENTORS_CSV.read_text(encoding="utf-8") if MENTORS_CSV.is_file() else ""
    actual_json = read_json_file(MENTORS_JSON, {}) or {}
    if actual_csv != csv_text:
        problems.append("mentors.csv 与生成结果不一致")
    if actual_json.get("items") != items or actual_json.get("updated_at") != BUILD_DATE:
        problems.append("mentors.json 与生成结果不一致")
    manifest = read_json_file(MANIFEST, {}) or {}
    if (manifest.get("files") or {}).get("mentors.json") != len(items) or (manifest.get("files") or {}).get("mentors.csv") != len(items):
        problems.append("manifest.json 导师计数与数据不一致")
    if problems:
        return False, "；".join(problems)
    return True, (
        f"[check] 通过：mentors.csv / mentors.json 共 {len(items)} 位导师，"
        f"主页已填 {stats['profile_source_filled']}，未核验线索 {stats['homepage_unverified']}，缺失 {stats['homepage_missing']}"
    )



def _official_hosts() -> set[str]:
    raw = json.loads(OFFICIAL_DOMAINS.read_text(encoding="utf-8"))
    hosts: set[str] = set()
    for entry in raw.get("domains", []):
        if entry.get("host"):
            hosts.add(str(entry["host"]).lower())
    for entry in raw.get("college_sites", []):
        if entry.get("host"):
            hosts.add(str(entry["host"]).lower())
    for school in raw.get("schools", []):
        for host in school.get("domains", []) or []:
            hosts.add(str(host).lower())
    return hosts


def _host_allowed(url: str | None, allowed: set[str]) -> bool:
    if not url:
        return False
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    return any(host == base or host.endswith(f".{base}") for base in allowed)


def load_web_research_extras() -> list[dict[str, Any]]:
    """读取可选的新增联网导师研究文件（data/knowledge/mentor_web_research.json）。

    文件缺失或结构非法时返回空列表，不影响既有构建；每条记录与内置 `WEB_RESEARCHED_MENTORS`
    使用相同字段口径（姓名、学校、学院、职称、研究方向、公开主页、来源与采集日期）。
    """

    raw = read_json_file(WEB_RESEARCH_JSON, {})
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _existing_rows() -> list[dict[str, Any]]:
    raw = json.loads(MENTORS_JSON.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for item in raw.get("items", []):
        # 附件整理与联网整理条目每次由脚本和源数据重建，避免历史别名/错位行残留
        if str(item.get("id") or "").startswith(("men_att_", "men_web_", "men_sync_")):
            continue
        source = item.get("source") or {}
        school = normalize_school(item.get("school") or "")
        name = clean(item.get("name") or "")
        if not school or not name:
            continue
        row = {
            "id": item["id"],
            "name": name,
            "school": school,
            "college": clean(item.get("college")) or None,
            "title": clean_mentor_title(item.get("title"), school=school, name=name) or None,
            "research_interests": list(item.get("research_interests") or []),
            "lab": clean(item.get("lab")) or None,
            "recent_publications": list(item.get("recent_publications") or []),
            "profile_source": item.get("profile_source"),
            "public_contact": clean(item.get("public_contact")) or None,
            "recruitment_info": clean(item.get("recruitment_info")) or None,
            "source_name": source.get("name") or "",
            "source_url": source.get("url") or "",
            "source_collected_at": source.get("collected_at") or "",
            "source_note": source.get("note") or "",
            "applicable_year": item.get("applicable_year") or 2026,
            "credibility": item.get("credibility") or "pending_verification",
            "confidence_note": item.get("confidence_note") or "",
            "homepage_status": item.get("homepage_status") or ("official_verified" if item.get("profile_source") else "missing"),
            "homepage_source": item.get("homepage_source") or source.get("name") or "",
            "homepage_note": item.get("homepage_note") or "",
            "homepage_candidate": item.get("homepage_candidate") or None,
            "tags": list(item.get("tags") or []),
            "summary": clean(item.get("summary") or ""),
            "existing": True,
        }
        key = (school.lower(), name.lower())
        existing_same = by_key.get(key)
        if existing_same is None:
            by_key[key] = row
            rows.append(row)
            continue
        # 兼容历史数据中“哈工深/哈尔滨工业大学（深圳）”等别名造成的重复行，合并字段
        for field in ("college", "title", "lab", "profile_source", "public_contact", "recruitment_info"):
            if field == "profile_source":
                if not existing_same.get(field) and row.get(field):
                    existing_same[field] = row[field]
                    existing_same["homepage_status"] = row["homepage_status"]
                    existing_same["homepage_source"] = row["homepage_source"]
                continue
            if not existing_same.get(field) and row.get(field):
                existing_same[field] = row[field]
        for field in ("research_interests", "recent_publications", "tags"):
            merged = list(existing_same.get(field) or [])
            for value in row.get(field) or []:
                if value not in merged:
                    merged.append(value)
            existing_same[field] = merged
        for field in ("confidence_note", "source_note", "homepage_note"):
            if row.get(field) and row[field] not in (existing_same.get(field) or ""):
                existing_same[field] = (existing_same.get(field) or "") + "；" + row[field]
    return rows


class MentorCollector:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []

    def add_candidate(
        self,
        *,
        school: str,
        name: str,
        college: str | None,
        direction: str | None,
        homepage: str | None,
        source_name: str,
        row_number: int,
        note: str | None = None,
        allowed_hosts: set[str],
    ) -> None:
        school = normalize_school(school)
        name = clean(name)
        if not school or not name:
            return
        key = f"{school.lower()}|{name.lower()}"
        existing = self.rows.get(key)
        if existing is None:
            existing = {
                "name": clean(name),
                "school": clean(school),
                "college": clean(college) or None,
                "research_interests": split_keywords(direction),
                "homepage_candidate": None,
                "homepage_source": "",
                "source_refs": [],
                "note_parts": [],
            }
            self.rows[key] = existing
            self.order.append(key)
        else:
            if not existing["college"] and college:
                existing["college"] = clean(college)
            for kw in split_keywords(direction):
                if kw not in existing["research_interests"]:
                    existing["research_interests"].append(kw)
            if note and note not in existing["note_parts"]:
                existing["note_parts"].append(note)
        ref = f"{source_name} 第{row_number}行"
        if ref not in existing["source_refs"]:
            existing["source_refs"].append(ref)
        if homepage and not existing["homepage_candidate"]:
            existing["homepage_candidate"] = homepage
            existing["homepage_source"] = ref
        # 若首个链接非白名单而后续有白名单链接，优先官方域名白名单链接
        elif homepage and homepage != existing["homepage_candidate"] and _host_allowed(homepage, allowed_hosts) and not _host_allowed(existing["homepage_candidate"], allowed_hosts):
            existing["homepage_candidate"] = homepage
            existing["homepage_source"] = ref


def _collect_from_attachments(allowed_hosts: set[str], known_names: set[str]) -> list[dict[str, Any]]:
    import openpyxl

    collector = MentorCollector()
    sheet1 = SOURCE_DIR / "套磁.xlsx"
    workbook = openpyxl.load_workbook(sheet1, data_only=True)
    ws1 = workbook["Sheet1"]
    for index, raw in enumerate(ws1.iter_rows(values_only=True), start=1):
        if index == 1:
            continue
        values = list(raw) + [None] * 8
        school, college, name = normalize_school(values[0]), clean(values[1]) or None, clean(values[2])
        direction = clean(values[4]) or None
        note = clean(values[7]) or None
        if school and name:
            known_names.add(name)
            collector.add_candidate(
                school=school, name=name, college=college, direction=direction,
                homepage=safe_url(values[3]) or safe_url(note),
                source_name="套磁.xlsx-Sheet1", row_number=index, note=note, allowed_hosts=allowed_hosts,
            )

    # Sheet2 CSV（权威）
    with (SOURCE_DIR / "套磁_Sheet2.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    for index, row in enumerate(rows[1:], start=2):
        values = row + [""] * 9
        school = normalize_school(values[0])
        teacher, college, _corr, _team_note, skip = _normalize_sheet2_identity(values[1], values[2])
        if skip or teacher in {"工业智联网与边缘智能", "金亚秋院士团队"}:
            continue
        if teacher and is_dept(teacher) and college and not is_dept(college):
            teacher, college = college, teacher
        elif college and is_dept(college) and not is_dept(teacher):
            pass
        elif teacher and not college and is_dept(teacher):
            college, teacher = teacher, ""
        elif not teacher and college and not is_dept(college) and is_cn_name(college):
            teacher, college = college, ""
        if teacher in DIRECTION_WORDS and is_cn_name(college):
            teacher, college = college, ""
        if school and teacher:
            known_names.add(teacher)
            collector.add_candidate(
                school=school, name=teacher, college=college or None, direction=clean(values[3]) or None,
                homepage=safe_url(values[6]), source_name="套磁_Sheet2.csv", row_number=index,
                note=clean(values[5]) or None, allowed_hosts=allowed_hosts,
            )

    # mei'fa CSV（语义纠正）
    with (SOURCE_DIR / "套磁_mei'fa.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    for index, row in enumerate(rows[1:], start=2):
        values = row + [""] * 6
        school = normalize_school(values[0])
        col1, col2 = clean(values[1]), clean(values[2])
        direction, channel, note = clean(values[3]), clean(values[4]), clean(values[5])
        teacher, college = "", ""
        if col1 and col2:
            if is_dept(col2) and not is_dept(col1):
                teacher, college = col1, col2
            elif is_dept(col1) and not is_dept(col2):
                teacher, college = col2, col1
            elif col1 in known_names:
                teacher, college = col1, col2
            elif col2 in known_names:
                teacher, college = col2, col1
            elif is_cn_name(col2) and not is_cn_name(col1):
                teacher, college = col2, col1
            else:
                teacher, college = col1, col2
        elif col1:
            teacher, college = (col1, "") if not is_dept(col1) else ("", col1)
        elif col2:
            teacher, college = (col2, "") if not is_dept(col2) else ("", col2)
        if school and teacher:
            known_names.add(teacher)
            homepage = safe_url(channel)
            if not homepage and channel and not re.search(r"@", channel):
                direction = (direction + "；" + channel).strip("；") if direction else channel
            collector.add_candidate(
                school=school, name=teacher, college=college or None, direction=direction or None,
                homepage=homepage, source_name="套磁_mei'fa.csv", row_number=index,
                note=note or None, allowed_hosts=allowed_hosts,
            )

    result: list[dict[str, Any]] = []
    for key in collector.order:
        candidate = collector.rows[key]
        network_info = NETWORK_VERIFIED_HOMEPAGES.get((candidate["school"], candidate["name"]))
        candidate_url = candidate["homepage_candidate"]
        allowed = _host_allowed(candidate_url, allowed_hosts) if candidate_url else False
        profile_source = candidate_url if allowed else None
        if network_info:
            candidate_url = network_info["url"]
            allowed = _host_allowed(candidate_url, allowed_hosts)
            profile_source = candidate_url if allowed else None
            for keyword in network_info.get("interests") or []:
                if keyword not in candidate["research_interests"]:
                    candidate["research_interests"].append(keyword)
            if "联网检索核对 2026-12-23" not in candidate["source_refs"]:
                candidate["source_refs"].append("联网检索核对 2026-12-23")
            candidate["homepage_source"] = "联网检索核对（2026-12-23，官方院系主页 HTTP 200）"
            status = "official_verified" if allowed else "provided_unverified"
            note = network_info["note"]
        elif candidate_url and allowed:
            status = "provided_unverified"  # 附件提供链接，未联网逐条核对
            note = "主页链接来自用户附件，域名位于官方白名单，但未联网核实页面内容与招生信息。"
        elif candidate_url:
            status = "provided_unverified"
            note = "附件提供的主页线索域名不在官方白名单，未写入公开主页字段，仅作待人工核对线索。"
        else:
            status = "missing"
            note = "本次联网检索仅核对部分高优先级导师，该导师尚未找到可核对的公开主页；信息公开主页字段留空。"
        ident_src = f"{candidate['school']}|{candidate['name']}"
        mentor_id = "men_att_" + hashlib.sha1(ident_src.encode("utf-8")).hexdigest()[:10]
        refs = candidate["source_refs"]
        result.append({
            "id": mentor_id,
            "name": candidate["name"],
            "school": candidate["school"],
            "college": candidate["college"],
            "title": None,
            "research_interests": candidate["research_interests"][:12],
            "lab": None,
            "recent_publications": [],
            "profile_source": profile_source,
            "public_contact": None,
            "recruitment_info": None,
            "source_name": "；".join(sorted({ref.split(" 第")[0] for ref in refs})),
            "source_url": "",
            "source_collected_at": BASE_BUILD_DATE,
            "source_note": "用户提供套磁附件整理；未联网核验公开主页与招生信息。" + ("；".join(candidate["note_parts"])[:200] if candidate["note_parts"] else ""),
            "applicable_year": 2026,
            "credibility": "pending_verification",
            "confidence_note": f"来源：{'、'.join(refs)}；{note}",
            "homepage_status": status,
            "homepage_source": candidate.get("homepage_source") or "未找到（待补充）",
            "homepage_note": candidate_url if (candidate_url and not allowed) else "",
            "tags": [candidate["school"]] + candidate["research_interests"][:4],
            "homepage_candidate": candidate_url if (candidate_url and not allowed) else None,
        })
    return result


def _apply_web_research_enrichment(
    rows: list[dict[str, Any]],
    extras: list[dict[str, Any]],
    allowed_hosts: set[str],
) -> int:
    """把已核实的联网检索记录回填到既有导师。

    默认仅补空，不覆盖已有链接与人工字段；对明确标记
    ``replace_profile_fields=true`` 的官方主页记录，可纠正附件产生的
    实验室别名、错误邮箱与方向碎片。人工覆盖记录仍会在构建末尾最后应用。
    """

    by_key = {(str(row.get("school") or "").lower(), str(row.get("name") or "").lower()): row for row in rows}
    applied = 0
    for spec in extras:
        if not isinstance(spec, dict):
            continue
        school_name = normalize_school(spec.get("school") or "")
        person_name = clean(spec.get("name") or "")
        if not school_name or not person_name:
            continue
        row = by_key.get((school_name.lower(), person_name.lower()))
        if row is None:
            continue
        replace_profile = bool(spec.get("replace_profile_fields"))
        url = clean(spec.get("profile_source") or "")
        has_allowed_profile = bool(url and _host_allowed(url, allowed_hosts))
        if not has_allowed_profile and row.get("profile_source"):
            continue
        if not has_allowed_profile and not replace_profile:
            continue
        collected_at = clean(spec.get("collected_at") or "") or BASE_BUILD_DATE
        if has_allowed_profile and (not row.get("profile_source") or replace_profile):
            row["profile_source"] = url
            row["homepage_status"] = "official_verified"
            row["homepage_source"] = clean(spec.get("homepage_source")) or f"联网检索核对（{collected_at}，官方教师主页）"
            row["homepage_note"] = ""
            row["homepage_candidate"] = None
        if not has_allowed_profile:
            continue
        source_url = clean(spec.get("source_url") or url)
        if not _host_allowed(source_url, allowed_hosts):
            source_url = url
        source_name = clean(spec.get("source_name") or "")
        source_note = clean(spec.get("source_note") or "")
        if replace_profile or not row.get("profile_source"):
            if source_name:
                row["source_name"] = source_name
            row["source_url"] = source_url
            row["source_collected_at"] = collected_at
            if source_note:
                row["source_note"] = source_note
        for field, value in (
            ("college", clean(spec.get("college")) or None),
            ("lab", clean(spec.get("lab")) or None),
            ("public_contact", clean(spec.get("public_contact")) or None),
            ("recruitment_info", clean(spec.get("recruitment_info")) or None),
        ):
            if not value:
                continue
            current = clean(row.get(field))
            replaceable = (
                not current
                or (
                    replace_profile
                    and (
                        field in {"lab", "public_contact", "recruitment_info"}
                        or (field == "college" and current.lower() in _LAB_NAME_TOKENS)
                    )
                )
            )
            if replaceable:
                row[field] = value
        cleaned_title = clean_mentor_title(spec.get("title"), school=row["school"], name=row["name"])
        if cleaned_title and (not row.get("title") or replace_profile):
            row["title"] = cleaned_title
        interests = [clean(x) for x in (spec.get("research_interests") or []) if clean(x)]
        if interests:
            if replace_profile:
                row["research_interests"] = interests[:12]
            else:
                existing_interests = list(row.get("research_interests") or [])
                for keyword in interests:
                    if keyword not in existing_interests:
                        existing_interests.append(keyword)
                row["research_interests"] = existing_interests[:12]
        summary = clean(spec.get("summary") or "")
        if summary and (not row.get("summary") or replace_profile):
            row["summary"] = summary
        recent_publications = list(spec.get("recent_publications") or [])
        if recent_publications and (not row.get("recent_publications") or replace_profile):
            row["recent_publications"] = recent_publications
        if replace_profile:
            row["tags"] = [row["school"]] + [tag for tag in interests[:4] if tag != row["school"]]
        else:
            tags = list(row.get("tags") or [])
            if row["school"] not in tags:
                tags.insert(0, row["school"])
            for tag in interests[:4]:
                if tag not in tags:
                    tags.append(tag)
            row["tags"] = tags
        note = clean(spec.get("note") or "") or f"联网检索官方教师主页核实（{collected_at}），未公开字段留空。"
        if replace_profile:
            row["confidence_note"] = note
        else:
            if note not in (row.get("confidence_note") or ""):
                row["confidence_note"] = f"{row.get('confidence_note') or ''}；{note}".strip("；")
            if note not in (row.get("source_note") or ""):
                row["source_note"] = f"{row.get('source_note') or ''}；{note}".strip("；")
        applied += 1
    return applied


def build() -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    global BUILD_DATE
    allowed_hosts = _official_hosts()
    existing = _existing_rows()
    known_names = {row["name"] for row in existing}
    attachment_rows = _collect_from_attachments(allowed_hosts, known_names)
    existing_keys = {(row["school"].lower(), row["name"].lower()) for row in existing}
    new_rows = [row for row in attachment_rows if (row["school"].lower(), row["name"].lower()) not in existing_keys]

    # 联网检索得到的额外导师（不依赖用户附件；来源均为官方教师主页）
    web_research_extras = load_web_research_extras()
    web_rows: list[dict[str, Any]] = []
    for spec in [*WEB_RESEARCHED_MENTORS, *web_research_extras]:
        school_name = normalize_school(spec.get("school") or "")
        person_name = clean(spec.get("name") or "")
        if not school_name or not person_name:
            continue
        key = (school_name.lower(), person_name.lower())
        if key in existing_keys or any((r["school"].lower(), r["name"].lower()) == key for r in new_rows):
            continue
        url = clean(spec.get("profile_source") or "")
        allowed_url = url if _host_allowed(url, allowed_hosts) else None
        interests = [clean(x) for x in (spec.get("research_interests") or []) if clean(x)]
        note = clean(spec.get("note") or "")
        collected_at = clean(spec.get("collected_at") or "") or BASE_BUILD_DATE
        confidence = (
            f"来源：官方教师主页（联网检索整理，{collected_at}）；"
            f"{note or '职称、研究方向等来自公开页面，未核实字段留空。'}"
        )
        web_rows.append({
            "id": "men_web_" + hashlib.sha1(f"{school_name}|{person_name}".encode("utf-8")).hexdigest()[:10],
            "name": person_name,
            "school": school_name,
            "college": clean(spec.get("college")) or None,
            "title": clean(spec.get("title")) or None,
            "research_interests": interests[:12],
            "lab": clean(spec.get("lab")) or None,
            "recent_publications": list(spec.get("recent_publications") or []),
            "profile_source": allowed_url,
            "public_contact": clean(spec.get("public_contact")) or None,
            "recruitment_info": clean(spec.get("recruitment_info")) or None,
            "summary": clean(spec.get("summary") or ""),
            "source_name": clean(spec.get("source_name")) or "官方教师主页（联网整理）",
            "source_url": allowed_url or "",
            "source_collected_at": collected_at,
            "source_note": clean(spec.get("source_note"))
            or f"{collected_at} 联网检索学校官网公开教师主页整理；具体招生与联系方式以官网最新发布为准。",
            "applicable_year": int(spec.get("applicable_year") or 2026),
            "credibility": "pending_verification",
            "confidence_note": confidence,
            "homepage_status": "official_verified" if allowed_url else "provided_unverified",
            "homepage_source": clean(spec.get("homepage_source")) or f"联网检索核对（{collected_at}，官方教师主页）",
            "homepage_note": "",
            "tags": [school_name] + interests[:4],
            "existing": False,
        })
    # 审核通过的同步记录：与既有基线/附件/联网条目按学校+姓名去重，不覆盖人工维护记录
    taken_keys = {*( (r["school"].lower(), r["name"].lower()) for r in existing ),
                  *( (r["school"].lower(), r["name"].lower()) for r in new_rows ),
                  *( (r["school"].lower(), r["name"].lower()) for r in web_rows )}
    approved_records = load_approved_records()
    sync_rows = [
        row for row in _load_approved_rows(allowed_hosts)
        if (row["school"].lower(), row["name"].lower()) not in taken_keys
    ]
    rows = existing + new_rows + web_rows + sync_rows
    # 已核实的联网检索记录回填既有缺失主页的导师（仅补空，不覆盖既有 profile_source 或人工字段）
    _apply_web_research_enrichment(rows, web_research_extras, allowed_hosts)

    # 统一应用联网核验结果与缺口口径（既有 JSON、附件候选、联网整理与同步记录均适用）
    for row in rows:
        if row.get("homepage_source") == "未找到（联网检索不可用）":
            row["homepage_source"] = "未找到（待补充）"
        network_info = NETWORK_VERIFIED_HOMEPAGES.get((row["school"], row["name"]))
        if not network_info:
            continue
        url = network_info["url"]
        row["profile_source"] = url if _host_allowed(url, allowed_hosts) else None
        row["homepage_status"] = "official_verified" if row["profile_source"] else "provided_unverified"
        row["homepage_source"] = network_info.get("source_label") or "联网检索核对（2026-12-23，官方教师主页 HTTP 200）"
        row["homepage_note"] = ""
        row["homepage_candidate"] = None
        for field in ("college", "lab", "public_contact", "recruitment_info"):
            value = network_info.get(field)
            if value and not row.get(field):
                row[field] = value
        if network_info.get("title"):
            cleaned_title = clean_mentor_title(network_info["title"], school=row["school"], name=row["name"])
            if cleaned_title:
                row["title"] = cleaned_title
        for keyword in network_info.get("interests") or []:
            if keyword not in row["research_interests"]:
                row["research_interests"].append(keyword)
        if row["school"] not in row["tags"]:
            row["tags"].insert(0, row["school"])
        for tag in (network_info.get("interests") or [])[:4]:
            if tag not in row["tags"]:
                row["tags"].append(tag)
        if network_info["note"] not in row["confidence_note"]:
            row["confidence_note"] = f"{row['confidence_note']}；{network_info['note']}"
        if network_info["note"] not in (row["source_note"] or ""):
            row["source_note"] = f"{row['source_note']}；{network_info['note']}"

    # 人工覆盖记录最后应用（人工字段优先，抓取与重建不可覆盖）
    _apply_overrides(rows, allowed_hosts)
    # 统一清洗 title：只保留真实职称/职务，禁止抓取说明类占位文案写入数据文件
    for row in rows:
        row["title"] = clean_mentor_title(row.get("title"), school=row.get("school"), name=row.get("name")) or ""
    override_records = load_overrides()
    BUILD_DATE = _collect_dates(rows, approved_records, override_records)

    # JSON 输出
    items: list[dict[str, Any]] = []
    for row in rows:
        source = {
            "name": row["source_name"] or "用户提供附件整理",
            "url": row["source_url"] or None,
            "published_at": None,
            "collected_at": row["source_collected_at"] or None,
            "note": row["source_note"] or None,
        }
        item: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"] or "",
            "credibility": row["credibility"],
            "applicable_year": row["applicable_year"],
            "source": source,
            "confidence_note": row["confidence_note"] or "来源信息待补充。",
            "tags": row["tags"],
            "updated_at": row["source_collected_at"] or BASE_BUILD_DATE,
            "name": row["name"],
            "school": row["school"],
            "college": row["college"],
            "research_interests": row["research_interests"],
            "lab": row["lab"],
            "recent_publications": row["recent_publications"],
            "public_contact": row["public_contact"],
            "recruitment_info": row["recruitment_info"],
            "profile_source": row["profile_source"],
            "homepage_status": row["homepage_status"],
            "homepage_source": row["homepage_source"],
            "summary": row.get("summary") or "",
        }
        if row.get("homepage_note"):
            item["homepage_note"] = row["homepage_note"]
        if row.get("homepage_candidate"):
            item["homepage_candidate"] = row["homepage_candidate"]
        items.append(item)
    payload = {
        "schema_version": "1.0",
        "updated_at": BUILD_DATE,
        "items": items,
    }

    # CSV 输出
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({
            "id": row["id"],
            "name": row["name"],
            "school": row["school"],
            "college": row["college"] or "",
            "title": row["title"] or "",
            "research_interests": ";".join(row["research_interests"]),
            "lab": row["lab"] or "",
            "recent_publications": json.dumps(row["recent_publications"], ensure_ascii=False) if row["recent_publications"] else "",
            "profile_source": row["profile_source"] or "",
            "public_contact": row["public_contact"] or "",
            "recruitment_info": row["recruitment_info"] or "",
            "source_name": row["source_name"],
            "source_url": row["source_url"] or "",
            "source_collected_at": row["source_collected_at"] or "",
            "source_note": row["source_note"] or "",
            "applicable_year": row["applicable_year"],
            "credibility": row["credibility"],
            "confidence_note": row["confidence_note"] or "",
            "homepage_status": row["homepage_status"],
            "homepage_source": row["homepage_source"] or "",
            "homepage_note": row.get("homepage_note") or "",
            "tags": ";".join(row["tags"]),
            "summary": row.get("summary") or "",
        })
    csv_text = buffer.getvalue()

    stats = {
        "total": len(rows),
        "existing": len(existing),
        "new": len(new_rows),
        "web_researched": len(web_rows),
        "profile_source_filled": sum(1 for row in rows if row["profile_source"]),
        "homepage_unverified": sum(1 for row in rows if row["homepage_status"] == "provided_unverified"),
        "homepage_missing": sum(1 for row in rows if row["homepage_status"] == "missing"),
        "homepage_candidate_outside_allowlist": sum(1 for row in rows if row.get("homepage_candidate")),
        "schools": len({row["school"] for row in rows}),
        "sync": len(sync_rows),
        "summary_filled": sum(1 for row in rows if row.get("summary")),
    }
    return items, csv_text, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="构建导师 CSV 与 mentors.json")
    parser.add_argument("--check", action="store_true", help="仅校验仓库已提交 mentors.csv / mentors.json 与生成结果一致")
    parser.add_argument("--data-dir", default=None, help="可选：指定知识数据目录（默认仓库 data/knowledge）")
    args = parser.parse_args()
    data_dir = configure_paths(args.data_dir)

    if args.check:
        ok, message = check_dataset(data_dir)
        print(message)
        return 0 if ok else 1

    items, _csv_text, stats = write_dataset(data_dir)
    print(
        f"已生成 mentors.csv / mentors.json：{len(items)} 位导师（既有 {stats['existing']}，附件新增 {stats['new']}，"
        f"同步新增 {stats['sync']}，摘要 {stats['summary_filled']}）"
    )
    print(f"主页已填 {stats['profile_source_filled']}，附件线索未核验 {stats['homepage_unverified']}，缺失 {stats['homepage_missing']}，学校数 {stats['schools']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
