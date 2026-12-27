# 组织首页图形

首屏参考 [SCSWiki](https://scswiki.com/) 的首页。克莱因瓶取自 [粒子曲面的投影](https://github.com/CWNU-Open-Source-Community/SCSWiki/blob/1e314c69e275bc33d737c7ba0960487a5c577c74/docs/.vitepress/theme/home/klein.ts)，书本沿用 [Wiki 的线性图标](https://github.com/CWNU-Open-Source-Community/SCSWiki/blob/1e314c69e275bc33d737c7ba0960487a5c577c74/docs/.vitepress/theme/home/HomeIcons.vue)。两者适用 [SCSWiki 的 MIT 许可](./LICENSE-SCSWiki.txt)。

- `hello*.svg` 分别为宽屏、平板和手机排版。瓶身使用固定视角，光点沿三维曲面的投影轨迹循环移动。文件名以 `-still.svg` 结尾的是减少动态效果时使用的静态图。
- 项目图标、项目名称和参与入口分开链接。首页中的相邻链接之间保留紧凑的 HTML 排版，避免空白字符在整行宽度之外占位。
- 标题采用 Inter，中文采用思源黑体系列的 Noto Sans SC。固定字样转为 SVG 轮廓，浏览者无须安装字体。修改项目时同步更新[首页](../README.md)内的替代文本和[文字版](../TEXT.md)。
- 成员栏由[统计脚本](../../scripts/community_metrics.py)生成，统计口径见[仓库说明](../../README.md)。
