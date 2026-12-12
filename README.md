# CWNU Community Profile

社区组织首页位于 [`profile/README.md`](profile/README.md)。

## 社区统计

[`CWNU Community Metrics`](.github/workflows/community-metrics.yml) 运行
[`scripts/community_metrics.py`](scripts/community_metrics.py)，生成
[桌面版](profile/community-activity.svg)、[手机版](profile/community-activity-small.svg)和[文字明细](profile/community-activity.md)。三份文件共用同一份数据。点击组织主页「更多项目」里的「社区足迹」可以打开明细。

### 数据口径

- Activity 和 3D 日历统计当前公开、非 fork 仓库的默认分支；包含仓库迁入组织前的历史。日历展示最近 182 天，按 UTC+8 分日。
- PR 审阅数指至少收到一次 review 的 PR 数；Issue comments 包含 Issue 与 PR 会话评论。
- Notable contributions 汇总公开成员过去一年对其他组织的公开 Commit / PR 贡献。GitHub 对每位成员、每种贡献类型最多返回 100 个仓库。
- 组织成员栏按 `scripts/member-avatars.json` 中的顺序每行显示 7 人。文件仅保存选定的头像图片，不包含账号、个人链接或访问令牌。调整成员展示时使用相同格式的图片数据。头像只用于展示，贡献统计仍只查询公开成员。
- 关注者来自组织的实际关注者列表，显示总数和前 12 个头像。
- 主页的中文标签采用[悠哉字体 Yozai Regular](https://github.com/lxgw/yozai-font/releases/tag/v0.868)，与英文手写字搭配。`scripts/metrics-labels.svg` 保存统计图中的固定字样轮廓，数字和提交日历由脚本绘制，定时任务无需安装字体。
- 明细中的关注、收藏、订阅和组织成员关系使用公开成员的公开列表去重汇总。
- WakaTime 在文字明细中单列 Qiyuanqiii 近一年的个人编码时长、日均时长、语言、编辑器和操作系统，不归入社区总时长。

### 首次配置

1. 创建仅启用 `read:org` 权限的 Personal Access Token (classic)，用于读取组织统计。
2. 在仓库的 **Settings → Secrets and variables → Actions** 中添加 Repository Secret，名称为 `METRICS_TOKEN`。
3. 在 **Actions → CWNU Community Metrics → Run workflow** 中选择 `main` 并运行，成功后生成的 SVG 会自动提交到仓库。

接入 WakaTime：在 [WakaTime OAuth](https://wakatime.com/oauth) 获取有 `read_stats` 权限的个人令牌，添加为仓库 Secret `WAKATIME_TOKEN`。在编辑器安装 WakaTime 插件后开始积累数据；刚注册时可能没有编码记录。尚未接入或服务正在计算统计时，文字明细会显示相应状态。

新账号需要在 WakaTime 设置的“偏好”中保存时区，例如 `Asia/Hong_Kong` 或 `Asia/Shanghai`；缺少时区时，统计接口会返回 `User is missing a timezone`。

工作流每天北京时间 11:00 定时更新，也支持手动运行。定时任务可能延迟启动。
每次更新后，主页图片链接会指向生成图片的固定提交版本，避免缓存继续展示旧卡片。
令牌过期时更新同名 Secret，然后重新运行工作流。

统计令牌不需要 `repo` 写权限；生成图片使用工作流自带的 `GITHUB_TOKEN` 提交，权限在该任务内设为 `contents: write`。
