"""导师同步目标目录：读取 mentor_sync_targets.json，展开学校优先级队列与学院抓取单元。

规则：
- 学校按层级优先级（清北、华五、C9 补充、其他 985、211、中科院）排序，同一学校只入队一次；
- 学院按目录 priority 排序；
- 任何入口 URL 的主机必须命中 official_domains.json 官方白名单，否则不发起请求并生成配置缺口。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings
from app.services.crawl_verification_service import (
    _official_domains_path,
    normalize_host,
)

TARGETS_FILENAME = "mentor_sync_targets.json"


@dataclass
class CollegeTarget:
    school: str
    college: str
    url: str
    faculty_url: str = ""
    kind: str = ""
    priority: int = 999
    verified_at: str | None = None
    notes: str = ""

    @property
    def target_key(self) -> str:
        return f"{self.school}|{self.college}"

    @property
    def seed_url(self) -> str:
        return self.faculty_url or self.url


@dataclass
class SchoolTarget:
    school: str
    tiers: list[str]
    priority: int
    domains: list[str] = field(default_factory=list)
    college_list_url: str = ""
    colleges: list[CollegeTarget] = field(default_factory=list)
    notes: str = ""


@dataclass
class TargetCatalog:
    schema_version: int
    updated_at: str
    included_scope_note: str
    tiers: list[dict[str, Any]]
    schools: list[SchoolTarget]
    raw: dict[str, Any] = field(default_factory=dict)

    def tier_map(self) -> dict[str, dict[str, Any]]:
        return {str(t.get("code")): t for t in self.tiers}

    def tier_priority(self, code: str) -> int:
        for tier in self.tiers:
            if str(tier.get("code")) == code:
                return int(tier.get("priority") or 999)
        return 999

    def school_primary_tier(self, school: SchoolTarget) -> tuple[str, int]:
        ranked = sorted(
            ((code, self.tier_priority(code)) for code in school.tiers),
            key=lambda item: (item[1], item[0]),
        )
        return ranked[0] if ranked else ("", 999)


def targets_path(settings: Settings | None = None) -> Path:
    settings = settings or get_effective_settings()
    raw = str(getattr(settings, "mentor_sync_targets_file", "") or "")
    if raw:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            cwd_candidate = Path.cwd() / path
            if cwd_candidate.is_file():
                return cwd_candidate
            repo_candidate = Path(__file__).resolve().parents[4] / path
            if repo_candidate.is_file():
                return repo_candidate
        return path
    knowledge_dir = Path(str(getattr(settings, "knowledge_dir", "./data/knowledge") or "./data/knowledge")).expanduser()
    if not knowledge_dir.is_absolute():
        cwd_candidate = Path.cwd() / knowledge_dir
        if cwd_candidate.exists():
            knowledge_dir = cwd_candidate
        else:
            knowledge_dir = Path(__file__).resolve().parents[4] / knowledge_dir
    return knowledge_dir / TARGETS_FILENAME


def load_catalog(settings: Settings | None = None) -> TargetCatalog:
    """读取目标目录；文件缺失时返回空目录（不编造学校/学院）。"""

    path = targets_path(settings)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    tiers = [t for t in raw.get("tiers") or [] if isinstance(t, dict) and t.get("code")]
    schools: list[SchoolTarget] = []
    for entry in raw.get("schools") or []:
        if not isinstance(entry, dict) or not entry.get("school"):
            continue
        school_name = str(entry.get("school")).strip()
        colleges: list[CollegeTarget] = []
        for college_entry in entry.get("colleges") or []:
            if not isinstance(college_entry, dict) or not college_entry.get("name"):
                continue
            url = str(college_entry.get("url") or "").strip()
            faculty_url = str(college_entry.get("faculty_url") or "").strip()
            if not url and not faculty_url:
                continue
            colleges.append(
                CollegeTarget(
                    school=school_name,
                    college=str(college_entry.get("name")).strip(),
                    url=url,
                    faculty_url=faculty_url,
                    kind=str(college_entry.get("kind") or ""),
                    priority=int(college_entry.get("priority") or 999),
                    verified_at=college_entry.get("verified_at"),
                    notes=str(college_entry.get("notes") or ""),
                )
            )
        colleges.sort(key=lambda c: (c.priority, c.college))
        schools.append(
            SchoolTarget(
                school=school_name,
                tiers=[str(code) for code in (entry.get("tiers") or []) if code],
                priority=int(entry.get("priority") or 999),
                domains=[str(domain).lower() for domain in (entry.get("domains") or []) if domain],
                college_list_url=str(entry.get("college_list_url") or "").strip(),
                colleges=colleges,
                notes=str(entry.get("notes") or ""),
            )
        )
    return TargetCatalog(
        schema_version=int(raw.get("schema_version") or 1),
        updated_at=str(raw.get("updated_at") or ""),
        included_scope_note=str(raw.get("included_scope_note") or ""),
        tiers=tiers,
        schools=schools,
        raw=raw,
    )


def official_hosts(settings: Settings | None = None) -> set[str]:
    """当前 official_domains.json 白名单主机集合（domains + college_sites + schools[].domains）。"""

    settings = settings or get_effective_settings()
    path = _official_domains_path(settings)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    hosts: set[str] = set()
    for entry in raw.get("domains") or []:
        if isinstance(entry, dict) and entry.get("host"):
            hosts.add(normalize_host(entry.get("host")))
    for entry in raw.get("college_sites") or []:
        if isinstance(entry, dict):
            host = entry.get("host") or urlsplit(str(entry.get("url") or "")).hostname
            if host:
                hosts.add(normalize_host(host))
    for school in raw.get("schools") or []:
        if isinstance(school, dict):
            for host in school.get("domains") or []:
                if host:
                    hosts.add(normalize_host(host))
    hosts.discard("")
    return hosts


def host_allowed(url: str | None, allowed_hosts: set[str]) -> bool:
    if not url or not allowed_hosts:
        return False
    try:
        host = normalize_host(urlsplit(str(url).strip()).hostname)
    except ValueError:
        return False
    if not host:
        return False
    return any(host == base or host.endswith("." + base) for base in allowed_hosts)


def find_college_by_key(catalog: TargetCatalog, target_key: str) -> CollegeTarget | None:
    """按 target_key（school|college）或学校名查找学院目标。"""

    for school in catalog.schools:
        for college in school.colleges:
            if college.target_key == target_key:
                return college
        if school.school == target_key and len(school.colleges) == 1:
            return school.colleges[0]
    return None


def build_units(
    catalog: TargetCatalog,
    *,
    scope: dict[str, Any] | None = None,
    allowed_hosts: set[str] | None = None,
) -> list[dict[str, Any]]:
    """将目录展开为有序抓取单元列表（tier 优先级 → 学校 → 学院）。"""

    scope = scope or {}
    scope_type = str(scope.get("type") or "all")
    wanted_tier = str(scope.get("tier") or "").strip()
    wanted_school = str(scope.get("school") or "").strip()
    wanted_college = str(scope.get("college") or "").strip()
    wanted_key = str(scope.get("target_key") or "").strip()

    units: list[dict[str, Any]] = []
    for school in catalog.schools:
        if scope_type == "school" and wanted_school and school.school != wanted_school:
            continue
        if scope_type == "college" and wanted_key:
            if not any(c.target_key == wanted_key for c in school.colleges):
                continue
        if wanted_tier:
            tier_codes = set(school.tiers)
            if wanted_tier not in tier_codes:
                continue
        primary_tier, tier_prio = catalog.school_primary_tier(school)
        for college in school.colleges:
            if wanted_school and school.school != wanted_school:
                continue
            if wanted_college and college.college != wanted_college and college.target_key != wanted_college:
                continue
            if scope_type == "college" and wanted_key and college.target_key != wanted_key:
                continue
            host_ok = True
            checked_urls = [url for url in (college.seed_url, college.url, college.faculty_url) if url]
            if allowed_hosts is not None:
                host_ok = any(host_allowed(url, allowed_hosts) for url in checked_urls)
            units.append(
                {
                    "target_key": college.target_key,
                    "tier": primary_tier,
                    "tier_priority": tier_prio,
                    "priority": tier_prio * 100000 + school.priority * 1000 + college.priority,
                    "school": school.school,
                    "college": college.college,
                    "college_kind": college.kind,
                    "seed_url": college.seed_url,
                    "college_url": college.url,
                    "faculty_url": college.faculty_url,
                    "verified_at": college.verified_at,
                    "host_allowed": host_ok,
                }
            )
    units.sort(
        key=lambda u: (
            int(u["tier_priority"]),
            int(u["priority"]),
            u["school"],
            u["college"],
            u["target_key"],
        )
    )
    return units


def list_targets_public(catalog: TargetCatalog, allowed_hosts: set[str]) -> dict[str, Any]:
    """控制台展示用目标目录结构（不含任何敏感配置）。"""

    schools_out: list[dict[str, Any]] = []
    for school in catalog.schools:
        primary_tier, tier_prio = catalog.school_primary_tier(school)
        schools_out.append(
            {
                "school": school.school,
                "tiers": school.tiers,
                "primary_tier": primary_tier,
                "tier_priority": tier_prio,
                "priority": school.priority,
                "domains": school.domains,
                "college_list_url": school.college_list_url,
                "notes": school.notes,
                "colleges": [
                    {
                        "target_key": college.target_key,
                        "name": college.college,
                        "url": college.url,
                        "faculty_url": college.faculty_url,
                        "seed_url": college.seed_url,
                        "kind": college.kind,
                        "priority": college.priority,
                        "verified_at": college.verified_at,
                        "host_allowed": host_allowed(college.seed_url, allowed_hosts),
                        "notes": college.notes,
                    }
                    for college in school.colleges
                ],
            }
        )
    return {
        "schema_version": catalog.schema_version,
        "updated_at": catalog.updated_at,
        "included_scope_note": catalog.included_scope_note,
        "tiers": catalog.tiers,
        "schools": schools_out,
    }
