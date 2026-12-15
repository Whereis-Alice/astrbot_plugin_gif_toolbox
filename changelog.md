# 更新日志

## v3.5.0 - 2026-12-15

- 插件配置分为七组，首次打开仅展开常用设置，压缩、网页工作台和视频引擎的开关会控制相关选项的显示。
- 保留原有默认值和选项。更新时先备份旧配置，再将已有设置迁移到分组中。
- 补齐中英文配置说明、可选范围和下拉选项，纠正精灵图行列数、字体和素材保留时间的说明。
- 精简首页，将指令表、工作台用法、插件设置、视频画质与常见问题整理到独立文档。

## v3.4.3 - 2026-09-23

- 视频转 GIF 改为两遍 FFmpeg 全局调色板，默认均衡网点抖动，不再用 RGBA 快速八叉树逐帧量化视频。
- 修复缩放参数被忽略、非整数抽帧导致播放变慢、帧数上限提前截断视频的问题；完成提示报告实际尺寸、帧数、播放时长与体积。
- 新增动图自动压缩开关、期望体积、最低尺寸比例、最低色数与视频 GIF 抖动方式配置；优先保留颜色，不再为体积自动丢帧。
- 视频 GIF 原生路径不在 Python 堆中保存整段视频；回退路径在收集帧前按像素预算缩小，并校正时间轴。
- 修复 Pillow APNG 编码时一次性帧迭代器被耗尽、只输出首帧的问题；补全 WebP 帧时长读取。
- FFmpeg 排队也受超时限制，获得并发槽后重新计算剩余时间。

## v3.4.2 - 2026-09-05

v3.4.0 把「挑字体」变成了一个真正的参数，代价是字体缓存成了插件里最大的常驻内存来源。这一版把它按住，
并顺手让字体清单不必每次重启都重扫一遍。

### 优化

- **已打开的字体按文件计数，而不是按「文件 + 字号」**。`_load_cached()` 原本是
    `@functools.lru_cache(maxsize=64)`，键为 `(path, size)`。Pillow 的 `FreeTypeFont` 持有整份打开的字体
    文件（一个 CJK 字体几 MB 到几十 MB，画过字之后 FreeType 还会带一份字形缓存），所以这个上限的真实含义是
    「最多留 64 份打开的字体文件」——在 WebUI 里把字体下拉框翻一遍就能钉住数百 MB 直到重启。
    现在是两级 LRU：外层按路径（`MAX_CACHED_FACES` 6），内层按字号（`MAX_CACHED_SIZES_PER_FACE` 16），
    用 `threading.Lock` 只保护结构，真正的 `truetype()` 调用放在锁外，一次 18 MB 的慢打开不会卡住其他渲染
    线程（并发重复打开无害，两份都有效，输的那份丢掉）。解析失败的路径记在单独的 `_face_failures`
    （上限 `MAX_CACHED_FONT_FAILURES` 64，与字号无关所以按路径记），一个装满垃圾文件的目录不会挤掉可用字体。
    新增 `clear_loaded_fonts()` 与 `loaded_font_stats()`。
    实测（Windows / Python 3.12 / `psutil` private bytes，同一段渲染用 64 个不同中文字体给「测试文字abc」
    配字）：上限 64 时常驻 **+444.6 MB**，上限 6 时 **+49.9 MB**；再调 `clear_loaded_fonts()` 能吐回约
    39 MB（剩下的是分配器残留）。同一个字体连开 80 个字号仍然只占 1 份文件、保留 16 个字号，不再增长。
- **字体探测结果落盘缓存**。`_probe_font()` 拆成「`lru_cache` 包装 + `_probe_font_file()` 实打开」，记录以
    `{size, mtime_ns, family, style, cjk}` 写进 `<字体缓存目录>/.probe-cache.json`（带 `version` 字段，
    先写 `.tmp` 再 `replace()`，写不进去时静默跳过）。校验只认 `size + mtime_ns`，字体被替换会重新探测；
    `font_inventory()` 收尾时删掉本次没扫到的路径，缓存文件不会无限增长；文件名带 `.` 前缀，不会被当成字体
    列进清单。实测 400 条清单：冷扫 **1926 ms → 回放 136 ms**，`(family, style, cjk)` 结果逐条一致。
- **字体预热只在挂载了 WebUI 时才跑，并延后 8 秒**（`FONT_WARM_DELAY_SECONDS`）。整张清单只服务 WebUI 的
    字体下拉框，聊天指令走 `resolve_font_spec()` 按路径 / 直链解析、从不扫描。清单本身只占约 0.81 MB，
    所以这一条省的是启动时的 CPU 与磁盘 IO，不是内存。

### 说明

- 没有改成完全懒加载：`webapi.py` 的 `_offload()` 让每个 WebUI 请求都过 `render_gate`
    （`DEFAULT_MAX_CONCURRENCY` 1，60 秒 deadline 从排队那一刻开始计），首屏临时插一次约 2 秒的扫描会直接
    占用该请求的超时预算，所以保留后台预热。

### 测试

- `tests/test_fonts.py` +15：文件级上限、淘汰最冷的文件、同一字体多字号只占一份、同 `(path, size)` 返回
    同一个对象、坏文件不挤掉好字体、失败记录有上限、`clear_loaded_fonts()` 释放全部；探测缓存命中即短路、
    mtime 变化会重新探测、写盘后能跨进程回放、损坏与旧格式的缓存文件被忽略、缓存文件不出现在清单里、
    只读目录不报错、全量扫描会清掉消失的字体。
- `tests/test_main.py` +5：预热确实挂在 `_registered_routes` 之下（AST 断言）、延迟常量存在且被 `sleep`
    使用、延迟期间被取消不会触发扫描、延迟结束后扫描一次、扫描抛错被吞掉。

全量 452 条测试通过。
## v3.4.1 - 2026-09-05

修一个 v3.4.0 字体直链的现实问题：图床通常会保留上传时的原文件名，所以一条能在浏览器里打开的
链接，交给插件反而下不动。

### 修复

- **带中文（或空格）的字体直链现在能正常下载**。`http.client` 拼请求行时用的是
    `str.encode("ascii")`，路径里只要有一个非 ASCII 字符，`UnicodeEncodeError` 就会在数据包发出去
    之前先抛出来，日志里看到的是
    `字体下载失败：'ascii' codec can't encode characters in position 24-26`。
    `download_font()` 现在先过一层 `_normalise_font_url()`：路径与查询串按 UTF-8 百分号编码
    （`safe="%/:@?=&+$,;!*()[]~'"`，`%` 在白名单里所以已编码的链接不会被二次编码），非 ASCII 域名
    走 IDNA（`例え.テスト` → `xn--r8jz45g.xn--zckzah`），fragment 直接丢掉（它本来也到不了服务端）。
    纯 ASCII 链接归一化后**字节不变**，所以 sha256 缓存键不动，已经下好的字体不会重下一遍。
    归一化排在 SSRF 校验之前，保证「校验的主机」就是「实际连接的主机」。
    后缀改从解码后的路径读，`…/字体%2Eotf` 现在能正确落成 `.otf`。
- **同一条坏链接不再每条消息都卡一次超时**。`_text_font_hint()` 会记住刚失败的 spec，
    `FONT_HINT_RETRY_SECONDS`（300 秒）内直接回落到自动挑选，不再发起网络请求，
    WARN 也只打一次。记的是 spec 字符串本身，所以把配置改成另一个值会立刻重试，不用等窗口过期；
    窗口过期后也会再试一次，临时抽风的图床能自己恢复。WebUI 那条路径不受影响 —— 用户点「保存」
    时就该马上看到结果。

### 测试

- `tests/test_fonts.py` +7：中文路径在请求行里是百分号编码且全 ASCII、纯 ASCII 链接归一化前后
    完全一致（缓存键稳定）、空格编码、fragment 丢弃、IDNA 域名、`%2E` 后缀、畸形链接报
    `FontResolveError`、编码不会绕过内网防护。
- `tests/test_main.py` +4：失败记忆一次、窗口过期后重试、换 spec 立刻重试、成功后清除记忆。
- 另用一个本地 HTTP 服务器做过在线验证，确认服务端收到的请求行是
    `/file/1788596209025_%E8%90%9D%E8%8E%89%E4%BD%93-DDC.yolan_%E5%B8%B8%E8%A7%84.ttf`。

全量 432 条测试通过。
## v3.4.0 - 2026-09-05

配字与水印可以自己挑字体了。此前 `resolve_text_font()` 的行为是固定的：按 `SANS_CANDIDATES` →
`BOLD_CANDIDATES` 顺序扫一遍宿主机，第一个带中文字形的就用，调用方没有任何插手余地，用户也无从
知道最终用的是哪个。这次把「字体」变成一个真正的参数，并在 WebUI 里给它配了一张可挑选的清单。

### 新增

- **`fonts.py` 增加清单与解析层**（325 → 747 行）。`FontEntry`（`path/family/style/source/cjk`，
    `.label` 会剔掉 `Regular`/`Book` 之类的噪声字重）、`font_inventory(refresh=)`、`font_choices()`、
    `find_font()`、`resolve_font_spec()`。来源按 `bundled → downloaded → astrbot → curated → system`
    五档聚合并去重；`system` 档扫 11 个常见字体根目录（`C:/Windows/Fonts`、`/usr/share/fonts`、
    `~/.local/share/fonts`、相对路径 `data/fonts` …），带中文的排前面。
    上限 `MAX_LISTED_FONTS` 400 / `MAX_SCAN_PER_DIR` 400 / `MAX_SYSTEM_FONTS` 600，装了几千个字体的
    机器不会把扫描或 `meta` 载荷撑爆。
- **字体直链**。`resolve_font_spec()` 认出 http(s) 就交给 `download_font()`：SSRF 防护走
    `_assert_public_font_url()`（仅 http(s)，解析出的每个地址都过 `_blocked_address()`，默认拒绝
    loopback / 私有段 / link-local，受 `allow_private_network` 控制），`MAX_FONT_BYTES` 32 MiB 硬上限，
    落盘前用 Pillow 试开一次，不是字体就删掉临时文件并报错。缓存键是 URL 的 sha256 前 16 位 + 后缀
    （URL 没后缀时按 `.ttf`），写 `.part` 再 `replace()`，同一直链只下载一次。
- **WebUI 字体下拉框**。`caption` / `watermark` 各多一个 `ParamSpec("font", kind="font")`；
    前端 `fontOptions()` 按 `groups[]` 分 `<optgroup>`，非中文字体后缀 ` · 无中文`，`title` 是完整路径，
    末项「自定义」展开一个文本框，可填本地路径、系统字体名或直链。
    `pickFont()` 只写同级隐藏 input、**不触发重绘** —— 与 v3.3.1 同一个教训：重建节点会打断输入法组词。
- **新增路由 `GET {prefix}/fonts`**（第 16 条）与 `ToolboxService.font_library()`；**关于**页多一块字体面板，
    显示来源分布、条目数 / 中文可用数、`assets/fonts` 与缓存目录，右上角「重新扫描」调 `?refresh=1`
    重建清单，往 `assets/fonts/` 丢字体后不需要重启。
- **新增配置项 `text_font_path`**（第 38 项）。与 `char_art_font_path` 故意分开：字符画要等宽，
    配字要正文字体。`main.py` 的 `cmd_caption` / `cmd_watermark` 通过 `_text_font_hint()`
    （`asyncio.to_thread`）解析它，聊天指令与 WebUI 走同一条解析链；`cmd_char_art` 不变。

### 细节

- **一次打开取两个信息**。`_probe_font()`（`lru_cache(1024)`）打开字体一次，同时拿 `getname()` 与
    中文覆盖率，取代原先各开一次的两趟。600 个候选首扫 **2.69 s → 1.69 s**，之后全走缓存。
    插件加载时 `_warm_fonts()` 在后台预热（task 存成 `self._font_warm_task`，`terminate()` 里取消），
    首次打开 WebUI 不用等扫描。
- **缓存目录不走 AstrBot import**。`_default_cache_dir()` 手写 `data/plugin_data/<id>/fonts` 的布局，
    不 import `astrbot.core.star` —— 那个 import 会重写 `data/cmd_config.json`，还要 13 秒。
    运行时由 `main.py` 的 `_configure_font_cache()` 用 `StarTools.get_data_dir()` 覆盖成精确路径。
- 空字符串与 `auto` 一律回落到配置项，再回落到自动挑选；填了但找不到的名字**直接报错**而不是静默回退，
    否则用户会以为选中了却看不出差别。前端收到的是 `字体不可用：…`。
- 参数值会 strip 首尾空白与成对引号，Windows「复制文件地址」粘进来的 `"C:\path\a.ttf"` 可直接用。
- 新增 `assets/fonts/README.md` 说明内置字体目录的用法与几个会被自动挑选优先采用的固定文件名；
    该目录默认为空，插件不附带任何字体（授权各不相同）。

### 测试

- 新增 `tests/test_fonts.py`（32 项）：清单形状与上限、`_probe_font` 缓存命中、解析优先级与引号剥离、
    下载缓存复用 / 无后缀直链 / 空与超限与非字体载荷 / 传输错误、loopback 与私有段与非 http 协议拒绝、
    `font_library()` 载荷形状与分组顺序、`meta()` 一致性、参数落到 `font_hint` 与配置回落。
- 全量 **389 → 421 项**，ruff 干净。

## v3.3.1 - 2026-09-05

WebUI 里有两个搜索框打不出中文。不是编码问题也不是输入法问题：这两个框在每一次 `input` 事件里
都会被整块重建，拼音候选还没上屏，承载它的 DOM 节点就已经被换成新的，组词过程直接中断。
英文能打是因为字符敲下去就已经是最终值，节点重建后又从 state 里读回来了 —— 于是表现成
"只能输英文"。

### 修复

- **指令表搜索框**（`#cmd-search`）。原先 `input` 里直接调 `render("commands")`，而 `render()` 是
    `root.innerHTML = fn()`，整页重排把输入框换成新节点，再用 `focus()` + `setSelectionRange()`
    把光标挪回原位 —— 光标救得回来，组词状态救不回来。现在表体拆成 `commandRowsHtml()`，
    新增 `repaintCommandRows()` 只重写 `<tbody id="cmd-rows">` 和命中数徽章，输入框原地不动。
- **工作台操作库搜索框**（`#op-search`）。原先 `repaintOpRegion()` 用 `region.replaceWith(next)`
    换掉整个 `#op-region`，搜索框正在里面。现在 `opPickerHtml()` 拆成 `opChipsHtml()` +
    `opListHtml()`，`repaintOpFilters()` 只写 `#op-cats` 与 `.op-picker` 两处 innerHTML；
    那套抢救焦点与光标位置的代码一并删掉，因为已经没有东西会丢焦点了。
- **组词途中按 Esc 不再关浮层**。全局 `keydown` 加 `event.isComposing` 早退。按 Esc 撤掉拼音候选
    是输入法的日常操作，以前会连带把操作库浮层或灯箱一起关掉。

### 不受影响的部分

- 各操作的参数输入框（配字文本、水印文字、颜色十六进制框等）本来就能输入中文：它们走
    `onFieldEvent`，只写 state 不触发重绘，节点从头到尾是同一个。这次动的只有两个搜索框。

## v3.3.0 - 2026-08-29

内存与超时的根因修复，没有新指令。起因是在一台 2 核 / 1.6 GB 的 VPS 上用 cgroup `memory.peak` 实测：
一个 640×640×80 的 GIF，`encode_animation` 峰值就有 **461 MB**；而 1280×1280×160 在默认配置
（`max_side` 1280 / `max_frames` 160）里完全合法，放进 `MemoryMax=900M` 的 scope 会被内核直接 OOM 杀掉。
两个上限各自合理，乘起来没人管，这才是真正的问题。

### 变更

- **新增像素预算 `max_pixel_budget_mpx`（默认 32，范围 4–512）**。`plan_decode_budget()` 在解帧前就算出
    宽 × 高 × 帧数 ÷ 100 万，超预算时先抽帧（`_budget_frame_count()`，保时长与首末帧）再等比降边长
    （`_fitted_size()`），并把降了什么写进回复。32 MPx·帧 ≈ 640×640×80。
- **编码改成流式**。删掉 `_gif_palette_frames()` 与 `_prevent_frame_coalescing()` —— 这两个都会把整份帧列表
    复制成第二份，同一时刻堆两份 RGBA。换成 `_iter_prepared_frames()` 生成器：缩放、转 RGBA、重复帧标记
    合并成一趟，`frame is source` 时才 copy，`_encode_animation_once()` 三个分支都改成
    `next(gen)` + `append_images=generator`，Pillow 边取边写。同一样本 cgroup `memory.peak`
    **461 MB → 291 MB**（−37%，且耗时 1.87 s → 1.28 s）；叠加像素预算后 **241 MB**（−48%）。
    原先会被 OOM 杀掉的 1280×1280×160（342 MB 输入）现在能在 900 MB 里跑完，峰值 780 MB。
- **新增 `render_gate.py`**（专用 `ThreadPoolExecutor` + `asyncio.Semaphore`）与配置
    `render_max_concurrency`（默认 **1**，范围 1–8）。`asyncio.to_thread` 用的是默认执行器的 **32** 个 worker，
    群里几个人同时发指令就是几份全分辨率编码并存；现在默认同时只跑一个，其余排队。
    `main.py` 的 16 处重活与 WebUI 的**全部**操作（`_offload` 是唯一入口）都走这个闸；
    读文件、写临时文件、渲卡片这类轻活仍留在 `asyncio.to_thread`。
- **超时会真的停下来**。线程无法取消，所以以前调用方 `wait_for` 报了超时、worker 还在跑，
    用户重试三次就是三个编码器并存。新增 `media_ops.Deadline` + `DEADLINE` ContextVar +
    `check_deadline()`，由 `render_gate` 用 `contextvars.copy_context()` 挂进 worker（`run_in_executor`
    不像 `to_thread` 那样自动传 context，得手动搬）。埋点：`_animation_frames` 逐帧、
    `apply_frame_effect` 逐帧、`encode_animation` 每档、ffmpeg 三个阶梯每轮。
    worker 预算取 `timeout_seconds` 的 92%（且至少留 2 秒余量），让友好提示赢过裸 `TimeoutError`。
- **ffmpeg 也受同一个预算约束**。`_invoke()` 的超时改成 `min(ffmpeg_timeout_seconds, 剩余预算)`，
    子进程超时时先 `check_deadline()` 让预算提示优先；`optimise_palette` / `video_clip` /
    `animation_to_video` 的降质阶梯新增 `_rung_affordable()`：已经拿到可用结果、且剩余时间撑不起
    再来一轮（按上一轮实测耗时估）时就停在现有结果上。实测 640×640×80 的单轮调色板要 **173.6 s**，
    最坏情况原本能跑到 20 分钟。
- **降质阶梯多一档**（`(0.45, 48)`）并补一次抽帧兜底（≥16 帧时减半再试）；`encode_animation` 新增
    关键字 `over_budget`（默认 `raise`），`动图瘦身` 与 WebUI 预览传 `allow` 拿 best-effort 结果，
    其余调用方仍然拿到明确报错而不是超大文件。
- 配置项 35 → 37。文档修正：ffmpeg 二进制的查找顺序是「`imageio` 自带 → 系统 `PATH`」，README 之前写反了
    （代码一直是自带优先，版本行为可预期）。
- 测试 388 → 389 项（新增渲染闸状态断言），1216 个子测试全绿，`ruff` 干净。

## v3.2.0 - 2026-08-29

新增 **ffmpeg 加速层**：调色板重绘、动图转视频、视频剪辑三条重活交给子进程跑，峰值内存留在子进程里，
机器人本体几乎不涨。指令数 52 → 54。

### 变更

- **新增 `ffmpeg_ops.py`（约 660 行）**，依赖箭头 `media_effects -> ffmpeg_ops -> media_ops`，只从
  `media_ops` 取 `MediaOperationError / MediaOptions`，不反向依赖任何上层模块。走的是
  `imageio[ffmpeg]` 已经装好的那个二进制（`imageio_ffmpeg.get_ffmpeg_exe()`），**磁盘零新增**。
- **子进程有护栏**：`_invoke()` 统一加硬性 wall-clock 超时（默认 120s，可配 5–1800）与
  `BoundedSemaphore` 并发闸（默认 2，可配 1–8），Windows 上带 `CREATE_NO_WINDOW` 不闪黑框。
  失败只把 stderr 最后一行裁到 160 字回给用户，不糊一屏日志。
- **新增指令 `调色板 [抖动] [色数] [全图]`**（别名 `优化调色` / `gif调色板` / `重调色` / `palette`）。
  两趟 `palettegen` / `paletteuse`：整段动图共用一张调色板，比 Pillow 的逐帧量化更小更稳，平坦区不再帧间爬行。
  5 种抖动（有序网点 / 细腻扩散 / 经典扩散 / 复古颗粒 / 硬边不抖）、色数 8–256、统计范围 `diff`（只看变化区域）
  或 `full`（统计整幅画面）。超预算时按 5 级阶梯降缩放与色数直到达标。
- **新增指令 `视频剪辑 [0-8秒] [缩放0.8] [静音]`**（别名 `视频截取` / `剪视频` / `视频转mp4` / `剪辑视频`）。
  默认**保留音轨**（这是 Pillow 路线根本做不到的事），写「静音」去掉；`-ss` 放在 `-i` 前，靠关键帧跳转，
  长片也能秒出；超出配置上限的时长会被截断，超预算时按 3 级 (缩放, CRF) 阶梯降。
- **`动图转视频` 改走 ffmpeg 并支持 WebM**：`动图转视频 [mp4|webm] [fps 20]`。ffmpeg 在时完全不经 Pillow
  解帧（内存与帧数解耦），没有 ffmpeg 时自动回落到原来的 imageio 路径（此时只能出 MP4）。
- **WebUI**：`edit` 分类新增「调色板」操作卡（3 个参数全部数据驱动，可进流水线），`动图转视频` 多一个容器选择；
  `/meta` 新增 `engine` 字段，「关于」页新增「加速引擎」面板，显示 ffmpeg 是否就绪、版本、超时与并发上限。
- **新增 6 项配置**：`ffmpeg_enabled`、`ffmpeg_max_concurrency`、`ffmpeg_timeout_seconds`、
  `palette_default_dither`、`video_clip_max_seconds`、`video_clip_format`。改完即时生效，不用重启
  （`_settings()` 每次都把配置推给 `ffmpeg_ops.configure()`）。
- **新增解析器**：`parse_palette_options()` / `parse_clip_options()` / `parse_video_container()`。
  时间区间与缩放语法与 `视频转动图` 共用 `parse_video_options()`，两条指令不会各自漂移。
- 测试 336 → 388 项（新增 `tests/test_ffmpeg_ops.py` 40 项 + 解析器 12 项），子测试 1154 → 1216。
  子进程用例全部用 `@unittest.skipUnless(ffmpeg_ops.available())` 包住，没有 ffmpeg 的机器仍能全绿；
  带音轨的样片用 `lavfi` 的 `testsrc` + `sine` 现场合成，仓库不多一个字节的二进制。

### 修复

51. **刚落盘的临时文件偶发读不出流表**。Windows 上文件写完到能被另一个进程完整读到之间有一个窗口
    （中间还隔着杀毒软件的实时扫描），`probe_media_file()` 会拿到一张空的 stream table，进而误判
    "这个文件里找不到视频轨道"。改成空结果重试一次（间隔 150ms）再采信。
52. **抖动模式名里的数字被当成色数**。`sierra2_4a` 里的 `2` 会被色数正则捞出来，于是「细腻扩散」
    变成"2 色"并直接撞上 8–256 的下限报错。改成匹配到别名后先把它从文本里剔除，再找数字。
53. **`动图转视频 mp4` 会被解析成 fps=4**。旧实现直接把整段参数丢给 `parse_bounded_int`，`mp4` 的 `4` 就是
    第一个数字。新增 `parse_video_container()` 先摘容器 token 并从剩余文本里抠掉，再解析帧率。

## v3.1.5 - 2026-08-29

WebUI 的「批处理」拆成 **拆图 / 合成** 两个独立页签并各自框架级重置；`配字` 补上三种把字压进画面的内嵌排版。

### 变更

- **`batch` 单视图拆成 `split`（拆图）+ `compose`（合成）两个顶栏页签**。旧视图把"动图拆帧 / 长图切格"和
  "多图合一 / 九宫格"塞在同一屏，左右分栏互相抢宽度，参数区常驻挤压成品预览。现在两页各自完整占屏。
- **三个工作视图共用同一套外壳**。新增 `wbShell({bar, rail, main, drawer, scrim, extra})` 与
  `sourceRailHtml(asset, {mode})`，`studio` / `split` / `compose` 复用 `.studio-bar` / `.rail` / `.stage`，
  顶栏发号施令、素材细栏可收起的规矩三处一致（新增 `WORK_VIEWS` 常量统一判定）。
- **参数收进顶栏浮层**。新增 `paramPopHtml()` / `paramTriggerHtml()` 与 `state.paramPop`，拆图与合成的参数
  从常驻侧栏改成点顶栏按钮展开的 `.param-pop`（`max-height: min(58vh, 460px)`，内容少时不留空）。
- **拆图主区是碎片网格**。`.shard-grid`（`auto-fill minmax(140px, 1fr)`）铺满舞台，每片带顺序角标，
  顶栏提供「送去合成」（一键把全部碎片按序推进合成）与「清空碎片」。
- **合成主区是大成品预览 + 底部顺序条**。`.order-strip` 横向滚动，每格有序号角标与左右挪位按钮，
  支持一键反转 / 清空；素材细栏在合成页切成多选模式（缩略图带选中序号、全选 / 清空）。
  `runCompose` 不再跳回工作台，结果写进 `state.composeResult` 就地展示。
- **`Ctrl/⌘ + Enter` 扩展到三个工作视图**，各自触发对应的执行按钮。
- **`配字` 新增 `layout` 参数，四种排版**：`inline` 内嵌描边（新默认）/ `plate` 圆角底板 /
  `shade` 渐隐遮罩 / `band` 外挂色带（旧行为）。只有 `band` 会改画布尺寸，其余三种严格画在原尺寸内，
  动图的几何不会被改。新增 `plate_color` / `plate_opacity` 两个参数（底板与渐隐共用）。
- **聊天指令 `配字 文字 [位置] [排版]`**。新增 `parsing.CAPTION_LAYOUTS` 中文别名表
  （内嵌/嵌入/描边/无底/裸字、底板/色块/牌子/标签/圆角、渐隐/柔底/遮罩/渐变、色带/白底/字幕条/外挂/加宽）
  与 `split_caption_style()`：从尾部逐个剥 token，位置和排版**任意顺序**都认，中间出现的同名词不受影响。
- **向后兼容**：旧 `band: true/false`（以及 `"true"`/`"0"` 这类字符串）继续可用，自动映射到 `band` / `inline`；
  `split_caption()` 保留原样，`水印` 仍在用它。
- 测试从 319 项加到 336 项（新增 `CaptionLayoutTests` 11 项、`split_caption_style` 6 项、
  WebUI 参数表 1 项），子测试 1141 → 1154。

### 修复

49. **配字底板会贴出画面外**。`_caption_text_box()` 按字体行高（ascent + descent）算竖向范围，
    但 CJK 字形不用降部，底部实际留了一整段空白；底部位置时 `origin_y + block_height + pad` 直接超过画布高度，
    被 `min(height, …)` 一夹就变成"底板贴死画面下沿"。改成用 `textbbox` 量真实墨迹上下沿，
    并留 `margin * 0.35` 的内缩，底板任何位置都能看见一圈原图。
50. **居中的渐隐遮罩是一道硬边横杠**。中间位置的渐变跨度只有 `block_height + margin * 2`，
    ~50px 内从 0 冲到峰值再回落，肉眼就是一道横杠。跨度放宽到 `max(margin * 3, block_height * 0.9)` 的羽化，
    并把线性斜坡改成 `^1.6` 的缓入曲线。

## v3.1.4 - 2026-08-28

补上 AstrBot 插件市场 / 插件管理页真正会读的那个 logo，并把它按小尺寸图标的规矩重画了一遍。

### 变更

- **新增插件图标 `logo.png`（插件根目录）**。AstrBot 的 `StarManager` 只认死路径
  `<插件目录>/logo.png`（`star_manager.py` 里 `logo_fname = "logo.png"`，元数据里也没有可配置字段），
  仓库此前只有 `assets/logo.png`，所以 Dashboard 上这个插件一直是空白图标。
- **图标是为 40px 重新设计的，不是把大图缩小**。新增 `cards.LOGO_ICON_SVG`，与 README 那版共用同一条
  品牌渐变（`#0cc4e8 → #4de2ff → #9b4dff`）和"层叠画框 + 播放头 + 星芒"的语汇，但按小尺寸取舍：
  层叠画框从三层减到两层、去掉在 40px 下只剩 1px 的时间轴滑杆、播放头加粗、星芒放大留一颗。
  底色改为**满幅不透明**（Dashboard 自己裁圆角，留透明边会让图标看起来缩水一圈），
  同时所有元素压在内切圆安全区内，被裁成圆形头像也不会切到东西。
- `scripts/render_cards.py` 现在一次输出两个 logo：`assets/logo.png`（透明、给 README）与
  `logo.png`（满幅不透明、给 Dashboard），`_logo_html()` 改为接受 SVG 参数。
- 新增 `tests/test_cards.py::PluginLogoTests`：断言根目录 `logo.png` 存在、是正方形、alpha 全 255，
  且 `assets/logo.png` 仍保留透明边 —— 以后谁把它挪走或渲染串了，测试会直接红。

### 修复

48. **插件在 AstrBot Dashboard 上没有图标**。`logo.png` 放在 `assets/` 下，而 AstrBot 只在插件根目录找
    这一个文件名，找不到就把 `StarMetadata.logo_path` 留成 `None`，接口返回 `"logo": null`，
    插件卡片只能显示占位。现在根目录产出真图标，构建脚本负责保持两份同步。

## v3.1.3 - 2026-08-28

工作台第二次框架级重置：不再是"三列面板平分屏幕"，改成 **顶栏发号施令 / 浮层与抽屉按需出现 / 舞台吃掉全部剩余空间**。
成品展示重新变成视觉重心。

### 变更

- **操作库改成浮层**。原本常驻中列的 `操作库` 面板整块拆掉，改为锚在顶栏「加工序」按钮下方的浮层
  （`.op-pop`，确定高度 `min(62vh, 520px)`，带遮罩、点遮罩或 Esc 收起）。选完参数点「排入流水线」即关闭。
- **流水线改成抽屉**。`.pipe-drawer` 贴舞台右缘滑出，宽 `min(380px, 92%)`；步骤为空时给出空态引导，
  排入第一步会自动滑出提示一次，之后由用户控制开合。窄屏（≤900px）下自动改为底部 sheet。
- **素材源改成可收起细栏**。`.rail` 平时是 262px 的窄栏（1280px 断点收到 232px、1080px 收到 210px、
  紧凑模式再减 28px），点竖排把手收起后只剩 46px，把整条宽度还给舞台。
- **顶栏统一入口**。`.studio-bar` 集中「素材源开合 / 加工序 / 流水线（带步骤数角标）/ 对比原图 / 清空成品 / 开始处理」，
  舞台不再有任何按钮抢视觉。
- **舞台状态机**。`STAGE_STATE` 三态：无素材（空态引导）→ 输入预览 → 成品；成品支持「对比原图」一键切换，
  文本类产物（字符画）走等宽文本渲染而不是图片框。
- 收起态 / 浮层态 / 抽屉态 / 紧凑模式全部持久化到后端 `/state`（新增 `rail` 键）。
- 1920×1080 / 1600×900 / 1440×900 / 1366×768 / 1180×800 / 900×820 六档视口 × 11 个交互阶段
  headed 浏览器实测：零 pageerror、零 console error、`documentElement`/`body`/`.view` 滚动量全为 0、
  零裂图、零裁切；成品画布占视图高度从旧布局的 0.32~0.47 提到 **0.38~0.74**，且紧凑模式在所有视口都更大（此前是反的）。

### 修复

41. **成品空态图标渲染成裂图占位方块**。`emptyState()` 用 `<img src="assets/…svg">` 引外部文件，
    而 WebUI 是 iframe 内的相对路径，取不到就变成一个带裂图标的灰方块。现在改成内联 sprite
    `<svg><use href="#i-xxx">`，与页面其余 33 个图标同源。实测空态 `glyph=1 / brokenImg=0`。
42. **工作台布局重心错位，成品被挤成窄列**。三列等权栅格把「操作库」和「流水线」两个"随时可收"的辅助面板
    钉在屏幕正中，成品预览只分到约三分之一宽度、纵向占比最低 32%。已按上面「变更」做框架级重置。
43. **`boot()` 从不回填 `prefs.dense` / `prefs.rail`**。后端 `/state` 明明存了紧凑模式开关，
    启动流程却只读取 `theme` 与 `view`，于是刷新即丢；更糟的是首次 `render` 之后的 `persist()`
    会拿内存里的默认值把后端已存的偏好**覆盖擦除**。现在 `boot()` 一并回填。
44. **工作台浮层被遮罩挡住无法点击**。`.op-pop` / `.pipe-drawer` 与 `.studio-scrim` 处在同一层叠上下文里，
    z-index 关系不确定，实测遮罩会盖在浮层之上导致操作库整块点不动。现在 `.studio` 加 `isolation: isolate`
    自成层叠上下文（同时保证不越过 appbar 盖掉主题菜单），层序固定为 `studio-bar 30 > pipe-drawer 22 > scrim 20`。
45. **900px 下操作库浮层撑出 7px 横向滚动**。浮层的包含块是 `.pop-anchor`（`position: relative`），
    窄屏时锚点已经贴近顶栏右缘，浮层固定宽度就会溢出视口。现在窄屏下让 `.pop-anchor` 退回 `position: static`，
    包含块变成 `.studio-bar` 的 padding box，`inset-inline: 0` 天然贴合，横向滚动量恒为 0。
46. **紧凑模式的素材源栏宽度规则压掉断点与收起态**。`html[data-dense="1"] .rail { flex: 0 0 234px }`
    特异性 (0,2,1) 高于媒体查询里的 `.rail` 规则 (0,2,0)，导致两个断点的收窄和「收起」态全部失效；
    更严重的是 900px 下栅格转为竖排，`flex-basis` 语义从宽度变成**高度**，收起的细栏变成 234px 高的空白横带，
    成品画布被压到 32.3%。现在改为变量驱动（`--rail-base` / `--rail-w`），紧凑模式只调变量不再新增选择器。
    修复后同一视口画布占比 32.3% → **59.6%**。
47. **操作库浮层的列表被压到一行多高**。`.op-pop` 只给了 `max-height` 没给确定高度，
    内部 `.op-region { flex: 1 1 auto }` 便只能按 `min-height: 176px` 撑开，
    实测 `.op-picker` 可视高度只有 118px 而内容高 692px，滚起来几乎不可用。
    改为确定高度 `height: min(62vh, 520px)` 后可视高度 118px → **383px**。

## v3.1.2 - 2026-08-28

`抠白` 现在真的只抠白底，不会把整个角色一起抹成淡线稿。

### 修复

39. **`抠白` 把浅色主体一起抠掉**。`media_effects._dewhite` 拿 `max(R, G, B)` 当"白度"，
    可是动漫立绘的浅色区域几乎必然有一个通道饱和到 255 —— 粉紫裙 `(255,201,255)`、
    淡蓝紫头发 `(207,210,255)`、皮肤高光 `(255,231,230)` 全部被判成背景直接 `alpha=0`。
    实测一张 619×900 的白底立绘抠完只剩 **4.7%** 像素不透明，整张淡成半透明线稿；
    另一张 832×834 只剩 10.5%。此外默认容差 24 换算出的阈值是 186，186 以上就开始变透明，
    本身也过于激进，而且完全没有连通性判断，白袜 / 白发 / 眼白跟背景一样被打洞。
    现在：白度改用 `min(R, G, B)` 并按色度（`max - min`）反向惩罚，饱和的浅色不再被误判；
    阈值曲线重算；默认只抠**画布边缘能连通到**的白色（基于行分段的 4-连通漫水填充，
    832×834 单帧约 68 ms），主体内部的白色天然保住；半透明边缘反解白底混合去掉白色光晕。
    同两张立绘实测：不透明像素 4.7% → 34.6%、10.5% → 64.4%，彩色像素被误吃数 389 / 616 → **0**，
    四角背景仍然干净透明。
40. **素材卡动作行被卡片裁掉**。卡片最窄只有 178px，而"看图 / 下载 / 帧 / 删除"四个按钮
    横排要 250px 以上，第三、第四个按钮直接被 `overflow: hidden` 切掉。现在动作行改成
    等宽两列栅格，「逐帧编辑」独占一整行并带上文字标签，破坏性的「移除」退到缩略图左上角
    当悬浮角标。1440 / 1024 / 900 / 760 / 520 五档宽度加紧凑模式实测零裁切、零溢出。

### 变更

- `抠白` 参数从 1 个扩到 4 个：`容差` 0~90、`范围`（只抠外围 / 全图抠白）、`去白边`、`边缘羽化` 0~6。
- 聊天指令支持范围开关：`抠白 30 全图` 才会连主体内部的白色一起抠，默认只动外围背景。
- `numpy` 缺失时自动退回纯 PIL 实现（无连通性判断与去白边），不会直接报错。

## v3.1.1 - 2026-08-28

修一个很显眼但根因藏得挺深的问题：WebUI 里的 GIF 不会动。

### 修复

38. **WebUI 里 GIF 预览不动效**。`webapi._build_preview` 存在预算错配 —— 交给 `media_ops.encode_animation` 的
    `max_output_bytes` 是 12 MB，而调用方自己却按 4.5 MB 判定失败。编码器第一级降级就"达标"返回，
    外层随即拒收并退化成静态首帧 PNG，于是**任何略大一点的动图在 WebUI 里都是静止的**（实测 5.2 MB / 400px
    的普通 GIF 就已经全静图）。同时 `ratio = min(1.0, 720 / 长边)` 对小于 720px 的源图是空操作，
    体积永远压不下来，帧数也从不抽样。
    现在：预算与判定阈值统一为 `PREVIEW_MAX_BYTES`；按"抽帧后总像素"反推预览边长；动图超预算时先走一轮
    更狠的重编码（0.6× 边长 / ≤24 帧 / 96 色）而不是直接放弃动效。实测三组样本全部从静图恢复为 48 帧动图，
    且体积与耗时同时下降（700×700×80 的样本 8.6s → 1.4s）。

### 变更

- 小素材（≤1.4 MB 且长边 ≤1080px）预览改为**原字节直出**，保留原始帧率与调色板。
- 素材对象新增 `preview_static` 字段。实在压不出动图而降级成静帧时，缩略图与成品面板会明确提示
  「预览已降级为静帧，下载原文件可拿到完整动效」，不再让人误以为是 bug。
- 素材库、成品面板、工作台详情新增「看图 / 放大看」，灯箱与速查卡共用一套 DOM 与快捷键；
  成品预览区整块可点开。灯箱标题栏会说明当前预览是压缩动图还是静帧。

## v3.1.0 - 2026-08-28

WebUI 前端框架级重置：侧边栏并入顶部标签栏，工作区从「中看不中用」改成满屏可用的工作台。

### 变更

- **导航重构**：废除左侧边栏与大幅介绍横幅，改为 `顶部 appbar（品牌 + 主题选择 + 紧凑/刷新/清空）` + `横向标签栏` + `底部状态栏` 三段式外壳。1920×1080 下工作区实测占 954/1080（88%），此前不到屏幕一半。
- **工作台布局重置**：`工作台` 改为三列定高栅格（素材源 / 操作库+流水线 / 成品），每个面板自带 `head / body / foot`，只有 body 滚动，页面本身永不出现全局滚动条（`documentElement` 与 `body` 滚动量实测均为 0）。
- **中列动态权重**：流水线为空时把纵向空间让给操作库（15:6），一旦排入步骤再切回 9:12，避免空态白占三分之一高度。
- **响应式断点**：新增 1180px（三列→两列两行）与 900px（→单列）两档，1366×768 与 1040 宽实测无裁切、无大片空白。
- **紧凑模式**：`紧凑` 开关同时收缩 appbar / 标签栏 / 状态栏与所有面板内边距，1080p 下工作区提升到 966px。
- **速查卡查看器**：lightbox 改双模式，`适应窗口` 整张完整可见且不产生滚动，`原始尺寸` 才允许双向滚动查看细节；卡片缩略图改顶部对齐的海报式裁切，长图不再缩成邮票。
- **素材池**：从横向滑条改为自适应网格，窄栏也能一眼看到多张，并保证最小可视高度。

### 修复

30. lightbox `适应窗口` 模式下长图看不全，且拖动会把图拽出舞台。
31. 刷新页面后素材库清空、工作台状态丢失 —— `GET /library` 现在同时返回素材清单与会话统计，前端启动即恢复。
32. 帧时间轴缩略图字段名不一致导致 24 帧全部渲染成占位图标。
33. `操作库` 在纵向空间不足时内容溢出面板且不出现滚动条。
34. 1366×768 下三列栅格崩坏、底部留出大片空白。
35. 窄栏时素材池被压成约 30px 的细条。
36. 速查卡预览每次切换主题都重新渲染 —— 改为按会话缓存。
37. 深色主题下滚动条与背景对比度过低，几乎看不见。

## v3.0.0 - 2026-08-28

彻底重写版本。架构、卡片、指令文案全部重做，并新增 Dashboard 工具箱 WebUI。

### 新增

- **工具箱 WebUI**：Dashboard 内置可视化工作台，7 个视图（工作台 / 素材库 / 帧时间轴 / 拆分·合成 / 速查卡 / 指令速查 / 关于），15 条后端路由，51 个可组合操作，支持最多 12 步处理链。素材只存内存（默认 192 MB / 3600 s，超限自动淘汰），主题与视图偏好持久化到插件 KV。`webui_enabled` 可整体关闭。
- **插件 Logo**：新增 `assets/logo.svg` 与 `assets/logo.png`，WebUI 与速查卡共用。
- **字符画**（对齐 `kamicry/astrbot_plugin_char_draw`）：`字符画` 输出 ASCII 图片，`字符文本` 输出可直接复制的文本；4 套字符集（标准 / 精细 / 方块 / 简约）+ 自定义字符集，支持彩色与反色，动图逐帧渲染。
- **节奏类新指令**：`回旋`（正放接倒放）、`抽帧`、`补帧`、`定循环`。
- **剪辑类新指令**：`动图瘦身`（压到目标体积）、`转格式`（GIF / APNG / WebP / PNG / JPEG 互转）。
- **变换类新指令**：`旋转`（任意角度自动扩边）、`缩放`（倍数 / 目标尺寸 / 单边约束）。
- **滤镜类新指令**：`调色`、`故障`、`浮雕`、`描边`、`圆角`、`裁圆`、`抠白`、`模糊`、`像素化`、`锐化`，共 29 种滤镜，全部可作用于动图并保留透明通道。
- **文字类新指令**：`水印`（含平铺模式与透明度）。
- **合成类新指令**：`拼图`、`导出精灵图`、`动图转视频`。
- **6 套主题**：midnight 午夜霓虹 / aurora 极光 / blueprint 蓝图 / sakura 樱绯 / paper 素笺 / sunset 落日，速查卡与 WebUI 共用 39 个 CSS 设计令牌。
- **双语 i18n**：`.astrbot-plugin/i18n/` 下的 `zh-CN` / `en-US` 语言包，配置面板与页面标题跟随 Dashboard 语言。
- **测试体系**：9 个测试模块、300 项测试（含数百条 subTest 断言），覆盖参数解析、素材提取、动图操作、滤镜、字符画、卡片渲染、WebUI 服务层与 main.py 指令注册契约。

### 变更

- **卡片系统完全重置**：不只是换配色，而是重做版式、栅格、字体层级、光影与图标系统。新增 `cards/` 包（`themes` 设计令牌 / `template` HTML 渲染 / `raster` 纯 Pillow 兜底），删除旧的 `help_card.py` 与 `assets/gif_toolbox_help.png`。渲染方式可配（`card_renderer`：auto / asset / html / raster / text）。
- **架构拆分**：单文件 `main.py` 拆为 13 个模块（catalog / settings / parsing / sources / media_ops / media_effects / char_art / cards / webapi 等），`main.py` 只保留入口与编排。
- **指令文案全部重写**：52 条指令的触发词、用法示例、忙碌提示与错误反馈全部改写，错误信息带可操作建议而不是堆栈。
- **统一驱动**：所有 handler 走同一个 `_run` 异步驱动，统一处理忙碌提示、超时、分级异常与 `stop_event()`。
- **指令注册现代化**：移除已废弃的 `@register` 装饰器，统一使用 `@filter.command(name, alias={...}, priority=10)`，不再混用 regex 匹配。
- **状态存储**：改用 AstrBot 的异步 KV API（`get_kv_data` / `put_kv_data`）。
- `metadata.yaml` 声明 `astrbot_version: ">=4.16,<5"`。
- 新增 `ruff.toml`，全仓库 `ruff check` 零告警。
- README 完全重写。

### 修复（29 项）

1. `合成2gif` 与 `精灵图` 重复注册同一处理器 —— 改为别名。
2. 各 handler 的 `stop_event()` 调用时机不一致，部分分支漏调导致事件继续传播 —— 统一收口到 `_run` 的 `finally`。
3. `动图分解` 未校验 `max_forward_parts`，长动图会构造出超大合并转发。
4. `crop_grid` 未走 `fit_within`，超大图切图时内存暴涨。
5. `_load_video_path` 未捕获 `OSError`，临时文件写失败会抛裸异常。
6. 方法名与 `image_to_line_art` 撞名导致递归 —— 改名 `cmd_line_art`。
7. `main.py` 体积失控、职责混杂 —— 拆分为 13 个模块。
8. 按 URL 下载素材缺少 SSRF 防护，可被诱导访问内网。
9. `_conf_schema.json` 的键名与代码读取的键名不一致，大量配置项形同虚设。
10. 使用了已废弃的 `@register` 装饰器。
11. `动图瘦身` 在某些输入下输出反而比原图更大。
12. imageio 调用重复传入 `-pix_fmt`，ffmpeg 报错退出。
13. `css_variable_block` 的缩进参数计算错误，生成的 CSS 缩进错乱。
14. 卡片 `::after` 光晕层盖住正文内容。
15. 等宽字体回退链缺 CJK，中文等宽场景显示异常。
16. 符号图标在缺字体的容器里渲染成豆腐块。
17. 卡片光晕使用矩形叠加，边界出现可见接缝。
18. 半透明 `surface` 被 `putalpha` 整层覆盖，玻璃质感丢失。
19. WebUI 图像处理在事件循环里同步执行，阻塞整个 Dashboard —— 改走 `asyncio.to_thread`。
20. `parse_watermark` 把裸数字误判为透明度，导致 `水印 60` 拿不到文字。
21. `parse_collage_layout` 同样误吞裸数字。
22. `TEXT_POSITIONS` 别名覆盖不足，常见中文方位词识别失败。
23. 缺少超时保护，异常输入可让处理无限期挂住 —— 加 `asyncio.wait_for`。
24. WebUI 的 `[hidden]` 被 `.view{display:flex}` 覆盖，隐藏视图仍然显示。
25. `parse_margins` 强制要求关键词，`边距8` 这类简写解析失败。
26. `parse_adjustments` 缺 `锐度` 关键词；`parse_frame_selection` 无法解析 `1,3,5-7` 这类逗号列表。
27. `find_command` 不剥指令前缀且是 O(n) 线性扫描 —— 改为剥前缀 + `lru_cache` 索引。
28. `resolve_ramp` 吞掉自定义字符集末尾的空格，最亮档位丢失。
29. `webapi.edit_frames` 泄漏 `MediaOperationError`，前端收到 500 而不是可读的错误提示（其余路径都已翻译为 `ToolboxWebError`）。

### 其它优化

- WebUI 偏好保存加防抖与去重，避免高频写 KV。
- `_conf_schema.json` 为枚举项补齐 `options` / `labels`，配置面板改为下拉选择。
- `catalog.py` 成为指令清单的单一事实来源，指令表、速查卡、WebUI 与测试全部由它派生，杜绝文档漂移。
- 新增 `scripts/build_theme_css.py` 与 `scripts/render_cards.py`，主题改动可一键重建 CSS 与 6 张速查卡。

## v2.5.2 - 2026-08-07

- 统一展示品牌为“爱丽丝的GIF工具箱”：更新插件列表名称、运行时回复署名、README 和内置命令速查图。
- 帮助主命令迁移为 `爱丽丝的GIF工具箱帮助`；原 `gif工具箱帮助`、`gif速查`、`动图速查` 均继续兼容。
- 保持插件唯一标识 `astrbot_plugin_gif_toolbox`、数据目录、仓库地址和 Python 包名不变，现有安装不会受到影响。

## v2.5.1 - 2026-07-29

- 重构 README：按安装、快速开始、任务分类、统一参数、复杂命令、配置和常见问题组织内容，明确区分动图整体裁剪、按帧截取与网格切图。
- 修复 `/减速 20` 被解析后又因内部 `0.05` 倍速下限而失败的问题；现在可正常将动图减速 20 倍。
- 为 README 添加命令覆盖与上游归属回归校验，避免文档遗漏已注册指令。

## v2.5.0 - 2026-07-29

- 新增 `倒放`（别名 `gif倒放`、`动图倒放`）：将 GIF/APNG/WebP 动图的完整画面帧及其对应时长倒序，输出 GIF；静态图会明确提示不支持。
- 指令速查图同步更新为 26 个命令，并升级为单张高分辨率、大字号图片，改善 QQ 缩放后的可读性；构建脚本会从命令清单自动显示数量。

## v2.4.0 - 2026-07-29

- `gif工具箱帮助` 现返回完整 PNG 指令速查图，并新增 `gif速查`、`动图速查` 别名；图片覆盖全部 25 个命令、正式别名、输入方式和关键参数，且不依赖 AstrBot 容器的中文字体。
- 加入可复现的 `scripts/render_help_card.py` 构建脚本与静态图片资源校验，后续变更命令时可同步重建速查图。

## v2.3.0 - 2026-07-29

- 新增 `gif截取`（别名 `动图截取`）时间轴截帧命令：可删除前 N 帧、后 N 帧、同时删除两端，或只保留指定的 1-based 帧范围；截取后保持每帧时长。
- 新增 `gif信息`（别名 `动图信息`、`gif详情`）：显示格式、尺寸、文件大小、颜色/透明度、原始帧数、循环次数、帧时长、总时长和 FPS 等本地可读取元数据。
- 超长动图的帧数上限采样改为支持在指定帧范围内取样，确保截帧命令先确定要保留的范围，再进行采样。

## v2.2.0 - 2026-07-29

- 新增 `gif裁剪`（别名 `动图裁剪`）整体裁剪命令，和原有的网格 `裁剪` 命令分开：支持按固定比例、精确像素尺寸或四边边距裁剪 GIF/APNG/WebP 动图。
- 整体裁剪会对所有动画帧使用同一个裁剪框，保留帧顺序和时长；比例与尺寸模式支持九宫格定位，默认居中。

## v2.1.1 - 2026-07-27

- 修复与其他同名图片命令处理器同时触发时的误报：新增的反色、旋转、翻转、对称和调速命令以更高优先级执行，命中后会停止后续处理器传播。

## v2.1.0 - 2026-07-27

- 参考 lirundong093-glitch/astrbot_plugin_pic_toolbox，新增长期通用图片变换：反色、顺时针/逆时针旋转、左右/上下翻转，以及左/右/上/下对称；静态图和 GIF/APNG/WebP 均可处理。
- 新增 调速 [倍率] 指令，并加入 gif_speed_allow_frame_drop 配置。默认保持全部帧；开启后会在 20ms 最小帧间隔下均匀丢帧，以获得更高的实际加速倍率。
- 变换类命令可选用 @ QQ 用户头像作为没有图片输入时的回退来源，可通过 enable_at_avatar 关闭。
- 未引入上游的摸头、发射、操你、抽你、杀等表情包/特效功能、素材或 OpenCV/numpy 依赖。

## v2.0.1 - 2026-07-18

- 移除 Pillow 的小于 12 上限，使插件与 AstrBot 4.26.6 核心固定的 Pillow 12.2.0 兼容；安装时不会再触发核心依赖降级保护。

## v2.0.0 - 2026-07-18

- 从 shskjw/astrbot_plugin_gifcaijian 建立独立 Fork，插件唯一名改为 astrbot_plugin_gif_toolbox，不会覆盖或跟随上游同名插件更新。
- 重写图片来源解析：支持 AstrBot 当前的 path、file、url、file:///、base64://、Data URI、HTTP(S) 和可用的 OneBot 文件 ID。
- 修复“加速 2.0 倍”显示“下载失败”的根因：不再仅对 url 字段发起 HTTP 请求，也不再吞掉所有下载异常。
- 下载加入超时、状态码、流式大小上限和清晰日志；输出动画加入帧数、像素和体积控制。
- 新增 图片转gif（别名 单图转gif），可将静态图片生成实际 GIF 文件。
- 保留上游的 GIF 变速、精灵图合成、裁剪、分解、多图合成、线稿、做旧和视频转动画功能，并拆分为更易维护的处理模块。
