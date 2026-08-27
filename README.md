<div align="center">

<img src="assets/logo.png" alt="爱丽丝的 GIF 工具箱" width="168" />

# 爱丽丝的 GIF 工具箱

**AstrBot 的一站式图片 / 动图工作台 —— 52 条聊天指令 + Dashboard 可视化工具箱**

`GIF` · `APNG` · `WebP` · `PNG` · `JPEG` · `MP4`

![version](https://img.shields.io/badge/version-v3.0.0-6f7cff?style=flat-square)
![astrbot](https://img.shields.io/badge/AstrBot-%3E%3D4.16%2C%3C5-4aa8ff?style=flat-square)
![python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)
![license](https://img.shields.io/badge/license-AGPL--3.0--or--later-ff8f6b?style=flat-square)
![tests](https://img.shields.io/badge/tests-300%20passed-3ec78a?style=flat-square)

</div>

---

## 这是什么

把「发一张图 → 说一句话 → 拿到成品」这件事做到极致。

在聊天里发图，用中文指令调速、裁剪、加滤镜、拼图、转格式；需要精细控制时打开 AstrBot Dashboard 里的 **工具箱 WebUI**，像用图像编辑器一样串联多步处理、逐帧调时长、实时看效果。

<div align="center">
<img src="assets/cards/help_midnight.webp" alt="指令速查卡 · 午夜霓虹" width="760" />
</div>

## 亮点

| | |
| --- | --- |
| **52 条中文指令** | 7 个分类、139 个触发词，全部支持别名与 @人取头像 |
| **29 种滤镜** | 逐帧应用到动图，透明通道全程保留 |
| **可视化工具箱** | Dashboard 内置 7 个视图，支持最多 12 步处理链 |
| **6 套设计主题** | 速查卡与 WebUI 共用同一套设计令牌，深浅色齐备 |
| **全格式互转** | 动图 ↔ 静图 ↔ 精灵图 ↔ MP4 双向打通 |
| **安全默认值** | 内置 SSRF 防护、体积/帧数/超时三重限额 |
| **双语界面** | 内置 `zh-CN` / `en-US` 语言包，跟随 Dashboard 语言 |

## 安装

**方式一 · 插件市场**：在 AstrBot Dashboard 的插件市场搜索 `gif` 或 `工具箱` 安装。

**方式二 · 仓库地址**：在「安装插件」里填入

```
https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox
```

**方式三 · 手动**：

```bash
cd AstrBot/data/plugins
git clone https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox
pip install -r astrbot_plugin_gif_toolbox/requirements.txt
```

装好后重启或热重载插件，发送 `工具箱` 验证。

> **视频转动图 / 动图转视频** 需要可用的 ffmpeg。`requirements.txt` 里的 `imageio[ffmpeg]` 会自带一份，若容器内已有系统 ffmpeg 会优先使用。

## 快速开始

```
工具箱                    # 收到速查卡，所有指令一目了然
工具箱 主题 极光          # 换一套配色再看
```

三种给图方式，任选其一：

| 方式 | 怎么做 |
| --- | --- |
| **图文同发** | 发图片时把指令写在同一条消息里 |
| **引用回复** | 回复一张已有的图片 / 动图 / 视频，再发指令 |
| **@ 取头像** | 只 @ 某人并发指令，自动抓他的 QQ 头像（可用 `enable_at_avatar` 关闭） |

几个例子：

```
加速 3                    # 3 倍速
回旋                      # 正放接倒放，无缝往复
动图裁剪 16:9 上          # 按 16:9 裁，锚点靠上
配字 这就是命             # 底部加表情包字幕
故障 0.8                  # 赛博故障风
拼图 3x3 间距8            # 多张图拼九宫格
视频转动图 0-3秒 fps 15   # 截视频前 3 秒
```

## 工具箱 WebUI

安装后在 **AstrBot Dashboard → 插件 → 爱丽丝的 GIF 工具箱 → 页面** 打开。

> ⚠️ **安全提示**：WebUI **没有独立的鉴权层**，它完全依赖 AstrBot Dashboard 自身的登录态。任何能登录你的 Dashboard 的人都能使用工具箱的全部能力（包括按 URL 拉取远程素材）。请务必给 Dashboard 设置强密码，不要把它裸暴露在公网。不需要 WebUI 时把 `webui_enabled` 关掉即可，届时插件不会注册任何 Web 路由，聊天指令照常工作。

### 七个视图

| 视图 | 能做什么 |
| --- | --- |
| **工作台** `studio` | 拖拽 / 选择 / 粘贴 URL 导入素材；搜索 51 个操作，串成最多 12 步的处理链；实时预览与输出格式切换；`Ctrl` / `Cmd` + `Enter` 直接执行 |
| **素材库** `library` | 所有中间产物的缩略图墙，标注格式、尺寸、帧数、体积与来源；一键下载、复用或释放 |
| **帧时间轴** `timeline` | 逐帧勾选保留哪些帧，单独或批量改帧时长，做精细的节奏控制 |
| **拆分 · 合成** `batch` | 把一份素材分解成多份（拆帧 / 网格切图），或把多份合成一份（多图合动图 / 拼图） |
| **速查卡** `cards` | 6 套主题的速查卡实时渲染、放大查看与下载 |
| **指令速查** `commands` | 52 条指令的可搜索索引，含用法、别名与说明 |
| **关于** `about` | 版本、运行限额、依赖状态与素材库内存占用 |

### 需要知道的几件事

- 素材**只存在内存里**，不落盘。默认上限 192 MB / 3600 秒，超出后自动淘汰最旧的素材（可用 `webui_session_mb`、`webui_session_ttl_seconds` 调整）。
- 主题与当前视图会保存到插件的 KV 存储，下次打开自动恢复。
- `MP4` 素材不支持帧级操作，帧时间轴会自动把它过滤掉。

## 指令总览

#### ⏱ 节奏 — 控制动图的快慢、方向与循环

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `加速` | `加速 [倍率]` | 让动图变快，默认 2 倍 | 变快、gif加速 |
| `减速` | `减速 [倍率]` | 让动图变慢，默认 2 倍 | 变慢、gif减速 |
| `调速` | `调速 [倍率]` | 直接指定播放倍率 | 变速、倍速、gif调速 |
| `倒放` | `倒放` | 把帧顺序整体反转 | 反放、gif倒放、动图倒放 |
| `回旋` | `回旋` | 正放接倒放，做成无缝往复动图 | 往复、乒乓、boomerang |
| `抽帧` | `抽帧 [每N帧留1]` | 均匀丢帧，明显减小体积 | 减帧、跳帧 |
| `补帧` | `补帧 [倍数]` | 在相邻帧之间插入渐变过渡帧 | 插帧、加帧 |
| `定循环` | `定循环 [次数]` | 设置动图循环次数，0 为无限 | 循环次数、设置循环 |

#### ✂ 剪辑 — 裁剪、截取、瘦身与格式转换

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `动图裁剪` | `动图裁剪 16:9 \| 640x480 \| 上边距20 [位置]` | 按比例、尺寸或边距裁掉画面 | gif裁剪 |
| `动图截取` | `动图截取 前10帧 \| 后10帧 \| 5-20帧` | 掐头去尾或保留指定帧区间 | gif截取 |
| `动图信息` | `动图信息` | 查看尺寸、帧数、帧率、时长与体积 | gif信息、gif详情、图片信息 |
| `动图分解` | `动图分解 [编号或范围]` | 把动图拆成逐帧图片 | gif分解、拆帧 |
| `动图瘦身` | `动图瘦身 [目标MB]` | 在保画质前提下压到目标体积 | gif压缩、动图压缩 |
| `转格式` | `转格式 gif \| apng \| webp \| png \| jpg` | 在动图与静图格式之间互转 | 格式转换 |

#### ⟲ 变换 — 翻转、旋转、对称与缩放

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `反色` | `反色` | 颜色取反做成负片 | 负片 |
| `顺时针` | `顺时针` | 顺时针旋转 90 度 | 右转 |
| `逆时针` | `逆时针` | 逆时针旋转 90 度 | 左转 |
| `旋转` | `旋转 [角度]` | 按任意角度旋转并自动扩边 | 任意旋转 |
| `左右翻转` | `左右翻转` | 水平镜像 | 水平翻转 |
| `上下翻转` | `上下翻转` | 垂直镜像 | 垂直翻转 |
| `左对称` | `左对称` | 保留左半边镜像成整张 | — |
| `右对称` | `右对称` | 保留右半边镜像成整张 | — |
| `上对称` | `上对称` | 保留上半边镜像成整张 | — |
| `下对称` | `下对称` | 保留下半边镜像成整张 | — |
| `缩放` | `缩放 0.5 \| 320x240 \| 宽480` | 按倍数或目标尺寸重设大小 | 改尺寸、resize |

#### ✦ 滤镜 — 风格化、修饰与抠图

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `线稿` | `线稿` | 边缘检测转白底线稿 | 图片转线稿、描线 |
| `做旧` | `做旧 [次数]` | 模拟表情包反复转发的包浆效果 | 表情包做旧、包浆 |
| `黑白` | `黑白` | 转灰度并保留透明通道 | 灰度 |
| `怀旧` | `怀旧` | 褐调泛黄的复古滤镜 | 复古、泛黄 |
| `模糊` | `模糊 [强度]` | 高斯模糊，强度 0.5~20 | 高斯模糊 |
| `像素化` | `像素化 [块大小]` | 马赛克化，块大小 2~64 | 马赛克 |
| `锐化` | `锐化 [强度]` | 增强边缘细节，强度 0.1~5 | — |
| `调色` | `调色 亮度1.2 对比0.9 饱和1.5` | 微调亮度、对比度与饱和度 | 调整 |
| `故障` | `故障 [强度]` | RGB 错位与扫描线的赛博故障风 | glitch、信号故障 |
| `浮雕` | `浮雕` | 浮雕压花质感 | — |
| `描边` | `描边 [粗细] [颜色]` | 给画面加一圈纯色边框 | 加边框、画框 |
| `圆角` | `圆角 [半径]` | 把四角磨圆并透明化 | — |
| `裁圆` | `裁圆` | 裁成正圆头像，边缘透明 | 圆形、圆形裁剪 |
| `抠白` | `抠白 [容差]` | 把接近白色的背景变透明 | 去白底、白底透明 |

#### ✎ 文字与字符 — 加字、水印与 ASCII 字符画

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `配字` | `配字 文字内容 [位置]` | 加带描边的表情包字幕 | 加字、字幕、caption |
| `水印` | `水印 文字内容 [位置] [透明度]` | 打半透明水印 | 打水印 |
| `字符画` | `字符画 [宽度]` | 转成 ASCII 字符画图片 | charpic、ascii、文字画 |
| `字符文本` | `字符文本 [宽度]` | 直接输出可复制的字符画文本 | ascii文本、字符画文本 |

#### ▦ 合成 — 多图、精灵图、拼图与视频互转

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `转动图` | `转动图 [每帧时长]` | 把静图包装成真正的动图 | 图片转gif、单图转gif |
| `精灵图` | `精灵图 [行x列] [时长] [边距]` | 把序列图/雪碧图切开合成动图 | 合成1gif、合成2gif、序列图合成 |
| `多图合成` | `多图合成 [每帧时长]` | 把多张图按顺序合成一张动图 | 多图合成gif、图片合成gif |
| `拼图` | `拼图 [横\|竖\|行x列] [间距]` | 把多张图拼成一张长图或网格 | 拼接、长图 |
| `切图` | `切图 [行x列] [边距]` | 按网格切成多张小图 | 裁剪、网格切图、九宫格 |
| `导出精灵图` | `导出精灵图 [列数]` | 把动图逐帧铺成一张雪碧图 | 雪碧图、帧序列图 |
| `视频转动图` | `视频转动图 [0-3秒] [fps 12] [缩放0.6]` | 截取一段视频转成动图 | 视频转gif |
| `动图转视频` | `动图转视频` | 把动图转成 MP4 便于分享 | gif转mp4、动图转mp4 |

#### ✧ 工具箱 — 速查卡片与主题

| 指令 | 用法 | 说明 | 别名 |
| --- | --- | --- | --- |
| `工具箱` | `工具箱 [主题 名称]` | 显示这张速查卡片 | gif工具箱、工具箱帮助、gif工具箱帮助、gif速查、动图速查、爱丽丝的GIF工具箱帮助 |

## 滤镜清单

所有滤镜都能直接作用于动图（逐帧处理），也能作用于静图。「静态输出」是输入为静图时的默认落地格式。

| key | 名称 | 静态输出 | 保留透明 |
| --- | --- | --- | --- |
| `grayscale` | 黑白 | JPEG | 是 |
| `sepia` | 怀旧 | JPEG | 是 |
| `blur` | 模糊 | PNG | 是 |
| `pixelate` | 像素化 | PNG | 是 |
| `sharpen` | 锐化 | PNG | 是 |
| `adjust` | 调色 | PNG | 是 |
| `emboss` | 浮雕 | JPEG | 是 |
| `posterize` | 色阶 | PNG | 是 |
| `line_art` | 线稿 | JPEG | 是 |
| `vignette` | 暗角 | PNG | 是 |
| `glitch` | 故障 | PNG | 是 |
| `scanline` | 扫描线 | PNG | 是 |
| `invert` | 反色 | PNG | 是 |
| `flip_h` | 左右翻转 | PNG | 是 |
| `flip_v` | 上下翻转 | PNG | 是 |
| `rotate_cw` | 顺时针 | PNG | 是 |
| `rotate_ccw` | 逆时针 | PNG | 是 |
| `rotate` | 旋转 | PNG | 是 |
| `mirror_left` | 左对称 | PNG | 是 |
| `mirror_right` | 右对称 | PNG | 是 |
| `mirror_top` | 上对称 | PNG | 是 |
| `mirror_bottom` | 下对称 | PNG | 是 |
| `scale` | 缩放 | PNG | 是 |
| `border` | 描边 | PNG | 是 |
| `rounded` | 圆角 | PNG | 是 |
| `circle` | 裁圆 | PNG | 是 |
| `dewhite` | 抠白 | PNG | 是 |
| `caption` | 配字 | PNG | 是 |
| `watermark` | 水印 | PNG | 是 |

## 参数写法约定

插件的参数解析是「宽容优先」的，尽量按你顺口的方式写就行。

| 类型 | 支持的写法 |
| --- | --- |
| **倍率 / 数值** | `2`、`2倍`、`x2`、`0.5` |
| **尺寸** | `640x480`、`宽480`、`高720` |
| **比例** | `16:9`、`1:1`、`4比3` |
| **边距** | `边距8`（四边同值）、`左20 右20 上10 下10` |
| **网格** | `3x3`、`3行4列`、`横`、`竖` |
| **位置** | `上` / `下` / `中` / `左上` / `右下` / `平铺` |
| **帧选择** | `1,3,5-7`、`前10帧`、`后10帧`、`5-20帧`、`全部`、`奇数`、`偶数` |
| **颜色** | `#ff8800`、`#ff880080`、`红`、`白`、`透明` |
| **格式** | `gif` / `动图`、`apng`、`webp`、`png` / `图片`、`jpg` |
| **字符集** | `标准`、`精细` / `细腻`、`方块` / `色块`、`简约` / `极简`，也可直接给一串自定义字符 |
| **指令前缀** | `/` `!` `#` `.` `。` 都能识别，不加也行 |

## 主题

速查卡与 WebUI 共用同一套设计令牌（39 个 CSS 变量），改一处两边同步。

| key | 名称 | 风格 |
| --- | --- | --- |
| `midnight` | 午夜霓虹 | 深色 · 霓虹渐层 · 默认 |
| `aurora` | 极光 | 深色 · 毛玻璃 · 大圆角 |
| `blueprint` | 蓝图 | 深色 · 工程网格 · 全等宽字体 |
| `sakura` | 樱绯 | 浅色 · 衬线标题 · 柔粉 |
| `paper` | 素笺 | 浅色 · 纸感 · 小圆角 |
| `sunset` | 落日 | 深色 · 暖橙渐层 |

<div align="center">
<img src="assets/cards/help_aurora.webp" alt="极光" width="300" />
<img src="assets/cards/help_blueprint.webp" alt="蓝图" width="300" />
<img src="assets/cards/help_sakura.webp" alt="樱绯" width="300" />
<img src="assets/cards/help_paper.webp" alt="素笺" width="300" />
<img src="assets/cards/help_sunset.webp" alt="落日" width="300" />
</div>

聊天里用 `工具箱 主题 极光` 临时切换，或在配置里改 `card_theme` / `webui_theme` 设为默认。

## 配置

在 Dashboard 的插件配置面板里改，共 29 项。

| 配置项 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `max_input_mb` | float | `30` | 单张输入素材的体积上限（MB）；超过这个体积的图片/动图会被直接拒绝，避免拖垮 Bot。 |
| `max_output_mb` | float | `10` | 输出结果的体积上限（MB）；生成结果超过此值时会自动降采样、减帧或降色重试。 |
| `timeout_seconds` | int | `60` | 单次处理超时（秒）；超时后会回复提示并放弃本次任务，防止长时间占用。 |
| `max_side` | int | `1280` | 画面最长边上限（像素）；输入会先等比缩放到这个尺寸内再处理。 |
| `max_frames` | int | `160` | 动图帧数上限；超长动图会被截断，数值越大越吃内存。 |
| `gif_max_colors` | int | `256` | GIF 调色板颜色数；8~256，越小体积越省、色带越明显。 |
| `max_forward_parts` | int | `40` | 合并转发最多携带的图片数；用于「动图分解」「切图」等一次产出多张图的指令。 |
| `max_multi_images` | int | `20` | 多图指令最多接收的图片数；用于「多图合成」「拼图」。 |
| `default_speed_factor` | float | `2` | 「加速 / 减速」默认倍率；不带参数时使用的倍率。 |
| `default_grid_rows` | int | `6` | 「切图」默认行数 |
| `default_grid_columns` | int | `6` | 「切图」默认列数 |
| `default_frame_duration_ms` | int | `100` | 合成动图的默认单帧时长（毫秒）；100ms ≈ 10FPS。 |
| `default_gif_frames` | int | `3` | 「转动图」单图生成的默认帧数 |
| `video_max_duration_seconds` | float | `8` | 「视频转动图」最长截取时长（秒）；越长越容易超出体积上限。 |
| `video_default_fps` | int | `12` | 「视频转动图」默认帧率 |
| `video_default_scale` | float | `0.6` | 「视频转动图」默认缩放比例；0.1~1.0，相对原视频尺寸。 |
| `animation_output_format` | string | `gif` | 动图默认输出容器；静态图输入合成动图时使用；已有动图会沿用原容器。 |
| `speed_allow_frame_drop` | bool | `true` | 极端加速时允许丢帧；关闭后高倍加速可能因单帧时长下限而失真。 |
| `enable_at_avatar` | bool | `true` | 允许 @某人 时取其头像作为素材；没有附带图片且 @ 了某人时，自动拉取该用户头像。 |
| `age_default_times` | int | `10` | 「做旧」默认包浆次数；次数越多越糊、越有年代感。 |
| `char_art_default_width` | int | `80` | 「字符画」默认列数；20~200，越大越精细也越慢。 |
| `char_art_font_path` | string | `` | 字符画 / 卡片使用的等宽字体路径；留空则自动挑选系统里的等宽 CJK 字体。 |
| `card_theme` | string | `midnight` | 速查卡默认主题 |
| `card_renderer` | string | `auto` | 速查卡渲染方式；auto=预渲染图→浏览器→本地绘制→纯文本 依次兜底；text 表示只发文字。 |
| `allow_private_network` | bool | `false` | 允许下载内网 / 本机地址的素材；默认关闭以防 SSRF，只有在受信内网自建图床时才建议开启。 |
| `webui_enabled` | bool | `true` | 启用 Dashboard 工具箱 WebUI；关闭后不再注册任何 Web 路由，聊天指令不受影响。 |
| `webui_theme` | string | `midnight` | WebUI 默认主题 |
| `webui_session_mb` | float | `192` | WebUI 素材库内存上限（MB）；素材只存在内存里，超出上限时自动淘汰最旧的素材。 |
| `webui_session_ttl_seconds` | int | `3600` | WebUI 素材保留时长（秒）；超时未使用的素材会被自动清理。 |

### 运行限额（默认值）

| 项 | 值 |
| --- | --- |
| 单张输入上限 | 30 MB |
| 输出上限 | 10 MB |
| 最长边 | 1280 px |
| 最大帧数 | 160 |
| 处理超时 | 60 s |
| 合并转发图片数 | 40 |
| 多图指令图片数 | 20 |
| WebUI 处理链步数 | 12 |
| WebUI 合成素材数 | 24 |
| WebUI 素材库 | 192 MB / 3600 s |

## 常见问题

**发了图但没反应？**
确认指令和图片在同一条消息里，或先回复那张图再发指令。也检查一下是否有别的插件抢先处理了同名指令 —— 本插件所有指令都是 `priority=10`，命中后会停止事件传播。

**提示体积超限？**
调大 `max_input_mb` / `max_output_mb`，或先用 `动图瘦身`、`抽帧`、`缩放` 减负。

**加速后动图变卡？**
GIF 单帧时长有 10ms 下限，高倍加速只能靠丢帧。保持 `speed_allow_frame_drop` 开启即可。

**字符画 / 卡片是豆腐块？**
容器里缺中文等宽字体。装一个（如 `fonts-noto-cjk`），或把字体文件路径填到 `char_art_font_path`。

**从自建内网图床拉图失败？**
默认拒绝内网地址以防 SSRF。确认来源可信后再打开 `allow_private_network`。

**视频相关指令报错？**
说明 ffmpeg 不可用。重装 `imageio[ffmpeg]` 或在容器里装系统 ffmpeg。

## 开发

```bash
ruff check astrbot_plugin_gif_toolbox
python -m pytest astrbot_plugin_gif_toolbox/tests -q

# 改了主题后重新生成 CSS 与速查卡
python astrbot_plugin_gif_toolbox/scripts/build_theme_css.py
python astrbot_plugin_gif_toolbox/scripts/render_cards.py
```

### 项目结构

```
main.py              指令入口与编排（52 个 handler，统一走 _run 驱动）
catalog.py           指令清单（单一事实来源，指令表/速查卡/WebUI 共用）
settings.py          配置解析（29 项 → RuntimeSettings）
parsing.py           中文参数解析（倍率、尺寸、边距、帧选择、颜色…）
sources.py           素材提取与下载（消息链下钻、SSRF 防护）
media_ops.py         基础动图操作（变速、裁剪、编解码、视频互转）
media_effects.py     29 种滤镜 + 帧级操作（回旋、抽帧、补帧、瘦身…）
char_art.py          ASCII 字符画（图片与文本两种输出）
cards/               速查卡渲染（themes / template / raster）
webapi.py            WebUI 后端（15 条路由、51 个操作、内存素材库）
pages/toolbox/       WebUI 前端（原生 JS，7 个视图）
tests/               9 个测试模块、300 项测试
```

## v3.0.0 有什么变化

这是一次彻底重写，不是补丁。

- **修掉 29 个 bug**：指令重名、`stop_event` 调用不一致、`_conf_schema.json` 键名与代码不匹配、`动图瘦身` 反而变大、缺失 SSRF 防护、参数解析吃掉合法输入、卡片渲染层叠遮挡……完整清单见 `CHANGELOG.md`。
- **架构拆分**：原来 3000+ 行的单文件 `main.py` 拆成 13 个模块，`main.py` 只保留入口与编排。
- **卡片系统重做**：不是换色，是从版式、栅格、字体到光影的完整重设计，6 套主题各有独立的设计语言。
- **新增 WebUI**：7 视图的可视化工具箱，15 条后端路由。
- **新增插件 Logo**。
- **补齐 char_draw 的能力**：ASCII 字符画（图片 + 可复制文本、4 套字符集、彩色模式）。
- **新增能力**：回旋、抽帧、补帧、定循环、动图瘦身、转格式、导出精灵图、动图转视频、拼图、调色、故障、浮雕、描边、圆角、裁圆、抠白、水印……
- **安全加固**：URL 白名单校验 + DNS rebinding 拦截，`asyncio.wait_for` 超时保护，输入/输出/帧数三重限额。
- **双语 i18n**：`zh-CN` / `en-US` 语言包。
- **测试**：9 个模块、300 项测试（含数百条 subTest 断言），`ruff` 零告警。
- **指令文案全部重写**：所有触发词、用法提示与错误反馈都改成说人话。

## 致谢与许可

本插件 fork 自 [@shskjw](https://github.com/shskjw) 的 [astrbot_plugin_gifcaijian](https://github.com/shskjw/astrbot_plugin_gifcaijian)，感谢原作者。字符画能力参考了 [@kamicry](https://github.com/kamicry) 的 [astrbot_plugin_char_draw](https://github.com/kamicry/astrbot_plugin_char_draw)。

许可证 **AGPL-3.0-or-later**，与上游保持一致。详见 [LICENSE](LICENSE)。

<div align="center">
<sub>Made with ♥ for AstrBot · <a href="https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox">Whereis-Alice/astrbot_plugin_gif_toolbox</a></sub>
</div>
