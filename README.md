# CWNU Community Profile

社区组织首页位于 [`profile/README.md`](profile/README.md)。

## 社区统计

点击主页的「组织成员」栏，可以打开[社区统计](profile/community-activity.md)，查看[提交日历和社区伙伴](profile/community-detail.svg)、仓库数据、对外贡献和个人编码记录。
[`CWNU Community Metrics`](.github/workflows/community-metrics.yml) 运行 [`scripts/community_metrics.py`](scripts/community_metrics.py)，使用同一次采集的数据生成统计图和文字明细，同时生成[桌面成员栏](profile/community-activity.svg)和[手机成员栏](profile/community-activity-small.svg)。

### 数据口径

- 提交总数统计当前公开、非 fork 仓库默认分支的全部历史，包含仓库迁入组织前的提交。日历只展示最近 182 天，按 UTC+8 分日。每个方格代表一天，颜色按当天提交数的对数分级。
- 收到评审的 PR 指至少有一次 review 的 PR。讨论评论包括 Issue 和 PR 会话中的评论。
- 对外贡献汇总公开成员近一年向其他组织公开仓库提交的代码和 PR，按两者之和列出前 8 个组织。GitHub 对每位成员、每种贡献类型最多返回 100 个仓库。
- 组织成员栏按 `scripts/member-avatars.json` 的顺序展示 13 个头像，桌面为一行，手机分两行显示 7 人和 6 人。文件只保存选定的头像图片，不包含账号、个人链接或访问令牌。头像只用于展示，贡献统计仍只查询公开成员。
- 关注者来自组织的实际关注者列表，统计页显示总数和前 12 个头像。
- 明细中的关注、收藏、订阅和组织成员关系使用公开成员的公开列表去重汇总。
- WakaTime 在文字明细中单列 Qiyuanqiii 近一年的个人编码时长、日均时长、语言、编辑器和操作系统，不归入社区总时长。

### 首次配置

1. 创建仅启用 `read:org` 权限的 Personal Access Token (classic)，用于读取组织统计。
2. 在仓库的 **Settings → Secrets and variables → Actions** 中添加 Repository Secret，名称为 `METRICS_TOKEN`。
3. 在 **Actions → CWNU Community Metrics → Run workflow** 中选择 `main` 并运行，成功后生成的 SVG 会自动提交到仓库。

接入 WakaTime：在 [WakaTime OAuth](https://wakatime.com/oauth) 获取有 `read_stats` 权限的个人令牌，添加为仓库 Secret `WAKATIME_TOKEN`。在编辑器安装 WakaTime 插件后开始积累数据；刚注册时可能没有编码记录。尚未接入或服务正在计算统计时，文字明细会显示相应状态。

新账号需要在 WakaTime 设置的“偏好”中保存时区，例如 `Asia/Hong_Kong` 或 `Asia/Shanghai`；缺少时区时，统计接口会返回 `User is missing a timezone`。

工作流每天北京时间 11:00 定时更新，也支持手动运行。定时任务可能延迟启动。
工作流会提交有变化的明细和图片，再把主页两张成员栏图片的链接指向该提交。成员头像不变时，提交日历和统计明细仍会独立更新。
令牌过期时更新同名 Secret，然后重新运行工作流。

统计令牌不需要 `repo` 写权限；生成图片使用工作流自带的 `GITHUB_TOKEN` 提交，权限在该任务内设为 `contents: write`。
