# 数据模型与自备数据

公开仓库不包含真实运营数据库。本文说明应用启动时希望读取的数据形态；请自行准备有合法使用权的数据文件。

## 1. 知识目录

默认读取 `.env` 的 `KNOWLEDGE_DIR`（默认 `./data/knowledge`）。该目录可包含：

- `manifest.json`：数据集版本与文件计数；
- `policies.json`：校内/院校政策条目；
- `universities.json`：院校信息；
- `camps.json`：夏令营/预推免基础条目；
- `mentors.json`：导师公开信息（可在运营控制台补充/导入）；
- `curated_links.json`：评价或链接种子；
- `reviews/review_entries.json`：院校/导师评价条目（可选）。

文件缺失不会阻止后端启动；知识库会以空数据集运行，相关页面会显示空态。也可以不提供文件，直接在运营控制台维护或通过导入功能写入数据库。

## 2. 条目基本字段

知识条目通常包含：

```json
{
  "id": "policy_xxx",
  "title": "条目标题",
  "summary": "摘要",
  "credibility": "pending_verification",
  "applicable_year": 2026,
  "tags": ["示例"],
  "source": {"name": "来源名称", "url": "https://example.edu.cn/"}
}
```

实际字段以 `backend/app/knowledge/models.py` 的模型定义为准。`credibility` 枚举包括：`official_verified`、`historical_reference`、`pending_verification`、`ai_suggestion`、`missing_info`。

## 3. 导师与评价

- 导师记录可包含：姓名、学校、学院、职称/人才帽子、研究方向、公开主页、公开联系方式、摘要、来源与核验状态；
- 评价记录与导师按学校、姓名、学院等规则挂接，无法确认时不强行挂接；
- 人工编辑、隐藏、下架标记在内置数据刷新时优先保留。

## 4. 数据导入建议

1. 使用运营控制台的知识条目/导师评价/导师同步导入功能；
2. 或在测试环境用脚本生成 JSON 后，再复制到部署目录；
3. 导入前检查来源链接、适用年份、联系方式脱敏与数据许可；
4. 不要将包含个人信息或未授权抓取内容的文件提交到 Git。
