"""Single source of truth for Alice's GIF Toolbox command catalog.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

The help card renderers, the WebUI backend and the README generator all read
this module, so command metadata never drifts between surfaces.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache


@dataclass(frozen=True)
class Command:
    """One user-facing command entry."""

    name: str
    usage: str
    summary: str
    aliases: tuple[str, ...] = ()
    detail: str = ""
    tags: tuple[str, ...] = ()
    webui: str | None = None
    """Matching WebUI operation id, or None when the command is chat-only."""

    @property
    def triggers(self) -> tuple[str, ...]:
        """Every word that should invoke this command."""

        return (self.name, *self.aliases)

    @property
    def trigger(self) -> str:
        """Return the command name plus its argument template."""

        return self.usage or self.name

    def alias_text(self) -> str:
        return " / ".join(self.aliases)


@dataclass(frozen=True)
class Category:
    """A themed group of commands."""

    key: str
    title: str
    icon: str
    blurb: str
    commands: tuple[Command, ...] = field(default_factory=tuple)


def _c(
    name: str,
    usage: str,
    summary: str,
    *,
    aliases: tuple[str, ...] = (),
    detail: str = "",
    tags: tuple[str, ...] = (),
    webui: str | None = None,
) -> Command:
    return Command(
        name=name,
        usage=usage,
        summary=summary,
        aliases=aliases,
        detail=detail,
        tags=tags,
        webui=webui,
    )


CATEGORIES: tuple[Category, ...] = (
    Category(
        key="tempo",
        title="节奏",
        icon="⏱",
        blurb="控制动图的快慢、方向与循环",
        commands=(
            _c(
                "加速",
                "加速 [倍率]",
                "让动图变快，默认 2 倍",
                aliases=("变快", "gif加速"),
                detail="倍率范围 0.1~20；超过帧间隔下限时会自动抽帧。",
                tags=("动图",),
                webui="speed_up",
            ),
            _c(
                "减速",
                "减速 [倍率]",
                "让动图变慢，默认 2 倍",
                aliases=("变慢", "gif减速"),
                detail="倍率范围 0.1~20，实际按 1/倍率 拉长每帧时长。",
                tags=("动图",),
                webui="slow_down",
            ),
            _c(
                "调速",
                "调速 [倍率]",
                "直接指定播放倍率",
                aliases=("变速", "倍速", "gif调速"),
                detail="大于 1 变快、小于 1 变慢，允许必要时抽帧。",
                tags=("动图",),
                webui="speed",
            ),
            _c(
                "倒放",
                "倒放",
                "把帧顺序整体反转",
                aliases=("反放", "gif倒放", "动图倒放"),
                tags=("动图",),
                webui="reverse",
            ),
            _c(
                "回旋",
                "回旋",
                "正放接倒放，做成无缝往复动图",
                aliases=("往复", "乒乓", "boomerang"),
                detail="首尾帧不重复，循环点更自然。",
                tags=("动图",),
                webui="boomerang",
            ),
            _c(
                "抽帧",
                "抽帧 [每N帧留1]",
                "均匀丢帧，明显减小体积",
                aliases=("减帧", "跳帧"),
                detail="N 取 2~10，总时长保持不变。",
                tags=("动图",),
                webui="drop_frames",
            ),
            _c(
                "补帧",
                "补帧 [倍数]",
                "在相邻帧之间插入渐变过渡帧",
                aliases=("插帧", "加帧"),
                detail="倍数取 2~4，使用线性混合补间，动作更顺滑。",
                tags=("动图",),
                webui="interpolate",
            ),
            _c(
                "定循环",
                "定循环 [次数]",
                "设置动图循环次数，0 为无限",
                aliases=("循环次数", "设置循环"),
                detail="次数 0~30，部分平台会忽略非无限循环。",
                tags=("动图",),
                webui="loop",
            ),
        ),
    ),
    Category(
        key="edit",
        title="剪辑",
        icon="✂",
        blurb="裁剪、截取、瘦身与格式转换",
        commands=(
            _c(
                "动图裁剪",
                "动图裁剪 16:9 | 640x480 | 上边距20 [位置]",
                "按比例、尺寸或边距裁掉画面",
                aliases=("gif裁剪",),
                detail="位置九选一：左上/上/右上/左/中/右/左下/下/右下；三种模式只能选一种。",
                tags=("动图", "静图"),
                webui="crop",
            ),
            _c(
                "动图截取",
                "动图截取 前10帧 | 后10帧 | 5-20帧",
                "掐头去尾或保留指定帧区间",
                aliases=("gif截取",),
                tags=("动图",),
                webui="trim",
            ),
            _c(
                "动图信息",
                "动图信息",
                "查看尺寸、帧数、帧率、时长与体积",
                aliases=("gif信息", "gif详情", "图片信息"),
                tags=("动图", "静图"),
                webui="inspect",
            ),
            _c(
                "动图分解",
                "动图分解 [编号或范围]",
                "把动图拆成逐帧图片",
                aliases=("gif分解", "拆帧"),
                detail="可写 3 只取第 3 帧，或 3-12 取一段；超过转发上限会自动收敛。",
                tags=("动图",),
                webui="decompose",
            ),
            _c(
                "动图瘦身",
                "动图瘦身 [目标MB]",
                "在保画质前提下压到目标体积",
                aliases=("gif压缩", "动图压缩"),
                detail="逐级降低尺寸、色深与帧数，直到命中目标或触底。",
                tags=("动图",),
                webui="shrink",
            ),
            _c(
                "调色板",
                "调色板 [抖动] [色数]",
                "用全局调色板重绘动图，去色带更干净",
                aliases=("优化调色", "gif调色板", "重调色", "palette"),
                detail=(
                    "抖动可写 有序网点 / 细腻扩散 / 经典扩散 / 复古颗粒 / 硬边不抖，色数 8~256；"
                    "整段动图共用一张调色板，通常比逐帧量化更小更稳，走 ffmpeg 子进程几乎不吃内存。"
                ),
                tags=("动图",),
                webui="palette",
            ),
            _c(
                "转格式",
                "转格式 gif | apng | webp | png | jpg",
                "在动图与静图格式之间互转",
                aliases=("格式转换",),
                detail="转成 png/jpg 时只保留首帧；webp 通常体积最小。",
                tags=("动图", "静图"),
                webui="convert",
            ),
        ),
    ),
    Category(
        key="transform",
        title="变换",
        icon="⟲",
        blurb="翻转、旋转、对称与缩放",
        commands=(
            _c("反色", "反色", "颜色取反做成负片", aliases=("负片",), tags=("动图", "静图"), webui="invert"),
            _c("顺时针", "顺时针", "顺时针旋转 90 度", aliases=("右转",), tags=("动图", "静图"), webui="rotate_cw"),
            _c("逆时针", "逆时针", "逆时针旋转 90 度", aliases=("左转",), tags=("动图", "静图"), webui="rotate_ccw"),
            _c(
                "旋转",
                "旋转 [角度]",
                "按任意角度旋转并自动扩边",
                aliases=("任意旋转",),
                detail="角度 -360~360，空白处保持透明。",
                tags=("动图", "静图"),
                webui="rotate",
            ),
            _c("左右翻转", "左右翻转", "水平镜像", aliases=("水平翻转",), tags=("动图", "静图"), webui="flip_h"),
            _c("上下翻转", "上下翻转", "垂直镜像", aliases=("垂直翻转",), tags=("动图", "静图"), webui="flip_v"),
            _c("左对称", "左对称", "保留左半边镜像成整张", tags=("动图", "静图"), webui="mirror_left"),
            _c("右对称", "右对称", "保留右半边镜像成整张", tags=("动图", "静图"), webui="mirror_right"),
            _c("上对称", "上对称", "保留上半边镜像成整张", tags=("动图", "静图"), webui="mirror_top"),
            _c("下对称", "下对称", "保留下半边镜像成整张", tags=("动图", "静图"), webui="mirror_bottom"),
            _c(
                "缩放",
                "缩放 0.5 | 320x240 | 宽480",
                "按倍数或目标尺寸重设大小",
                aliases=("改尺寸", "resize"),
                detail="倍数 0.1~4；给定单边时按原比例推另一边。",
                tags=("动图", "静图"),
                webui="scale",
            ),
        ),
    ),
    Category(
        key="filter",
        title="滤镜",
        icon="✦",
        blurb="风格化、修饰与抠图",
        commands=(
            _c("线稿", "线稿", "边缘检测转白底线稿", aliases=("图片转线稿", "描线"), tags=("静图",), webui="line_art"),
            _c(
                "做旧",
                "做旧 [次数]",
                "模拟表情包反复转发的包浆效果",
                aliases=("表情包做旧", "包浆"),
                detail="次数 1~50，越大越糊。",
                tags=("动图", "静图"),
                webui="age",
            ),
            _c("黑白", "黑白", "转灰度并保留透明通道", aliases=("灰度",), tags=("动图", "静图"), webui="grayscale"),
            _c("怀旧", "怀旧", "褐调泛黄的复古滤镜", aliases=("复古", "泛黄"), tags=("动图", "静图"), webui="sepia"),
            _c(
                "模糊",
                "模糊 [强度]",
                "高斯模糊，强度 0.5~20",
                aliases=("高斯模糊",),
                tags=("动图", "静图"),
                webui="blur",
            ),
            _c(
                "像素化",
                "像素化 [块大小]",
                "马赛克化，块大小 2~64",
                aliases=("马赛克",),
                tags=("动图", "静图"),
                webui="pixelate",
            ),
            _c("锐化", "锐化 [强度]", "增强边缘细节，强度 0.1~5", tags=("动图", "静图"), webui="sharpen"),
            _c(
                "调色",
                "调色 亮度1.2 对比0.9 饱和1.5",
                "微调亮度、对比度与饱和度",
                aliases=("调整",),
                detail="三项可任选，取值 0~3，缺省为 1（不变）。",
                tags=("动图", "静图"),
                webui="adjust",
            ),
            _c(
                "故障",
                "故障 [强度]",
                "RGB 错位与扫描线的赛博故障风",
                aliases=("glitch", "信号故障"),
                detail="强度 1~10，逐帧使用确定性随机，结果可复现。",
                tags=("动图", "静图"),
                webui="glitch",
            ),
            _c("浮雕", "浮雕", "浮雕压花质感", tags=("动图", "静图"), webui="emboss"),
            _c(
                "描边",
                "描边 [粗细] [颜色]",
                "给画面加一圈纯色边框",
                aliases=("加边框", "画框"),
                detail="粗细 1~64；颜色支持 #RRGGBB 或 红/白/黑/蓝 等常用中文色名。",
                tags=("动图", "静图"),
                webui="border",
            ),
            _c("圆角", "圆角 [半径]", "把四角磨圆并透明化", tags=("动图", "静图"), webui="rounded"),
            _c("裁圆", "裁圆", "裁成正圆头像，边缘透明", aliases=("圆形", "圆形裁剪"), tags=("动图", "静图"), webui="circle"),
            _c(
                "抠白",
                "抠白 [容差] [全图]",
                "把白底背景抠成透明，保留浅色主体",
                aliases=("去白底", "白底透明"),
                detail=(
                    "容差 0~90，默认 24；默认只抠画面外围连通的白底，"
                    "白袜白发这类主体内部的白色不会被打洞，加「全图」可退回整张抠白。"
                    "结果输出为 PNG 或透明 GIF。"
                ),
                tags=("动图", "静图"),
                webui="dewhite",
            ),
        ),
    ),
    Category(
        key="text",
        title="文字与字符",
        icon="✎",
        blurb="加字、水印与 ASCII 字符画",
        commands=(
            _c(
                "配字",
                "配字 文字内容 [位置] [排版]",
                "加带描边的表情包字幕",
                aliases=("加字", "字幕", "caption"),
                detail=(
                    "位置写 上/中/下（默认下）；排版写 内嵌（默认，字直接压在画面上）"
                    "/底板（圆角色块）/渐隐（柔和遮罩）/色带（旧版外挂字幕条，会加高画布），"
                    "自动换行并自适应字号。"
                ),
                tags=("动图", "静图"),
                webui="caption",
            ),
            _c(
                "水印",
                "水印 文字内容 [位置] [透明度]",
                "打半透明水印",
                aliases=("打水印",),
                detail="位置支持九宫格与 平铺；透明度 10~100。",
                tags=("动图", "静图"),
                webui="watermark",
            ),
            _c(
                "字符画",
                "字符画 [宽度]",
                "转成 ASCII 字符画图片",
                aliases=("charpic", "ascii", "文字画"),
                detail="宽度 20~200，默认 80；动图会逐帧转换并重新合成 GIF。",
                tags=("动图", "静图"),
                webui="char_art",
            ),
            _c(
                "字符文本",
                "字符文本 [宽度]",
                "直接输出可复制的字符画文本",
                aliases=("ascii文本", "字符画文本"),
                detail="宽度 20~120，只取首帧，不依赖字体文件。",
                tags=("静图",),
                webui="char_text",
            ),
        ),
    ),
    Category(
        key="compose",
        title="合成",
        icon="▦",
        blurb="多图、精灵图、拼图与视频互转",
        commands=(
            _c(
                "转动图",
                "转动图 [每帧时长]",
                "把静图包装成真正的动图",
                aliases=("图片转gif", "单图转gif"),
                detail="时长写 500ms / 0.5秒 / 10fps 都可以。",
                tags=("静图",),
                webui="to_gif",
            ),
            _c(
                "精灵图",
                "精灵图 [行x列] [时长] [边距]",
                "把序列图/雪碧图切开合成动图",
                aliases=("合成1gif", "合成2gif", "序列图合成"),
                detail="默认 6x6，按先行后列顺序取帧。",
                tags=("静图",),
                webui="sprite_sheet",
            ),
            _c(
                "多图合成",
                "多图合成 [每帧时长]",
                "把多张图按顺序合成一张动图",
                aliases=("多图合成gif", "图片合成gif"),
                detail="引用或一次发送多张图片，自动居中对齐到公共画布。",
                tags=("静图",),
                webui="multi_gif",
            ),
            _c(
                "拼图",
                "拼图 [横|竖|行x列] [间距]",
                "把多张图拼成一张长图或网格",
                aliases=("拼接", "长图"),
                detail="默认横向；间距 0~64，背景透明。",
                tags=("静图",),
                webui="collage",
            ),
            _c(
                "切图",
                "切图 [行x列] [边距]",
                "按网格切成多张小图",
                aliases=("裁剪", "网格切图", "九宫格"),
                detail="默认 6x6，写 3x3 就是九宫格；结果走合并转发。",
                tags=("静图",),
                webui="grid",
            ),
            _c(
                "导出精灵图",
                "导出精灵图 [列数]",
                "把动图逐帧铺成一张雪碧图",
                aliases=("雪碧图", "帧序列图"),
                detail="列数 1~12，默认按帧数自动开方取整。",
                tags=("动图",),
                webui="to_sprite",
            ),
            _c(
                "视频转动图",
                "视频转动图 [0-3秒] [fps 12] [缩放0.6]",
                "截取一段视频转成动图",
                aliases=("视频转gif",),
                detail="需要 imageio[ffmpeg]；单次时长与帧数都有上限保护。",
                tags=("视频",),
                webui=None,
            ),
            _c(
                "动图转视频",
                "动图转视频 [mp4|webm] [fps 20]",
                "把动图转成视频便于分享",
                aliases=("gif转mp4", "动图转mp4"),
                detail="有 ffmpeg 时直接流式转码，不经内存解帧；WebM 体积更小，MP4 兼容性更好。",
                tags=("动图",),
                webui=None,
            ),
            _c(
                "视频剪辑",
                "视频剪辑 [0-8秒] [缩放0.8] [静音]",
                "剪一段本地视频并重新压制",
                aliases=("视频截取", "剪视频", "视频转mp4", "剪辑视频"),
                detail=(
                    "默认保留音轨，写 静音 去掉；缩放 0.1~1；超出配置上限的时长会被截断。"
                    "关键帧定位后再解码，长片也能秒出。"
                ),
                tags=("视频",),
                webui=None,
            ),
        ),
    ),
    Category(
        key="meta",
        title="工具箱",
        icon="✧",
        blurb="速查卡片与主题",
        commands=(
            _c(
                "工具箱",
                "工具箱 [主题 名称]",
                "显示这张速查卡片",
                aliases=(
                    "gif工具箱",
                    "工具箱帮助",
                    "gif工具箱帮助",
                    "gif速查",
                    "动图速查",
                    "爱丽丝的GIF工具箱帮助",
                ),
                detail="写「工具箱 主题 极光」可临时换一套配色；「工具箱 主题」列出全部主题。",
                tags=("帮助",),
                webui=None,
            ),
        ),
    ),
)


def iter_commands() -> Iterator[Command]:
    """Yield every command in catalog order."""

    for category in CATEGORIES:
        yield from category.commands


def all_commands() -> tuple[Command, ...]:
    return tuple(iter_commands())


def command_count() -> int:
    return len(all_commands())


def category_count() -> int:
    return len(CATEGORIES)


_COMMAND_PREFIXES = "/!!#.。~～"


@lru_cache(maxsize=1)
def _trigger_index() -> dict[str, Command]:
    """Build a lowercase trigger -> command lookup table (first hit wins)."""

    index: dict[str, Command] = {}
    for command in iter_commands():
        for trigger in command.triggers:
            index.setdefault(trigger.strip().lower(), command)
    return index


def find_command(token: str) -> Command | None:
    """Look up a command by its name or any alias, ignoring case and command prefix."""

    needle = (token or "").strip().lstrip(_COMMAND_PREFIXES).strip().lower()
    if not needle:
        return None
    return _trigger_index().get(needle)


def duplicate_triggers() -> list[str]:
    """Return trigger words that are registered more than once.

    Used by the test-suite to guarantee the catalog never ships a collision.
    """

    seen: dict[str, int] = {}
    for command in iter_commands():
        for token in (command.name, *command.aliases):
            key = token.lower()
            seen[key] = seen.get(key, 0) + 1
    return sorted(token for token, count in seen.items() if count > 1)


def catalog_payload() -> dict[str, object]:
    """Serialise the catalog for the WebUI and the card renderers."""

    return {
        "command_count": command_count(),
        "category_count": category_count(),
        "categories": [
            {
                "key": category.key,
                "title": category.title,
                "icon": category.icon,
                "blurb": category.blurb,
                "commands": [
                    {
                        "name": command.name,
                        "usage": command.usage,
                        "summary": command.summary,
                        "aliases": list(command.aliases),
                        "detail": command.detail,
                        "tags": list(command.tags),
                        "webui": command.webui,
                    }
                    for command in category.commands
                ],
            }
            for category in CATEGORIES
        ],
    }


def plain_text_help(prefix: str = "/") -> str:
    """Render a dependency-free fallback listing used when every renderer fails."""

    lines = [f"爱丽丝的 GIF 工具箱 · {command_count()} 个指令 / {category_count()} 个分类", ""]
    for category in CATEGORIES:
        lines.append(f"{category.icon} {category.title} — {category.blurb}")
        for command in category.commands:
            alias = f"（{command.alias_text()}）" if command.aliases else ""
            lines.append(f"  {prefix}{command.usage}{alias} — {command.summary}")
        lines.append("")
    lines.append("发送图片/动图时引用它，或先发指令再发图都可以。")
    return "\n".join(lines).strip()
