# liijjj.github.io

个人静态站点，内容和数据都由 GitHub Actions 更新，托管在 GitHub Pages 上。

- 站点首页：<https://liijjj.github.io/>
- 天气页：<https://liijjj.github.io/monitor/weather/quzhou/>
- 可转债页：<https://liijjj.github.io/monitor/finance/cn/kzz/>

## 页面

| 页面 | 更新方式 | 数据来源 |
| --- | --- | --- |
| 衢州天气 | 每小时第 7 分钟 | 和风天气（实况、24 小时预报、分钟级降水、预警）+ WAQI（空气质量） |
| 可转债 | 页面直接 iframe 嵌入 | 东方财富；每天 07:33 有申购时随早间提醒推送钉钉 |
| 阮一峰博客 | 每周一 03:17 抓取一次索引 | 阮一峰博客（只存标题、日期、原文链接） |

天气页会显示**真实的数据时间**：超过 90 分钟标黄、超过 270 分钟标红，不会假装数据是新的。

每天北京时间 07:33 和 15:33 各检查一次：07:33 检查当天可转债申购（有新债）、
节前馒头提醒（放假前 2 天）和衢州 AQI；15:33 只复查 AQI。衢州 AQI（WAQI 的
`data.aqi`，与天气页显示一致）严格大于 120 才提醒。

当天已经成功推送过含 AQI 的消息后，后面的检查不再推 AQI（只推了「有新债」或
「馒头」不算）；馒头提醒每天也最多一次。是否已推送记录在 `state` 分支的
`morning.json` 里（如 `{"aqi_pushed_date":"2026-12-30","mantou_pushed_date":"2026-12-30"}`）。

标题以 `MMDD周X` 开头，按「1 新债、2 节日、3 空气」排；标题里「债」用 💰、
「馒头」用 🍞，正文保持文字；标题不带关键词 `U`。正文每个项目各占一行、顺序相同、
每行带检查时间，`U` 固定在最后一行行末。三项都有时：

```
标题：1230周三有💰、元旦🍞、衢气🔴152
正文：261230周三07:33有新债
     261230周三07:33元旦馒头，270101周五-270103周日休息
     261230周三07:34衢州aqi🔴152U
```

只有馒头时标题为 `1230周三元旦🍞`，正文为
`261230周三07:33元旦馒头，270101周五-270103周日休息U`。
有调休补班时在休息区间后加一段（多个补班日用顿号连接），例如 2027 春节：

```
标题：0203周三春节🍞
正文：270203周三07:33春节馒头，270205周五-270213周六休息，270131周日、270214周日补班U
```

馒头提醒的数据来自 [NateScarlet/holiday-cn](https://github.com/NateScarlet/holiday-cn)
（每天自动抓国务院公告，主地址失败时换 jsDelivr）。连续合并的假期只提醒一次，
节日名取第一个并去掉“节”字（如 `国庆节、中秋节` 写作 `国庆`）；补班不单独提醒。
只有 AQI 时标题为 `1230周三衢气🔴152`，正文为 `261230周三07:34衢州aqi🔴152U`；
只有新债时标题为 `1230周三有💰`，正文为 `261230周三07:33有新债U`。
不满足条件就不推送；某一项抓取失败时其他项照常推送，任务在 Actions 里标红。
标题里的颜色 emoji 与天气页 AQI 等级色一致：优 🟢、良 🟡、轻度污染 🟠、
中度污染 🔴、重度污染 🟣、严重污染 🟤。

## 目录结构

```
build.py                    生成首页与 404（读 sites.json）
sites.json                  页面清单：标题、描述、分类、更新频率
assets/
  site.css                  全站共享样式（浅色/深色）
  home.js                   首页链接后面的实况 / 新债信息
  weather.css weather.js    天气页
  blog.css                  阮一峰博客索引页
  icon.jpg                  站点图标
monitor/weather/quzhou/     天气页 + 抓取脚本 + requirements.txt
monitor/finance/cn/kzz/     可转债页（iframe）
monitor/morning/            提醒脚本（新债 + 馒头 + 衢州 AQI → 钉钉）
monitor/blog/               博客索引页 + 抓取脚本 + posts.json
index.html 404.html         由 build.py 生成，不要手改
.github/workflows/
  fetch_weather.yml         每小时抓数据 → 推送到 data 分支
  build-pages.yml           push 后重新生成首页
  blog-index.yml            每周一更新博客索引
  alerts.yml                每天 07:33（新债 + 馒头 + AQI）与 15:33（只查 AQI）→ 钉钉
```

## 数据放在哪

天气 JSON **不写入 main**，而是写在一个只有单个提交的 `data` 分支：

```
weather/quzhou/weather_24h.json   24 小时预报
weather/quzhou/weather_now.json   实况
weather/quzhou/weather_minutely.json
weather/quzhou/aqi_waqi.json       空气质量（WAQI / aqicn.org）
weather/quzhou/weather_alert.json
weather/quzhou/meta.json          本次抓取时间、各接口成功/失败
```

页面通过 `https://raw.githubusercontent.com/liijjj/liijjj.github.io/data/...` 读取，
所以每次更新不会产生提交、也不会触发 Pages 重新构建。`data` 分支每次运行都被
`--amend` + 强制推送覆盖，历史永远只有一个提交。

天气页的更新时间直接取 `weather_24h.json` 里的 `updateTime`，也就是数据本身的时间，
抓取失败时不会假装更新过。`meta.json` 只用来排错。

可转债页面目前直接 iframe 嵌入东方财富的「新股申购 - 可转债」页面，
所以永远是最新的。每天 07:33 和 15:33 的提醒由 `monitor/morning/update.py` 负责，
只有 AQI > 120 或（07:33 那次）当天有可转债申购时才推送钉钉。

`state` 分支只存一个 `morning.json`，记录当天是否已经推送过 AQI 和馒头提醒；
和 `data` 分支一样，每次 `--amend` + 强制推送覆盖，历史永远只有一个提交。

## 新增一个页面

1. 新建目录 `monitor/<分类>/<名称>/index.html`，可以直接引用 `/assets/site.css`。
2. 在 `sites.json` 的 `pages` 里加一条 `path` 和 `title`：

```json
{
  "path": "monitor/weather/quzhou/",
  "title": "衢州天气"
}
```

3. push 到 main，`build-pages.yml` 会自动重新生成首页的链接列表。

如果新页面需要定时抓数据，复制 `fetch_weather.yml` 改一下脚本名和输出目录即可；
抓取脚本请把数据写到 `$RUNNER_TEMP` 再发布到 `data` 分支，不要提交到 main。

## 本地预览

```powershell
python build.py
python -m http.server 8000
```

天气页默认从 `data` 分支读取线上数据。要离线调试，把 JSON 放到
`monitor/weather/quzhou/output/`（该目录已在 .gitignore 中），然后打开
`/monitor/weather/quzhou/?data=./output/` 即可改用本地数据。

## Secrets

仓库 Settings → Secrets and variables → Actions：

| 名称 | 用途 |
| --- | --- |
| `QWEATHER_KEY` | 和风天气 API Key |
| `QWEATHER_DOMAIN` | 和风天气的 API 域名 |
| `AQICN_TOKEN` | WAQI / aqicn.org 的 API token（天气页与早间 AQI 提醒共用；未配置时用页面里那个公开 token） |
| `DINGTALK_WEBHOOK` | 提醒（AQI + 可转债申购）的钉钉机器人地址，消息关键词 `U` |

空气质量的全部内容（AQI、污染物分指数、未来三天预报、地图瓦片）都来自 WAQI，
采用美国 EPA 口径。地图瓦片 token 是公开的，写在 `assets/weather.js` 里（瓦片服务要求把 token 放在 URL 中）。

## 技术说明

- 纯静态页面，没有构建工具、没有框架。
- CSS 只保留颜色、网格布局、图表/地图的必要尺寸和板块的 1px 边框；不设置字号、行高、字重、字距、字体、margin/padding、gap、圆角、阴影，排版交给浏览器原生样式。
- 首页是标题 + 带序号的链接列表，链接后面会自动补上当前天气和新债日历，内容铺满整个宽度。
- 阮一峰博客页只存标题、日期和原文链接，正文一律跳回原站；索引每周一自动刷新。
- 配色使用 GitHub Primer 的浅色 / 深色变量。
- Chart.js 4.5.0、Leaflet 1.9.4 走 cdnjs，锁定版本并带 SRI 校验。
- `.nojekyll` 让 GitHub Pages 跳过 Jekyll 处理。
- 首页和 404 由 `build.py` 生成，提交回 main。
