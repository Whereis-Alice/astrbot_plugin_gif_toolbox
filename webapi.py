"""Backend service and HTTP handlers for the "GIF 工具箱" Dashboard page.

The module is split in two layers so the interesting part stays testable
without a running AstrBot instance:

`ToolboxService`
    Pure Python.  Owns the in-memory media session store and the operation
    registry, and speaks plain `dict` / `bytes`.
`ToolboxWebApi`
    Thin adapter that reads `astrbot.api.web.request`, calls the service and
    wraps results in JSON / binary responses.

Security notes
--------------
* `context.register_web_api` routes live behind the Dashboard's own
  authentication; there is no extra credential check here.  Anybody who can
  reach the Dashboard can reach these endpoints.
* No user-controlled path ever touches the filesystem.  Uploads and results are
  held in RAM inside a bounded store (TTL + entry count + total bytes) and are
  addressed by opaque random tokens.
* Remote fetching goes through `sources.assert_public_url`, which blocks
  private / loopback / link-local targets unless the operator opted in.
"""

from __future__ import annotations

import base64
import inspect
import json
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any
from urllib.parse import quote

from . import char_art, ffmpeg_ops, fonts, media_effects, media_ops, render_gate
from .cards import theme_keys, themes_payload
from .catalog import catalog_payload
from .media_ops import MediaOperationError, MediaOptions
from .settings import RuntimeSettings

PLUGIN_NAME = "astrbot_plugin_gif_toolbox"
PAGE_NAME = "toolbox"

def _declared_version() -> str:
    """Version string from metadata.yaml, without the leading "v".

    Read from disk instead of importing ``main`` (which imports this module)
    so the WebUI can never advertise a stale version.
    """
    import pathlib

    try:
        text = (pathlib.Path(__file__).resolve().parent / "metadata.yaml").read_text(
            encoding="utf-8"
        )
    except OSError:
        return "0.0.0"
    for line in text.splitlines():
        if not line.startswith("version:"):
            continue
        value = line.split(":", 1)[1].strip().strip("\"'")
        if value:
            return value.lstrip("vV")
    return "0.0.0"


PLUGIN_VERSION = _declared_version()

PREVIEW_MAX_SIDE = 720
PREVIEW_FRAME_SIDE = 132
PREVIEW_FRAME_LIMIT = 120
# 小素材原字节直出的门槛：动图能保住原始帧率和调色板，也不占多少 DOM。
PREVIEW_PASSTHROUGH_BYTES = 1_400_000
# 重编码预览的硬上限。这个数字必须和交给 encode_animation 的 max_output_bytes
# 保持一致：早期版本对内部阶梯给了 12 MB 预算、却在外面按 4.5 MB 判定失败，
# 于是所有偏大的动图都在"编码成功但被调用方拒收"后退化成静态首帧 —— 这就是
# WebUI 里 GIF 不会动的根因。
PREVIEW_MAX_BYTES = 1_800_000
# 预览最大只在 480 px 的缩略图 / 成品面板里出现，没必要按 720 起步；
# 想看原画质走 `GET download?token=`。
PREVIEW_ANIM_SIDE = 480
# 预览不需要完整帧数，抽帧既能压体积也能显著缩短编码耗时。
PREVIEW_MAX_FRAMES = 48
PREVIEW_MIN_SIDE = 200
# 抽帧后的总像素预算（帧数 x 宽 x 高），超了就先降边长再交给编码器。
PREVIEW_PIXEL_BUDGET = 9_000_000
MAX_CHAIN_LENGTH = 12
MAX_COMPOSE_ITEMS = 24
TOKEN_BYTES = 12

_MIME_BY_FORMAT = {
    "GIF": "image/gif",
    "APNG": "image/apng",
    "WEBP": "image/webp",
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "MP4": "video/mp4",
    "TXT": "text/plain; charset=utf-8",
}
_EXT_BY_FORMAT = {
    "GIF": "gif",
    "APNG": "png",
    "WEBP": "webp",
    "PNG": "png",
    "JPEG": "jpg",
    "MP4": "mp4",
    "TXT": "txt",
}

ANIMATION_FORMATS = ("GIF", "APNG", "WEBP")
STATIC_FORMATS = ("PNG", "JPEG", "WEBP")


class ToolboxWebError(Exception):
    """User-facing error carrying an HTTP status code."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Operation registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParamSpec:
    """One editable knob rendered by the page as a form control."""

    key: str
    label: str
    kind: str = "float"  # float | int | bool | text | choice | color | textarea | font
    default: Any = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    choices: tuple[tuple[str, str], ...] = ()
    placeholder: str = ""
    hint: str = ""

    def payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
        }
        if self.minimum is not None:
            data["min"] = self.minimum
        if self.maximum is not None:
            data["max"] = self.maximum
        if self.step is not None:
            data["step"] = self.step
        if self.choices:
            data["choices"] = [
                {"value": value, "label": label} for value, label in self.choices
            ]
        if self.placeholder:
            data["placeholder"] = self.placeholder
        if self.hint:
            data["hint"] = self.hint
        return data


@dataclass(frozen=True)
class OpSpec:
    """A single pipeline step exposed to the page."""

    key: str
    label: str
    category: str
    summary: str
    kind: str = "single"  # single | text | split | compose
    animated_only: bool = False
    params: tuple[ParamSpec, ...] = ()

    def payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "category": self.category,
            "summary": self.summary,
            "kind": self.kind,
            "animated_only": self.animated_only,
            "params": [param.payload() for param in self.params],
        }


def _choice(*pairs: tuple[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(pairs)


_CAPTION_LAYOUT_CHOICES = _choice(
    ("inline", "内嵌描边"),
    ("plate", "圆角底板"),
    ("shade", "渐隐遮罩"),
    ("band", "外挂色带"),
)

_POSITION_CHOICES = _choice(
    ("bottom", "底部"),
    ("top", "顶部"),
    ("center", "居中"),
    ("top_left", "左上"),
    ("top_right", "右上"),
    ("bottom_left", "左下"),
    ("bottom_right", "右下"),
    ("tile", "平铺"),
)
_ANCHOR_CHOICES = _choice(
    ("center", "居中"),
    ("top", "上"),
    ("bottom", "下"),
    ("left", "左"),
    ("right", "右"),
    ("top_left", "左上"),
    ("top_right", "右上"),
    ("bottom_left", "左下"),
    ("bottom_right", "右下"),
)
_DEWHITE_SCOPE_CHOICES = _choice(
    ("edge", "只抠外围"),
    ("all", "全图抠白"),
)
_RAMP_CHOICES = _choice(
    ("standard", "标准"),
    ("dense", "精细"),
    ("blocks", "方块"),
    ("minimal", "极简"),
)

OPS: tuple[OpSpec, ...] = (
    # -- tempo ---------------------------------------------------------------
    OpSpec(
        "speed",
        "调速",
        "tempo",
        "按倍率整体加快或放慢播放",
        animated_only=True,
        params=(
            ParamSpec("factor", "倍率", "float", 2.0, 0.1, 20.0, 0.1,
                      hint="大于 1 变快，小于 1 变慢"),
            ParamSpec("allow_frame_drop", "允许抽帧", "bool", False,
                      hint="倍率过高时丢弃多余帧，避免触及帧间隔下限"),
        ),
    ),
    OpSpec("reverse", "倒放", "tempo", "把帧顺序整体反转", animated_only=True),
    OpSpec(
        "boomerang",
        "回旋",
        "tempo",
        "正序接倒序，做成无缝往复动图",
        animated_only=True,
    ),
    OpSpec(
        "drop_frames",
        "抽帧",
        "tempo",
        "每 N 帧保留 1 帧，明显减小体积",
        animated_only=True,
        params=(
            ParamSpec("keep_every", "间隔", "int", 2, 2, 12, 1),
            ParamSpec("keep_duration", "保持总时长", "bool", True),
        ),
    ),
    OpSpec(
        "interpolate",
        "补帧",
        "tempo",
        "在相邻帧之间插入渐变过渡帧",
        animated_only=True,
        params=(ParamSpec("factor", "倍数", "int", 2, 2, 4, 1),),
    ),
    OpSpec(
        "loop",
        "定循环",
        "tempo",
        "设置循环次数，0 表示无限",
        animated_only=True,
        params=(ParamSpec("loop", "次数", "int", 0, 0, 1000, 1),),
    ),
    # -- edit ----------------------------------------------------------------
    OpSpec(
        "crop",
        "裁剪",
        "edit",
        "按比例、目标尺寸或边距裁掉画面",
        params=(
            ParamSpec("mode", "方式", "choice", "ratio",
                      choices=_choice(("ratio", "按比例"), ("size", "按尺寸"),
                                      ("margin", "按边距"))),
            ParamSpec("ratio", "比例", "text", "16:9", placeholder="16:9"),
            ParamSpec("width", "宽", "int", 640, 1, 8192, 1),
            ParamSpec("height", "高", "int", 480, 1, 8192, 1),
            ParamSpec("margins", "边距", "text", "20",
                      placeholder="20 或 上,右,下,左"),
            ParamSpec("anchor", "位置", "choice", "center", choices=_ANCHOR_CHOICES),
        ),
    ),
    OpSpec(
        "trim",
        "截取",
        "edit",
        "掐头去尾或只保留指定帧区间",
        animated_only=True,
        params=(
            ParamSpec("mode", "方式", "choice", "range",
                      choices=_choice(("range", "保留区间"), ("drop", "掐头去尾"))),
            ParamSpec("start", "起始帧", "int", 1, 1, 100000, 1),
            ParamSpec("end", "结束帧", "int", 20, 1, 100000, 1),
            ParamSpec("drop_first", "去掉开头", "int", 0, 0, 100000, 1),
            ParamSpec("drop_last", "去掉结尾", "int", 0, 0, 100000, 1),
        ),
    ),
    OpSpec(
        "shrink",
        "瘦身",
        "edit",
        "在保画质前提下压到目标体积",
        animated_only=True,
        params=(ParamSpec("target_mb", "目标体积 (MB)", "float", 2.0, 0.1, 32.0, 0.1),),
    ),
    OpSpec(
        "palette",
        "调色板",
        "edit",
        "用全局调色板重绘动图，去色带更干净",
        animated_only=True,
        params=(
            ParamSpec("dither", "抖动", "choice", "bayer",
                      choices=ffmpeg_ops.DITHER_CHOICES,
                      hint="有序网点最快最小，细腻扩散画质最好"),
            ParamSpec("colors", "色数", "int", 256, 8, 256, 8),
            ParamSpec("scope", "统计范围", "choice", "diff",
                      choices=ffmpeg_ops.PALETTE_SCOPE_CHOICES),
        ),
    ),
    OpSpec(
        "convert",
        "转格式",
        "edit",
        "在动图与静图格式之间互转",
        params=(
            ParamSpec("format", "目标格式", "choice", "GIF",
                      choices=_choice(("GIF", "GIF"), ("APNG", "APNG"),
                                      ("WEBP", "WebP"), ("PNG", "PNG"),
                                      ("JPEG", "JPEG"))),
        ),
    ),
    OpSpec("inspect", "信息", "edit", "查看尺寸、帧数、帧时长与体积", kind="text"),
    OpSpec(
        "decompose",
        "分解",
        "edit",
        "把动图拆成逐帧静图",
        kind="split",
        animated_only=True,
        params=(ParamSpec("frames", "帧号", "text", "", placeholder="留空=全部，或 1,3,5 / 2-8"),),
    ),
    # -- transform -----------------------------------------------------------
    OpSpec("invert", "反色", "transform", "颜色取反做成负片"),
    OpSpec("rotate_cw", "顺时针", "transform", "顺时针旋转 90 度"),
    OpSpec("rotate_ccw", "逆时针", "transform", "逆时针旋转 90 度"),
    OpSpec(
        "rotate",
        "旋转",
        "transform",
        "按任意角度旋转并自动扩边",
        params=(
            ParamSpec("angle", "角度", "float", 15.0, -360.0, 360.0, 1.0,
                      hint="正数为顺时针"),
            ParamSpec("background", "背景色", "color", "#00000000"),
        ),
    ),
    OpSpec("flip_h", "左右翻转", "transform", "水平镜像"),
    OpSpec("flip_v", "上下翻转", "transform", "垂直镜像"),
    OpSpec("mirror_left", "左对称", "transform", "保留左半边镜像成整张"),
    OpSpec("mirror_right", "右对称", "transform", "保留右半边镜像成整张"),
    OpSpec("mirror_top", "上对称", "transform", "保留上半边镜像成整张"),
    OpSpec("mirror_bottom", "下对称", "transform", "保留下半边镜像成整张"),
    OpSpec(
        "scale",
        "缩放",
        "transform",
        "按倍数或目标尺寸重设大小",
        params=(
            ParamSpec("mode", "方式", "choice", "ratio",
                      choices=_choice(("ratio", "按倍数"), ("width", "按宽度"),
                                      ("height", "按高度"), ("size", "按尺寸"))),
            ParamSpec("ratio", "倍数", "float", 0.5, 0.05, 8.0, 0.05),
            ParamSpec("width", "宽", "int", 480, 1, 8192, 1),
            ParamSpec("height", "高", "int", 480, 1, 8192, 1),
        ),
    ),
    # -- filter --------------------------------------------------------------
    OpSpec(
        "line_art",
        "线稿",
        "filter",
        "边缘检测转白底线稿",
        params=(ParamSpec("contrast", "强度", "float", 3.0, 1.0, 6.0, 0.1),),
    ),
    OpSpec(
        "age",
        "做旧",
        "filter",
        "模拟表情包反复转发的包浆效果",
        params=(ParamSpec("times", "次数", "int", 6, 1, 30, 1),),
    ),
    OpSpec("grayscale", "黑白", "filter", "转灰度并保留透明通道"),
    OpSpec(
        "sepia",
        "怀旧",
        "filter",
        "褐调泛黄的复古滤镜",
        params=(ParamSpec("strength", "强度", "float", 1.0, 0.1, 1.0, 0.05),),
    ),
    OpSpec(
        "blur",
        "模糊",
        "filter",
        "高斯模糊",
        params=(ParamSpec("radius", "半径", "float", 4.0, 0.4, 30.0, 0.2),),
    ),
    OpSpec(
        "pixelate",
        "像素化",
        "filter",
        "马赛克块状化",
        params=(ParamSpec("block", "块大小", "int", 12, 2, 96, 1),),
    ),
    OpSpec(
        "sharpen",
        "锐化",
        "filter",
        "增强边缘细节",
        params=(ParamSpec("strength", "强度", "float", 2.0, 0.1, 6.0, 0.1),),
    ),
    OpSpec(
        "adjust",
        "调色",
        "filter",
        "微调亮度、对比度与饱和度",
        params=(
            ParamSpec("brightness", "亮度", "float", 1.0, 0.0, 3.0, 0.05),
            ParamSpec("contrast", "对比度", "float", 1.0, 0.0, 3.0, 0.05),
            ParamSpec("saturation", "饱和度", "float", 1.0, 0.0, 3.0, 0.05),
            ParamSpec("sharpness", "清晰度", "float", 1.0, 0.0, 3.0, 0.05),
        ),
    ),
    OpSpec(
        "posterize",
        "色阶",
        "filter",
        "压缩色彩位深做出海报感",
        params=(ParamSpec("bits", "位深", "int", 3, 1, 7, 1),),
    ),
    OpSpec(
        "vignette",
        "暗角",
        "filter",
        "四周压暗聚焦主体",
        params=(ParamSpec("strength", "强度", "float", 0.6, 0.1, 1.0, 0.05),),
    ),
    OpSpec(
        "scanline",
        "扫描线",
        "filter",
        "叠加 CRT 扫描线",
        params=(ParamSpec("strength", "强度", "float", 0.5, 0.05, 1.0, 0.05),),
    ),
    OpSpec(
        "glitch",
        "故障",
        "filter",
        "RGB 错位与扫描线的赛博故障风",
        params=(
            ParamSpec("intensity", "强度", "int", 5, 1, 10, 1),
            ParamSpec("seed", "随机种子", "int", 0, 0, 999999, 1),
        ),
    ),
    OpSpec("emboss", "浮雕", "filter", "浮雕压花质感"),
    OpSpec(
        "border",
        "描边",
        "filter",
        "给画面加一圈纯色边框",
        params=(
            ParamSpec("width", "粗细", "int", 8, 1, 200, 1),
            ParamSpec("color", "颜色", "color", "#ffffffff"),
        ),
    ),
    OpSpec(
        "rounded",
        "圆角",
        "filter",
        "把四角磨圆并透明化",
        params=(ParamSpec("percent", "圆角比例", "int", 18, 1, 50, 1),),
    ),
    OpSpec("circle", "裁圆", "filter", "裁成正圆头像，边缘透明"),
    OpSpec(
        "dewhite",
        "抠白",
        "filter",
        "把白底背景抠成透明，保留浅色主体",
        params=(
            ParamSpec(
                "tolerance", "容差", "int", 24, 0, 90, 1,
                hint="越大越激进；白底发灰或偏色时往上加",
            ),
            ParamSpec(
                "scope", "范围", "choice", "edge",
                choices=_DEWHITE_SCOPE_CHOICES,
                hint="只抠外围＝白袜白发等主体内部的白色不会被打洞",
            ),
            ParamSpec("despill", "去白边", "bool", True),
            ParamSpec("feather", "边缘羽化", "int", 1, 0, 6, 1),
        ),
    ),
    # -- text ----------------------------------------------------------------
    OpSpec(
        "caption",
        "配字",
        "text",
        "加带描边的表情包字幕",
        params=(
            ParamSpec("text", "文字", "textarea", "", placeholder="想说的话"),
            ParamSpec("position", "位置", "choice", "bottom",
                      choices=_POSITION_CHOICES[:3]),
            ParamSpec("layout", "排版", "choice", "inline",
                      choices=_CAPTION_LAYOUT_CHOICES),
            ParamSpec("color", "文字颜色", "color", "#ffffffff"),
            ParamSpec("stroke_color", "描边颜色", "color", "#000000ff"),
            ParamSpec("size_ratio", "字号比例", "float", 0.12, 0.04, 0.4, 0.01),
            ParamSpec("plate_color", "底板颜色", "color", "#101014ff"),
            ParamSpec("plate_opacity", "底板不透明度", "int", 70, 0, 100, 1),
            ParamSpec("font", "字体", "font", "", placeholder="留空＝自动挑选",
                      hint="可选系统字体，或粘贴 assets/fonts 里的文件名与字体直链"),
        ),
    ),
    OpSpec(
        "watermark",
        "水印",
        "text",
        "打半透明水印，可斜向平铺",
        params=(
            ParamSpec("text", "文字", "text", "", placeholder="署名或频道号"),
            ParamSpec("position", "位置", "choice", "bottom_right",
                      choices=_POSITION_CHOICES),
            ParamSpec("opacity", "透明度", "int", 45, 5, 100, 1),
            ParamSpec("color", "颜色", "color", "#ffffffff"),
            ParamSpec("size_ratio", "字号比例", "float", 0.06, 0.02, 0.3, 0.01),
            ParamSpec("font", "字体", "font", "", placeholder="留空＝自动挑选",
                      hint="可选系统字体，或粘贴 assets/fonts 里的文件名与字体直链"),
        ),
    ),
    OpSpec(
        "char_art",
        "字符画",
        "text",
        "转成 ASCII 字符画图片",
        params=(
            ParamSpec("columns", "宽度（列）", "int", 80, 16, 220, 1),
            ParamSpec("ramp", "字符集", "choice", "standard", choices=_RAMP_CHOICES),
            ParamSpec("colored", "彩色", "bool", False),
            ParamSpec("invert", "反相", "bool", False),
            ParamSpec("ink", "字符颜色", "color", "#ecf0f8ff"),
            ParamSpec("background", "背景色", "color", "#0c0e14ff"),
        ),
    ),
    OpSpec(
        "char_text",
        "字符文本",
        "text",
        "直接输出可复制的字符画文本",
        kind="text",
        params=(
            ParamSpec("columns", "宽度（列）", "int", 60, 16, 90, 1),
            ParamSpec("ramp", "字符集", "choice", "standard", choices=_RAMP_CHOICES),
            ParamSpec("invert", "反相", "bool", False),
        ),
    ),
    # -- compose -------------------------------------------------------------
    OpSpec(
        "to_gif",
        "转动图",
        "compose",
        "把静图包装成真正的动图",
        params=(
            ParamSpec("duration", "每帧时长 (ms)", "int", 100, 20, 5000, 10),
            ParamSpec("frames", "帧数", "int", 6, 2, 200, 1),
        ),
    ),
    OpSpec(
        "sprite_sheet",
        "精灵图转动图",
        "compose",
        "把序列图/雪碧图切分后合成动图",
        params=(
            ParamSpec("rows", "行", "int", 2, 1, 40, 1),
            ParamSpec("columns", "列", "int", 4, 1, 40, 1),
            ParamSpec("duration", "每帧时长 (ms)", "int", 100, 20, 5000, 10),
            ParamSpec("margins", "边距", "text", "0", placeholder="0 或 上,右,下,左"),
        ),
    ),
    OpSpec(
        "to_sprite",
        "导出精灵图",
        "compose",
        "把动图逐帧铺成一张雪碧图",
        animated_only=True,
        params=(ParamSpec("columns", "列数", "int", 0, 0, 40, 1,
                          hint="0 表示自动接近正方形"),),
    ),
    OpSpec("to_video", "转视频", "compose", "把动图转成视频便于分享",
           animated_only=True,
           params=(
               ParamSpec("container", "容器", "choice", "mp4",
                         choices=_choice(("mp4", "MP4 / H.264"), ("webm", "WebM / VP9"))),
               ParamSpec("fps", "帧率", "int", 0, 0, 60, 1, hint="0 表示沿用原速"),
           )),
    OpSpec(
        "grid",
        "切图",
        "compose",
        "按网格切成多张小图",
        kind="split",
        params=(
            ParamSpec("rows", "行", "int", 3, 1, 12, 1),
            ParamSpec("columns", "列", "int", 3, 1, 12, 1),
            ParamSpec("margins", "边距", "text", "0", placeholder="0 或 上,右,下,左"),
        ),
    ),
    OpSpec(
        "multi_gif",
        "多图合成",
        "compose",
        "把多张图按顺序合成一张动图",
        kind="compose",
        params=(ParamSpec("duration", "每帧时长 (ms)", "int", 400, 20, 5000, 10),),
    ),
    OpSpec(
        "collage",
        "拼图",
        "compose",
        "把多张图拼成一张长图或网格",
        kind="compose",
        params=(
            ParamSpec("layout", "布局", "choice", "auto",
                      choices=_choice(("auto", "自动"), ("row", "横排"),
                                      ("column", "竖排"), ("grid", "网格"))),
            ParamSpec("rows", "行", "int", 2, 1, 12, 1),
            ParamSpec("columns", "列", "int", 2, 1, 12, 1),
            ParamSpec("gap", "间距", "int", 0, 0, 120, 1),
            ParamSpec("background", "底色", "color", "#ffffffff"),
        ),
    ),
)

OPS_BY_KEY: dict[str, OpSpec] = {spec.key: spec for spec in OPS}

_EFFECT_OPS = frozenset(media_effects.effect_keys())

#: Display names for the font buckets returned by :mod:`fonts`, in picker order.
FONT_SOURCE_LABELS: dict[str, str] = {
    "bundled": "插件内置",
    "downloaded": "已下载",
    "astrbot": "AstrBot 自带",
    "curated": "推荐字体",
    "system": "系统字体",
}


# ---------------------------------------------------------------------------
# Session store
# ---------------------------------------------------------------------------


@dataclass
class MediaSession:
    """One in-memory media blob addressable by an opaque token."""

    token: str
    data: bytes
    media_format: str
    width: int
    height: int
    frames: int
    animated: bool
    name: str
    created_at: float = field(default_factory=time.monotonic)
    note: str = ""
    origin: str = "upload"
    # 缩略图缓存：素材字节不可变，data URL 只需要算一次。素材库列表会为
    # 每个条目取一次预览，没有缓存的话每次刷新都要把整份动图重新缩放编码。
    preview_cache: str | None = field(default=None, repr=False, compare=False)
    # 预览是否已经退化成静态帧。动图退化后前端需要显式提示"点开看动效"，
    # 否则用户只会以为工具箱把动图弄坏了。
    preview_static: bool = field(default=False, repr=False, compare=False)

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def mime(self) -> str:
        return _MIME_BY_FORMAT.get(self.media_format, "application/octet-stream")

    @property
    def filename(self) -> str:
        extension = _EXT_BY_FORMAT.get(self.media_format, "bin")
        return f"{self.name}.{extension}"

    def payload(self, *, preview: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "token": self.token,
            "format": self.media_format,
            "mime": self.mime,
            "width": self.width,
            "height": self.height,
            "frames": self.frames,
            "animated": self.animated,
            "size": self.size,
            "name": self.name,
            "filename": self.filename,
            "note": self.note,
            "origin": self.origin,
        }
        if preview is not None:
            data["preview"] = preview
            data["preview_static"] = bool(self.animated and self.preview_static)
        return data


class SessionStore:
    """Bounded LRU store: entry count, total bytes and per-entry TTL."""

    def __init__(
        self,
        *,
        max_bytes: int = 96 * 1024 * 1024,
        max_entries: int = 64,
        ttl_seconds: float = 1800.0,
    ) -> None:
        self._items: OrderedDict[str, MediaSession] = OrderedDict()
        self._total = 0
        self.max_bytes = max(1024 * 1024, int(max_bytes))
        self.max_entries = max(4, int(max_entries))
        self.ttl_seconds = max(60.0, float(ttl_seconds))

    def configure(self, *, max_bytes: int | None = None,
                  ttl_seconds: float | None = None) -> None:
        if max_bytes:
            self.max_bytes = max(1024 * 1024, int(max_bytes))
        if ttl_seconds:
            self.ttl_seconds = max(60.0, float(ttl_seconds))
        self._evict()

    def _drop(self, token: str) -> None:
        item = self._items.pop(token, None)
        if item is not None:
            self._total -= item.size

    def _expire(self) -> None:
        now = time.monotonic()
        stale = [
            token
            for token, item in self._items.items()
            if now - item.created_at > self.ttl_seconds
        ]
        for token in stale:
            self._drop(token)

    def _evict(self) -> None:
        self._expire()
        while self._items and (
            self._total > self.max_bytes or len(self._items) > self.max_entries
        ):
            self._items.popitem(last=False)
            self._total = sum(item.size for item in self._items.values())

    def put(self, session: MediaSession) -> MediaSession:
        self._drop(session.token)
        self._items[session.token] = session
        self._total += session.size
        self._evict()
        return session

    def get(self, token: str) -> MediaSession:
        self._expire()
        item = self._items.get(token)
        if item is None:
            raise ToolboxWebError("素材已过期，请重新上传", status_code=404)
        self._items.move_to_end(token)
        return item

    def remove(self, token: str) -> bool:
        existed = token in self._items
        self._drop(token)
        return existed

    def clear(self) -> int:
        count = len(self._items)
        self._items.clear()
        self._total = 0
        return count

    def sessions(self) -> list[MediaSession]:
        """当前存活的素材，最近使用的排在最前（与前端素材库顺序一致）。"""

        self._expire()
        return list(reversed(self._items.values()))

    def stats(self) -> dict[str, Any]:
        self._expire()
        return {
            "entries": len(self._items),
            "bytes": self._total,
            "max_bytes": self.max_bytes,
            "max_entries": self.max_entries,
            "ttl_seconds": self.ttl_seconds,
        }


# ---------------------------------------------------------------------------
# Parameter coercion
# ---------------------------------------------------------------------------


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().casefold()
    if text in {"1", "true", "yes", "on", "是", "开"}:
        return True
    if text in {"0", "false", "no", "off", "否", "关", ""}:
        return False
    return default


def _as_number(value: Any, spec: ParamSpec) -> float | int | None:
    if value is None or value == "":
        value = spec.default
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ToolboxWebError(f"{spec.label} 需要是数字") from None
    if spec.minimum is not None:
        number = max(float(spec.minimum), number)
    if spec.maximum is not None:
        number = min(float(spec.maximum), number)
    return round(number) if spec.kind == "int" else number


def _as_color(value: Any, default: str) -> tuple[int, int, int, int]:
    from .parsing import parse_color

    fallback = _hex_to_rgba(default)
    text = str(value or "").strip()
    if not text:
        return fallback
    if text.startswith("#"):
        try:
            return _hex_to_rgba(text)
        except ValueError:
            return fallback
    return parse_color(text, fallback)


def _hex_to_rgba(value: str) -> tuple[int, int, int, int]:
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) == 6:
        text += "ff"
    if len(text) != 8:
        raise ValueError(f"invalid colour: {value}")
    return (
        int(text[0:2], 16),
        int(text[2:4], 16),
        int(text[4:6], 16),
        int(text[6:8], 16),
    )


def coerce_params(spec: OpSpec, raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and clamp submitted parameters against `spec`."""

    raw = raw or {}
    if not isinstance(raw, Mapping):
        raise ToolboxWebError("参数格式不正确")
    values: dict[str, Any] = {}
    for param in spec.params:
        value = raw.get(param.key)
        if param.kind == "bool":
            values[param.key] = _as_bool(value, bool(param.default))
        elif param.kind in {"int", "float"}:
            values[param.key] = _as_number(value, param)
        elif param.kind == "color":
            values[param.key] = _as_color(value, str(param.default or "#00000000"))
        elif param.kind == "choice":
            allowed = {choice for choice, _ in param.choices}
            text = str(value or "").strip()
            values[param.key] = text if text in allowed else str(param.default or "")
        else:
            text = "" if value is None else str(value)
            if len(text) > 2000:
                raise ToolboxWebError(f"{param.label} 太长了")
            values[param.key] = text.strip() if param.kind in {"text", "font"} else text
    return values


def _margins(value: Any) -> tuple[int, int, int, int]:
    text = str(value or "0").strip()
    if not text:
        return (0, 0, 0, 0)
    parts = [chunk.strip() for chunk in text.replace("，", ",").split(",") if chunk.strip()]
    try:
        numbers = [max(0, int(float(chunk))) for chunk in parts]
    except ValueError:
        raise ToolboxWebError("边距只能填数字，例如 20 或 10,20,10,20") from None
    if not numbers:
        return (0, 0, 0, 0)
    if len(numbers) == 1:
        return (numbers[0],) * 4
    if len(numbers) == 2:
        return (numbers[0], numbers[1], numbers[0], numbers[1])
    if len(numbers) == 3:
        return (numbers[0], numbers[1], numbers[2], numbers[1])
    return (numbers[0], numbers[1], numbers[2], numbers[3])


def _ratio(value: Any) -> tuple[int, int]:
    text = str(value or "").strip().replace("：", ":").replace("x", ":").replace("×", ":")
    parts = [chunk for chunk in text.split(":") if chunk.strip()]
    if len(parts) != 2:
        raise ToolboxWebError("比例格式应为 16:9")
    try:
        width, height = (max(1, int(float(chunk))) for chunk in parts)
    except ValueError:
        raise ToolboxWebError("比例格式应为 16:9") from None
    return width, height


def _frame_indices(value: Any, *, limit: int) -> list[int] | None:
    text = str(value or "").strip()
    if not text:
        return None
    indices: list[int] = []
    for chunk in text.replace("，", ",").replace("、", ",").split(","):
        token = chunk.strip().replace("~", "-").replace("到", "-")
        if not token:
            continue
        if "-" in token.lstrip("-"):
            head, _, tail = token.partition("-")
            try:
                start, end = int(head), int(tail)
            except ValueError:
                raise ToolboxWebError("帧号格式应为 1,3,5 或 2-8") from None
            if start > end:
                start, end = end, start
            indices.extend(range(start - 1, end))
        else:
            try:
                indices.append(int(token) - 1)
            except ValueError:
                raise ToolboxWebError("帧号格式应为 1,3,5 或 2-8") from None
    unique = sorted({index for index in indices if 0 <= index < limit})
    if not unique:
        raise ToolboxWebError("没有有效的帧号")
    return unique


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

StateLoader = Callable[[], Awaitable[Mapping[str, Any] | None]]
StateSaver = Callable[[Mapping[str, Any]], Awaitable[None]]
CardRenderer = Callable[[str], bytes]


def probe_media(data: bytes) -> tuple[str, int, int, int, bool]:
    """Return `(format, width, height, frames, animated)` for a media blob."""

    if data[:4] == b"\x00\x00\x00\x18" or data[4:8] == b"ftyp":
        return "MP4", 0, 0, 0, True
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as image:
            raw_format = (image.format or "PNG").upper()
            width, height = image.size
            frames = int(getattr(image, "n_frames", 1) or 1)
    except Exception:
        raise ToolboxWebError("这个文件不像图片或动图") from None
    if raw_format == "PNG" and frames > 1:
        raw_format = "APNG"
    if raw_format not in _MIME_BY_FORMAT:
        raw_format = "PNG"
    return raw_format, width, height, frames, frames > 1


def _data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


class ToolboxService:
    """Media pipeline behind the Dashboard page.

    The service never touches the filesystem: every blob lives in
    :class:`SessionStore` and is addressed by an opaque token.
    """

    def __init__(
        self,
        *,
        settings_provider: Callable[[], RuntimeSettings],
        card_renderer: CardRenderer | None = None,
        state_loader: StateLoader | None = None,
        state_saver: StateSaver | None = None,
        url_fetcher: Callable[[str], Awaitable[bytes]] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._card_renderer = card_renderer
        self._state_loader = state_loader
        self._state_saver = state_saver
        self._url_fetcher = url_fetcher
        self.store = SessionStore()

    # -- helpers ----------------------------------------------------------
    @property
    def settings(self) -> RuntimeSettings:
        return self._settings_provider()

    def _options(self) -> MediaOptions:
        return self.settings.media_options()

    def _sync_limits(self) -> RuntimeSettings:
        settings = self.settings
        self.store.configure(
            max_bytes=settings.webui_session_bytes,
            ttl_seconds=settings.webui_session_ttl_seconds,
        )
        return settings

    def _animation_format(self, session: MediaSession | None = None) -> str:
        settings = self.settings
        if (
            session is not None
            and session.animated
            and session.media_format in ANIMATION_FORMATS
        ):
            return session.media_format
        return settings.animation_output_format

    def adopt(
        self,
        data: bytes,
        *,
        name: str,
        note: str = "",
        origin: str = "upload",
    ) -> MediaSession:
        """Register a blob and return its session record."""

        settings = self._sync_limits()
        if not data:
            raise ToolboxWebError("文件是空的")
        if len(data) > settings.max_input_bytes:
            limit = settings.max_input_bytes / (1024 * 1024)
            raise ToolboxWebError(f"文件超过 {limit:.0f} MB 上限", status_code=413)
        media_format, width, height, frames, animated = probe_media(data)
        session = MediaSession(
            token=secrets.token_urlsafe(TOKEN_BYTES),
            data=data,
            media_format=media_format,
            width=width,
            height=height,
            frames=frames,
            animated=animated,
            name=_safe_name(name),
            note=note,
            origin=origin,
        )
        return self.store.put(session)

    def preview(self, session: MediaSession) -> str | None:
        """Build a data URL small enough to embed in the page (cached)."""

        if session.preview_cache is None:
            session.preview_cache = self._build_preview(session) or ""
        return session.preview_cache or None

    def _preview_budget(self, session: MediaSession) -> tuple[int, int]:
        """Pick (max_side, max_frames) so an animated preview can actually fit.

        源图短于 PREVIEW_MAX_SIDE 时缩放是空操作，光靠 ratio 永远压不下体积；
        所以这里按"抽帧后的总像素"反推边长，让重编码从一个现实的尺寸起步。
        """

        largest = max(session.width, session.height)
        if not session.animated:
            return max(PREVIEW_MIN_SIDE, min(PREVIEW_MAX_SIDE, largest or PREVIEW_MAX_SIDE)), 1
        side = min(PREVIEW_ANIM_SIDE, largest) if largest > 0 else PREVIEW_ANIM_SIDE
        kept = max(1, min(session.frames or 1, PREVIEW_MAX_FRAMES))
        while side > PREVIEW_MIN_SIDE and kept * side * side > PREVIEW_PIXEL_BUDGET:
            side = max(PREVIEW_MIN_SIDE, int(side * 0.8))
        return side, kept

    def _build_preview(self, session: MediaSession) -> str | None:
        session.preview_static = False
        if session.media_format == "MP4":
            return _data_url(session.mime, session.data) if session.size <= 6_000_000 else None
        largest = max(session.width, session.height)
        # 够小的素材直接原字节内嵌：动图保持原始帧率、原始调色板，最好看也最快。
        if session.size <= PREVIEW_PASSTHROUGH_BYTES and largest <= PREVIEW_MAX_SIDE * 1.5:
            return _data_url(session.mime, session.data)

        side, max_frames = self._preview_budget(session)
        options = MediaOptions(
            max_side=side,
            max_frames=max_frames,
            gif_max_colors=self._options().gif_max_colors,
            # 预算必须等于外层判定阈值，否则 encode_animation 的降级阶梯
            # 会以为自己已经达标，压根不会继续往下压。
            max_output_bytes=PREVIEW_MAX_BYTES,
        )
        # `media_effects._scale` 只认 ratio / width / height —— 光传 max_side 会直接
        # 抛 MediaOperationError。真正的降边长由 options.max_side 在解帧时完成，
        # 这里的 ratio 只保留"不放大"语义。
        ratio = min(1.0, side / largest) if largest > 0 else 1.0
        scaled: bytes | None = None
        try:
            scaled, _ = media_effects.apply_frame_effect(
                session.data,
                "scale",
                {"ratio": ratio, "max_side": side},
                options,
                output_format=session.media_format
                if session.media_format in ANIMATION_FORMATS
                else None,
                static_format="PNG",
                # The size checks below own the fallback decision, so take the
                # oversized bytes instead of an exception here.
                over_budget="allow",
            )
        except (MediaOperationError, OSError, ValueError):
            scaled = None
        if scaled is not None and len(scaled) > PREVIEW_MAX_BYTES and session.animated:
            # 阶梯跑完还是超预算：再来一轮更狠的（半边长 + 半帧数 + 96 色）。
            scaled = self._retry_animated_preview(session, side, max_frames)
        if scaled is None or len(scaled) > PREVIEW_MAX_BYTES:
            # 实在编不出动图才退化成首帧静态图，并且打上标记让前端提示用户。
            session.preview_static = session.animated
            return self._still_preview(session)
        mime = _MIME_BY_FORMAT.get(
            "PNG" if not session.animated else session.media_format, "image/png"
        )
        return _data_url(mime, scaled)

    def _retry_animated_preview(
        self,
        session: MediaSession,
        side: int,
        max_frames: int,
    ) -> bytes | None:
        """Second, more aggressive pass: keep motion instead of falling back to a still."""

        retry_side = max(PREVIEW_MIN_SIDE, int(side * 0.6))
        retry_frames = max(8, min(max_frames, 24))
        options = MediaOptions(
            max_side=retry_side,
            max_frames=retry_frames,
            gif_max_colors=min(self._options().gif_max_colors, 96),
            max_output_bytes=PREVIEW_MAX_BYTES,
        )
        try:
            payload, _ = media_effects.apply_frame_effect(
                session.data,
                "scale",
                {"ratio": 1.0, "max_side": retry_side},
                options,
                output_format=session.media_format
                if session.media_format in ANIMATION_FORMATS
                else "GIF",
                static_format="PNG",
                over_budget="allow",
            )
        except (MediaOperationError, OSError, ValueError):
            return None
        return payload

    def _still_preview(self, session: MediaSession) -> str | None:
        """Last-resort thumbnail: first frame, hard-capped, always PNG."""

        from PIL import Image

        try:
            with Image.open(BytesIO(session.data)) as image:
                image.seek(0)
                frame = image.convert("RGBA")
            frame.thumbnail((PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.LANCZOS)
            return _data_url("image/png", media_effects.encode_static(frame, "PNG"))
        except (MediaOperationError, OSError, ValueError, EOFError):
            return None

    def describe(self, session: MediaSession) -> dict[str, Any]:
        return session.payload(preview=self.preview(session))

    # -- metadata ---------------------------------------------------------
    def meta(self) -> dict[str, Any]:
        settings = self._sync_limits()
        return {
            "plugin": PLUGIN_NAME,
            "page": PAGE_NAME,
            "version": PLUGIN_VERSION,
            "catalog": catalog_payload(),
            "themes": themes_payload(),
            "theme_keys": list(theme_keys()),
            "ops": [spec.payload() for spec in OPS],
            "ramps": list(char_art.available_ramps()),
            "fonts": self.font_library(),
            "engine": ffmpeg_ops.state(),
            # Kept out of "limits" on purpose: that block is all plain ints and the
            # dashboard renders it as such, while the pixel budget is a float.
            "render": {
                **render_gate.state(),
                "pixel_budget_mpx": settings.max_pixel_budget_mpx,
            },
            "formats": {
                "animation": list(ANIMATION_FORMATS),
                "static": list(STATIC_FORMATS),
            },
            "limits": {
                "max_input_bytes": settings.max_input_bytes,
                "max_output_bytes": settings.max_output_bytes,
                "max_side": settings.max_side,
                "max_frames": settings.max_frames,
                "max_multi_images": settings.max_multi_images,
                "max_chain": MAX_CHAIN_LENGTH,
                "max_compose_items": MAX_COMPOSE_ITEMS,
                "frame_preview_limit": PREVIEW_FRAME_LIMIT,
            },
            "defaults": {
                "animation_output_format": settings.animation_output_format,
                "card_theme": settings.card_theme,
                "webui_theme": settings.webui_theme,
            },
            "session": self.store.stats(),
        }

    def font_library(self, *, refresh: bool = False) -> dict[str, Any]:
        """Fonts the page can offer for 配字 and 水印, grouped by where they came from."""

        settings = self.settings
        entries = fonts.font_choices(refresh=refresh)
        present = {str(entry.get("source") or "") for entry in entries}
        return {
            "entries": entries,
            "groups": [
                {"key": key, "label": label}
                for key, label in FONT_SOURCE_LABELS.items()
                if key in present
            ],
            "default": settings.text_font_path or settings.char_art_font_path or "",
            "cache_dir": str(fonts.font_cache_dir()),
            "bundled_dir": str(fonts.BUNDLED_FONT_DIR),
            "allow_download": True,
        }

    # -- pipeline ---------------------------------------------------------
    def run_chain(
        self,
        token: str,
        steps: Sequence[Mapping[str, Any]],
        *,
        output_format: str | None = None,
    ) -> dict[str, Any]:
        """Apply `steps` in order and register the result as a new session."""

        settings = self._sync_limits()
        session = self.store.get(token)
        if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
            raise ToolboxWebError("流水线格式不正确")
        if not steps:
            raise ToolboxWebError("至少要加一个步骤")
        if len(steps) > MAX_CHAIN_LENGTH:
            raise ToolboxWebError(f"一次最多 {MAX_CHAIN_LENGTH} 个步骤")

        data = session.data
        media_format = session.media_format
        animated = session.animated
        notes: list[str] = []
        applied: list[str] = []
        text_output: str | None = None

        for index, raw_step in enumerate(steps, start=1):
            if not isinstance(raw_step, Mapping):
                raise ToolboxWebError(f"第 {index} 步格式不正确")
            key = str(raw_step.get("op") or "").strip()
            spec = OPS_BY_KEY.get(key)
            if spec is None:
                raise ToolboxWebError(f"未知操作：{key or '(空)'}")
            if spec.kind in {"split", "compose"}:
                raise ToolboxWebError(f"「{spec.label}」需要用专用面板执行")
            if spec.animated_only and not animated:
                raise ToolboxWebError(f"「{spec.label}」只能作用在动图上")
            params = coerce_params(spec, raw_step.get("params"))
            try:
                result = self._apply(
                    spec,
                    data,
                    params,
                    media_format=media_format,
                    animated=animated,
                    settings=settings,
                )
            except MediaOperationError as error:
                raise ToolboxWebError(f"第 {index} 步「{spec.label}」失败：{error}") from error
            except (OSError, ValueError) as error:
                raise ToolboxWebError(f"第 {index} 步「{spec.label}」失败：{error}") from error
            applied.append(spec.label)
            if isinstance(result, str):
                text_output = result
                notes.append(f"{spec.label} 已生成文本")
                continue
            data, note = result
            if note:
                notes.append(note)
            media_format, _, _, _, animated = probe_media(data)

        if text_output is not None:
            return {
                "kind": "text",
                "text": text_output,
                "applied": applied,
                "notes": notes,
            }

        if output_format:
            wanted = _normalize_format(output_format)
            if wanted != media_format:
                data, note = media_effects.convert_format(data, self._options(), wanted)
                if note:
                    notes.append(note)
                media_format, _, _, _, animated = probe_media(data)

        result_session = self.adopt(
            data,
            name=session.name,
            note=" / ".join(note for note in notes if note),
            origin="process",
        )
        return {
            "kind": "media",
            "applied": applied,
            "notes": notes,
            "result": self.describe(result_session),
        }

    def _apply(
        self,
        spec: OpSpec,
        data: bytes,
        params: Mapping[str, Any],
        *,
        media_format: str,
        animated: bool,
        settings: RuntimeSettings,
    ) -> tuple[bytes, str] | str:
        options = self._options()
        animation_format = (
            media_format if animated and media_format in ANIMATION_FORMATS
            else settings.animation_output_format
        )
        key = spec.key

        if key == "speed":
            return media_ops.change_gif_speed(
                data,
                float(params["factor"]),
                options,
                bool(params["allow_frame_drop"]) or settings.speed_allow_frame_drop,
            )
        if key == "reverse":
            return media_ops.reverse_animation(data, options)
        if key == "boomerang":
            return media_effects.boomerang(data, options, output_format=animation_format)
        if key == "drop_frames":
            return media_effects.drop_frames(
                data,
                options,
                int(params["keep_every"]),
                keep_duration=bool(params["keep_duration"]),
                output_format=animation_format,
            )
        if key == "interpolate":
            return media_effects.interpolate_frames(
                data, options, int(params["factor"]), output_format=animation_format
            )
        if key == "loop":
            return media_effects.set_loop_count(
                data, options, int(params["loop"]), output_format=animation_format
            )
        if key == "crop":
            mode = params["mode"]
            if mode == "ratio":
                return media_ops.crop_animation(
                    data, options, aspect_ratio=_ratio(params["ratio"]),
                    anchor=params["anchor"],
                )
            if mode == "size":
                return media_ops.crop_animation(
                    data, options,
                    target_size=(int(params["width"]), int(params["height"])),
                    anchor=params["anchor"],
                )
            return media_ops.crop_animation(
                data, options, margins=_margins(params["margins"]),
                anchor=params["anchor"],
            )
        if key == "trim":
            if params["mode"] == "range":
                start = int(params["start"])
                end = int(params["end"])
                if start > end:
                    start, end = end, start
                return media_ops.trim_animation(data, options, keep_range=(start, end))
            return media_ops.trim_animation(
                data, options,
                drop_first=int(params["drop_first"]),
                drop_last=int(params["drop_last"]),
            )
        if key == "shrink":
            target = int(float(params["target_mb"]) * 1024 * 1024)
            return media_effects.shrink_animation(
                data, options, target, output_format=animation_format
            )
        if key == "convert":
            return media_effects.convert_format(
                data, options, _normalize_format(params["format"])
            )
        if key == "palette":
            return ffmpeg_ops.optimise_palette(
                data,
                options,
                dither=str(params["dither"]),
                colors=int(params["colors"]),
                scope=str(params["scope"]),
                output_format=animation_format,
            )
        if key == "inspect":
            return media_ops.inspect_animation(data)
        if key == "age":
            return media_ops.age_image(data, int(params["times"]), options)
        if key == "to_gif":
            return media_ops.make_single_image_gif(
                data, int(params["duration"]), int(params["frames"]), options
            )
        if key == "sprite_sheet":
            return media_ops.sprite_sheet_to_animation(
                data,
                int(params["rows"]),
                int(params["columns"]),
                int(params["duration"]),
                options,
                settings.animation_output_format,
                _margins(params["margins"]),
            )
        if key == "to_sprite":
            columns = int(params["columns"]) or None
            return media_effects.animation_to_sprite_sheet(data, options, columns)
        if key == "to_video":
            fps = int(params["fps"]) or None
            return media_effects.animation_to_video(
                data, options, fps=fps, container=str(params["container"])
            )
        if key == "char_art":
            return char_art.character_art(
                data,
                options,
                columns=int(params["columns"]),
                ramp=params["ramp"],
                ink=params["ink"],
                background=params["background"],
                colored=bool(params["colored"]),
                invert=bool(params["invert"]),
                font_hint=settings.char_art_font_path or None,
                output_format=animation_format,
            )
        if key == "char_text":
            return char_art.character_text(
                data,
                options,
                columns=int(params["columns"]),
                ramp=params["ramp"],
                invert=bool(params["invert"]),
            )
        if key in _EFFECT_OPS:
            return media_effects.apply_frame_effect(
                data,
                key,
                _effect_params(key, params, settings=settings),
                options,
                output_format=animation_format if animated else None,
                static_format="PNG",
            )
        raise ToolboxWebError(f"「{spec.label}」暂不支持在流水线里执行")

    # -- frames -----------------------------------------------------------
    def frames(self, token: str, *, limit: int = PREVIEW_FRAME_LIMIT) -> dict[str, Any]:
        """Return per-frame thumbnails plus durations for the timeline editor."""

        from PIL import Image

        session = self.store.get(token)
        if session.media_format == "MP4":
            raise ToolboxWebError("视频不支持逐帧编辑，请先转成动图")
        limit = max(1, min(int(limit or PREVIEW_FRAME_LIMIT), PREVIEW_FRAME_LIMIT))
        entries: list[dict[str, Any]] = []
        with Image.open(BytesIO(session.data)) as image:
            total = int(getattr(image, "n_frames", 1) or 1)
            for index in range(min(total, limit)):
                image.seek(index)
                frame = image.convert("RGBA")
                duration = int(image.info.get("duration", 0) or 0)
                frame.thumbnail((PREVIEW_FRAME_SIDE, PREVIEW_FRAME_SIDE), Image.LANCZOS)
                buffer = BytesIO()
                frame.save(buffer, format="WEBP", quality=72, method=4)
                entries.append(
                    {
                        "index": index + 1,
                        "duration": duration,
                        "thumbnail": _data_url("image/webp", buffer.getvalue()),
                    }
                )
        return {
            "token": token,
            "total": total,
            "returned": len(entries),
            "truncated": total > len(entries),
            "frames": entries,
        }

    def edit_frames(
        self,
        token: str,
        *,
        keep: Sequence[Any] | None = None,
        durations: Sequence[Any] | None = None,
    ) -> dict[str, Any]:
        """Rebuild an animation from a frame selection and/or new durations."""

        settings = self._sync_limits()
        session = self.store.get(token)
        if not session.animated:
            raise ToolboxWebError("这不是动图，没有帧可以编辑")
        options = self._options()
        animation_format = self._animation_format(session)
        data = session.data
        notes: list[str] = []

        if keep:
            indices: list[int] = []
            for value in keep:
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    raise ToolboxWebError("帧号必须是数字") from None
                indices.append(number - 1)
            dropped = sorted(
                {index + 1 for index in indices if not 0 <= index < session.frames}
            )
            indices = [index for index in indices if 0 <= index < session.frames]
            if len(indices) < 2:
                raise ToolboxWebError(
                    f"动图至少要保留 2 帧，当前有效帧只有 {len(indices)} 个"
                    + (f"（超出范围：{dropped}）" if dropped else "")
                )
            if len(indices) > settings.max_frames:
                raise ToolboxWebError(f"最多保留 {settings.max_frames} 帧")
            try:
                data, note = media_effects.select_frames(
                    data, options, indices, output_format=animation_format
                )
            except MediaOperationError as error:
                raise ToolboxWebError(str(error)) from error
            if note:
                notes.append(note)
            if dropped:
                notes.append(f"已忽略超出范围的帧号 {dropped}")

        if durations:
            values: list[int] = []
            for value in durations:
                try:
                    values.append(int(value))
                except (TypeError, ValueError):
                    raise ToolboxWebError("帧时长必须是数字") from None
            try:
                data, note = media_effects.retime_animation(
                    data, options, values, output_format=animation_format
                )
            except MediaOperationError as error:
                raise ToolboxWebError(str(error)) from error
            if note:
                notes.append(note)

        if data is session.data:
            raise ToolboxWebError("没有任何改动")
        result = self.adopt(
            data, name=session.name, note=" / ".join(notes), origin="frames"
        )
        return {"notes": notes, "result": self.describe(result)}

    # -- split / compose --------------------------------------------------
    def split(self, token: str, op: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
        """Run a one-to-many operation (frame decompose, grid slicing)."""

        settings = self._sync_limits()
        spec = OPS_BY_KEY.get(op)
        if spec is None or spec.kind != "split":
            raise ToolboxWebError("这个操作不会产出多张图")
        session = self.store.get(token)
        values = coerce_params(spec, params)
        options = self._options()
        try:
            if spec.key == "decompose":
                if not session.animated:
                    raise ToolboxWebError("这不是动图，没有帧可以分解")
                indices = _frame_indices(values["frames"], limit=session.frames)
                parts = media_ops.decompose_animation(session.data, options, indices)
            else:
                parts = media_ops.crop_grid(
                    session.data,
                    int(values["rows"]),
                    int(values["columns"]),
                    _margins(values["margins"]),
                    settings.max_forward_parts,
                    options,
                )
        except MediaOperationError as error:
            raise ToolboxWebError(str(error)) from error
        if not parts:
            raise ToolboxWebError("没有生成任何图片")
        limit = max(1, settings.max_forward_parts)
        truncated = len(parts) > limit
        results = [
            self.describe(
                self.adopt(
                    chunk,
                    name=f"{session.name}_{index:03d}",
                    origin=spec.key,
                )
            )
            for index, chunk in enumerate(parts[:limit], start=1)
        ]
        return {
            "op": spec.key,
            "count": len(results),
            "truncated": truncated,
            "results": results,
        }

    def compose(
        self,
        tokens: Sequence[Any],
        op: str,
        params: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Run a many-to-one operation (multi-image GIF, collage)."""

        settings = self._sync_limits()
        spec = OPS_BY_KEY.get(op)
        if spec is None or spec.kind != "compose":
            raise ToolboxWebError("这个操作不接受多张输入")
        if not isinstance(tokens, Sequence) or isinstance(tokens, (str, bytes)):
            raise ToolboxWebError("素材列表格式不正确")
        if len(tokens) < 2:
            raise ToolboxWebError("至少要选择 2 张素材")
        cap = min(MAX_COMPOSE_ITEMS, max(2, settings.max_multi_images))
        if len(tokens) > cap:
            raise ToolboxWebError(f"一次最多 {cap} 张素材")
        sessions = [self.store.get(str(item)) for item in tokens]
        images = [item.data for item in sessions]
        values = coerce_params(spec, params)
        options = self._options()
        try:
            if spec.key == "multi_gif":
                data, note = media_ops.multi_image_to_gif(
                    images, int(values["duration"]), options
                )
            else:
                rows, columns = _collage_grid(
                    values["layout"], int(values["rows"]),
                    int(values["columns"]), len(images),
                )
                data, note = media_effects.collage_images(
                    images, options, rows, columns,
                    int(values["gap"]), values["background"],
                )
        except MediaOperationError as error:
            raise ToolboxWebError(str(error)) from error
        result = self.adopt(
            data, name=f"{sessions[0].name}_{spec.key}", note=note, origin=spec.key
        )
        return {"op": spec.key, "notes": [note] if note else [], "result": self.describe(result)}

    # -- misc -------------------------------------------------------------
    def card(self, theme: str | None) -> bytes:
        if self._card_renderer is None:
            raise ToolboxWebError("卡片渲染器不可用", status_code=503)
        return self._card_renderer(theme or self.settings.card_theme)

    async def fetch_url(self, url: str) -> MediaSession:
        if self._url_fetcher is None:
            raise ToolboxWebError("远程抓取不可用", status_code=503)
        data = await self._url_fetcher(url)
        return self.adopt(data, name="remote", origin="url")

    async def load_state(self) -> dict[str, Any]:
        if self._state_loader is None:
            return {}
        payload = await self._state_loader()
        return dict(payload) if isinstance(payload, Mapping) else {}

    async def save_state(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ToolboxWebError("偏好格式不正确")
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(encoded) > 32_000:
            raise ToolboxWebError("偏好数据太大了")
        if self._state_saver is not None:
            await self._state_saver(payload)
        return dict(payload)


def _safe_name(value: str) -> str:
    stem = (value or "media").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    cleaned = "".join(
        char if char.isalnum() or char in "-_" else "_" for char in stem
    ).strip("_")
    return (cleaned or "media")[:48]


def _normalize_format(value: str) -> str:
    from .parsing import parse_output_format

    text = str(value or "").strip()
    if text.upper() in _MIME_BY_FORMAT:
        return text.upper()
    return parse_output_format(text)


def _resolve_font(spec: Any, settings: RuntimeSettings | None) -> str | None:
    """Turn a picker value into a font path, falling back to the plugin config."""

    text = str(spec or "").strip()
    allow_private = False
    if not text and settings is not None:
        text = settings.text_font_path or settings.char_art_font_path
    if settings is not None:
        allow_private = settings.allow_private_network
    if not text:
        return None
    try:
        return fonts.resolve_font_spec(text, allow_private_network=allow_private)
    except fonts.FontResolveError as exc:
        raise ToolboxWebError(f"字体不可用：{exc}") from exc


def _effect_params(
    key: str,
    params: Mapping[str, Any],
    *,
    settings: RuntimeSettings | None = None,
) -> dict[str, Any]:
    """Translate page-friendly parameters into `media_effects` keyword names."""

    values = dict(params)
    if key == "scale":
        mode = values.pop("mode", "ratio")
        ratio = values.pop("ratio", None)
        width = values.pop("width", None)
        height = values.pop("height", None)
        if mode == "ratio":
            return {"ratio": ratio}
        if mode == "width":
            return {"width": width}
        if mode == "height":
            return {"height": height}
        return {"target": (int(width or 1), int(height or 1))}
    if key == "glitch" and not values.get("seed"):
        values.pop("seed", None)
    if key in {"caption", "watermark"}:
        text = str(values.get("text") or "").strip()
        if not text:
            raise ToolboxWebError("请先填写文字内容")
        values["text"] = text
        values["font_hint"] = _resolve_font(values.pop("font", ""), settings)
    return values


def _collage_grid(layout: str, rows: int, columns: int, count: int) -> tuple[int, int]:
    if layout == "row":
        return 1, count
    if layout == "column":
        return count, 1
    if layout == "grid":
        return max(1, rows), max(1, columns)
    columns = max(1, min(count, round(count**0.5 + 0.4)))
    rows = -(-count // columns)
    return rows, columns


# ---------------------------------------------------------------------------
# HTTP adapter
# ---------------------------------------------------------------------------


def _detect_web_backend() -> tuple[str, Any]:
    """Pick the richest web runtime available.

    AstrBot >= 4.16 ships `astrbot.api.web`, which is framework agnostic.  Older
    builds only expose the legacy Quart request context, so keep a fallback that
    is good enough for the handful of primitives used here.
    """

    try:
        from astrbot.api import web as astrbot_web
    except Exception:  # pragma: no cover - optional dependency
        astrbot_web = None
    if astrbot_web is not None and hasattr(astrbot_web, "stream_response"):
        return "astrbot", astrbot_web
    try:
        import quart
    except Exception:  # pragma: no cover - optional dependency
        return "none", None
    return "quart", quart


_WEB_BACKEND, _WEB = _detect_web_backend()


def _require_backend() -> Any:
    if _WEB is None:  # pragma: no cover - only on a bare interpreter
        raise ToolboxWebError("当前运行环境没有可用的 Web 框架", status_code=503)
    return _WEB


def _json(
    data: Any,
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> Any:
    web = _require_backend()
    if _WEB_BACKEND == "astrbot":
        return web.json_response(
            data, status_code=status_code, headers=dict(headers or {}) or None
        )
    return web.Response(
        json.dumps(data, ensure_ascii=False),
        status=status_code,
        content_type="application/json; charset=utf-8",
        headers=dict(headers or {}),
    )


def _error(message: str, *, status_code: int = 400) -> Any:
    web = _require_backend()
    if _WEB_BACKEND == "astrbot":
        return web.error_response(message, status_code=status_code)
    return _json(
        {"status": "error", "message": message, "data": None},
        status_code=status_code,
    )


def _content_disposition(filename: str, *, inline: bool = False) -> str:
    fallback = filename.encode("ascii", "ignore").decode("ascii") or "download.bin"
    quoted = quote(filename, safe="")
    kind = "inline" if inline else "attachment"
    return f'{kind}; filename="{fallback}"; filename*=UTF-8\'\'{quoted}'


def _binary(
    data: bytes,
    *,
    content_type: str,
    filename: str,
    inline: bool = False,
) -> Any:
    web = _require_backend()
    headers = {
        "Content-Disposition": _content_disposition(filename, inline=inline),
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if _WEB_BACKEND == "astrbot":
        return web.stream_response(
            iter([data]), content_type=content_type, headers=headers
        )
    return web.Response(data, content_type=content_type, headers=headers)


def _request_obj() -> Any:
    return _require_backend().request


def _query(key: str, default: Any = None, *, cast: Callable[[str], Any] | None = None) -> Any:
    holder = _request_obj()
    bag = holder.query if _WEB_BACKEND == "astrbot" else holder.args
    if cast is None:
        return bag.get(key, default)
    return bag.get(key, default, type=cast)


async def _json_body() -> Mapping[str, Any]:
    holder = _request_obj()
    if _WEB_BACKEND == "astrbot":
        payload = await holder.json(default={})
    else:  # pragma: no cover - legacy runtime
        payload = await holder.get_json(silent=True)
    if isinstance(payload, Mapping):
        return payload
    raise ToolboxWebError("请求体必须是 JSON 对象")


async def _uploaded_file() -> tuple[bytes, str]:
    holder = _request_obj()
    if _WEB_BACKEND == "astrbot":
        files = await holder.files()
    else:  # pragma: no cover - legacy runtime
        files = await holder.files
    upload = files.get("file")
    if upload is None:
        raise ToolboxWebError("没有收到文件")
    chunk = upload.read()
    if inspect.isawaitable(chunk):
        chunk = await chunk
    if not isinstance(chunk, bytes):
        chunk = bytes(chunk or b"")
    return chunk, str(getattr(upload, "filename", "") or "media")


def _as_str_list(value: Any, *, label: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        raise ToolboxWebError(f"{label}必须是列表")
    if not isinstance(value, Sequence):
        raise ToolboxWebError(f"{label}必须是列表")
    return [str(item) for item in value]


class ToolboxWebApi:
    """Maps Dashboard bridge calls onto :class:`ToolboxService`.

    Every handler is a coroutine with no positional arguments, which is exactly
    what `Context.register_web_api` expects.  Heavy media work is pushed onto a
    worker thread so the Dashboard event loop never stalls on a large GIF.
    """

    def __init__(self, service: ToolboxService, *, logger: Any = None) -> None:
        self._service = service
        self._logger = logger

    # -- plumbing ---------------------------------------------------------
    @property
    def available(self) -> bool:
        return _WEB_BACKEND != "none"

    @property
    def backend(self) -> str:
        return _WEB_BACKEND

    @property
    def service(self) -> ToolboxService:
        return self._service

    def routes(self) -> list[tuple[str, Callable[[], Awaitable[Any]], list[str], str]]:
        """Return `(route, handler, methods, description)` tuples to register."""

        prefix = f"/{PLUGIN_NAME}"
        return [
            (f"{prefix}/meta", self.get_meta, ["GET"], "GIF 工具箱 · 能力清单与运行限额"),
            (f"{prefix}/library", self.get_library, ["GET"], "GIF 工具箱 · 素材库状态"),
            (f"{prefix}/fonts", self.get_fonts, ["GET"], "GIF 工具箱 · 可用字体清单"),
            (f"{prefix}/upload", self.post_upload, ["POST"], "GIF 工具箱 · 上传素材"),
            (f"{prefix}/url", self.post_url, ["POST"], "GIF 工具箱 · 从链接抓取素材"),
            (f"{prefix}/process", self.post_process, ["POST"], "GIF 工具箱 · 执行流水线"),
            (f"{prefix}/frames", self.get_frames, ["GET"], "GIF 工具箱 · 读取帧时间轴"),
            (f"{prefix}/frames/edit", self.post_frames_edit, ["POST"], "GIF 工具箱 · 重排与重定时帧"),
            (f"{prefix}/split", self.post_split, ["POST"], "GIF 工具箱 · 一拆多"),
            (f"{prefix}/compose", self.post_compose, ["POST"], "GIF 工具箱 · 多合一"),
            (f"{prefix}/release", self.post_release, ["POST"], "GIF 工具箱 · 释放素材"),
            (f"{prefix}/download", self.get_download, ["GET"], "GIF 工具箱 · 下载结果"),
            (f"{prefix}/card", self.get_card, ["GET"], "GIF 工具箱 · 帮助卡片预览"),
            (f"{prefix}/card/download", self.get_card_download, ["GET"], "GIF 工具箱 · 下载帮助卡片"),
            (f"{prefix}/state", self.get_state, ["GET"], "GIF 工具箱 · 读取界面偏好"),
            (f"{prefix}/state", self.post_state, ["POST"], "GIF 工具箱 · 保存界面偏好"),
        ]

    def _log(self, message: str) -> None:
        logger = self._logger
        if logger is None:
            return
        try:
            logger.warning(message)
        except Exception:  # pragma: no cover - never let logging break a request
            pass

    async def _guard(self, action: Callable[[], Awaitable[Any]]) -> Any:
        try:
            return await action()
        except ToolboxWebError as error:
            return _error(error.message, status_code=error.status_code)
        except MediaOperationError as error:
            return _error(str(error))
        except (OSError, ValueError, KeyError, TypeError) as error:
            self._log(f"[gif_toolbox] web api rejected a request: {error!r}")
            return _error("处理失败了，换个参数或素材再试试")
        except Exception as error:  # pragma: no cover - defensive
            self._log(f"[gif_toolbox] web api crashed: {error!r}")
            return _error("插件内部错误，请查看 AstrBot 日志", status_code=500)

    @staticmethod
    async def _offload(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run one blocking service call on the shared, deadline-aware render pool.

        Every WebUI request funnels through here, which is exactly why it must not
        use the default 32-worker executor: a user clicking preview five times
        would otherwise start five full-resolution encodes side by side.
        """

        return await render_gate.run_render(lambda: func(*args, **kwargs))

    # -- handlers ---------------------------------------------------------
    async def get_meta(self) -> Any:
        async def run() -> Any:
            payload = await self._offload(self._service.meta)
            payload["webui"] = {"backend": _WEB_BACKEND, "page": PAGE_NAME}
            return _json(payload)

        return await self._guard(run)

    async def get_fonts(self) -> Any:
        async def run() -> Any:
            refresh = _as_bool(_query("refresh", ""), False)
            payload = await self._offload(self._service.font_library, refresh=refresh)
            return _json(payload)

        return await self._guard(run)

    async def get_library(self) -> Any:
        async def run() -> Any:
            # 会话素材活在后端内存里（默认 1 小时 TTL），但页面刷新 / iframe 重挂载
            # 会把前端 state.assets 清空。这里把存活素材连缩略图一起吐回去，
            # 前端就能在启动时恢复整个素材库，而不是看到一个空的工作台。
            sessions = self._service.store.sessions()
            assets = await self._offload(
                lambda: [self._service.describe(item) for item in sessions]
            )
            return _json({"assets": assets, "session": self._service.store.stats()})

        return await self._guard(run)

    async def post_upload(self) -> Any:
        async def run() -> Any:
            data, filename = await _uploaded_file()
            session = await self._offload(
                self._service.adopt, data, name=filename, origin="upload"
            )
            described = await self._offload(self._service.describe, session)
            return _json({"result": described, "session": self._service.store.stats()})

        return await self._guard(run)

    async def post_url(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            url = str(payload.get("url") or "").strip()
            if not url:
                raise ToolboxWebError("请填写图片或动图链接")
            session = await self._service.fetch_url(url)
            described = await self._offload(self._service.describe, session)
            return _json({"result": described, "session": self._service.store.stats()})

        return await self._guard(run)

    async def post_process(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            token = str(payload.get("token") or "").strip()
            if not token:
                raise ToolboxWebError("请先选择一个素材")
            steps = payload.get("steps")
            if isinstance(steps, Mapping):
                steps = [steps]
            if steps is None:
                raise ToolboxWebError("至少要加一个步骤")
            if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
                raise ToolboxWebError("流水线格式不正确")
            output_format = payload.get("output_format") or None
            result = await self._offload(
                self._service.run_chain,
                token,
                list(steps),
                output_format=str(output_format) if output_format else None,
            )
            result["session"] = self._service.store.stats()
            return _json(result)

        return await self._guard(run)

    async def get_frames(self) -> Any:
        async def run() -> Any:
            token = str(_query("token", "") or "").strip()
            if not token:
                raise ToolboxWebError("请先选择一个素材")
            limit = _query("limit", PREVIEW_FRAME_LIMIT, cast=int)
            payload = await self._offload(self._service.frames, token, limit=int(limit))
            return _json(payload)

        return await self._guard(run)

    async def post_frames_edit(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            token = str(payload.get("token") or "").strip()
            if not token:
                raise ToolboxWebError("请先选择一个素材")
            keep = payload.get("keep")
            durations = payload.get("durations")
            if keep is not None and not isinstance(keep, Sequence):
                raise ToolboxWebError("保留帧列表格式不正确")
            if durations is not None and not isinstance(durations, Sequence):
                raise ToolboxWebError("帧时长列表格式不正确")
            result = await self._offload(
                self._service.edit_frames,
                token,
                keep=list(keep) if keep else None,
                durations=list(durations) if durations else None,
            )
            result["session"] = self._service.store.stats()
            return _json(result)

        return await self._guard(run)

    async def post_split(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            token = str(payload.get("token") or "").strip()
            op = str(payload.get("op") or "").strip()
            if not token:
                raise ToolboxWebError("请先选择一个素材")
            result = await self._offload(
                self._service.split, token, op, payload.get("params")
            )
            result["session"] = self._service.store.stats()
            return _json(result)

        return await self._guard(run)

    async def post_compose(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            tokens = _as_str_list(payload.get("tokens"), label="素材列表")
            op = str(payload.get("op") or "").strip()
            result = await self._offload(
                self._service.compose, tokens, op, payload.get("params")
            )
            result["session"] = self._service.store.stats()
            return _json(result)

        return await self._guard(run)

    async def post_release(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            if bool(payload.get("all")):
                removed = self._service.store.clear()
                return _json(
                    {"removed": removed, "session": self._service.store.stats()}
                )
            tokens = _as_str_list(payload.get("tokens"), label="素材列表")
            single = str(payload.get("token") or "").strip()
            if single:
                tokens.append(single)
            removed = sum(1 for token in tokens if self._service.store.remove(token))
            return _json({"removed": removed, "session": self._service.store.stats()})

        return await self._guard(run)

    async def get_download(self) -> Any:
        async def run() -> Any:
            token = str(_query("token", "") or "").strip()
            if not token:
                raise ToolboxWebError("缺少素材标识")
            session = self._service.store.get(token)
            return _binary(
                session.data,
                content_type=session.mime,
                filename=session.filename,
            )

        return await self._guard(run)

    async def get_card(self) -> Any:
        async def run() -> Any:
            theme = str(_query("theme", "") or "").strip() or None
            data = await self._offload(self._service.card, theme)
            return _json(
                {
                    "theme": theme or self._service.settings.card_theme,
                    "size": len(data),
                    "preview": _data_url("image/png", data),
                }
            )

        return await self._guard(run)

    async def get_card_download(self) -> Any:
        async def run() -> Any:
            theme = str(_query("theme", "") or "").strip() or None
            data = await self._offload(self._service.card, theme)
            name = theme or self._service.settings.card_theme
            return _binary(
                data,
                content_type="image/png",
                filename=f"gif_toolbox_{_safe_name(name)}.png",
            )

        return await self._guard(run)

    async def get_state(self) -> Any:
        async def run() -> Any:
            return _json({"state": await self._service.load_state()})

        return await self._guard(run)

    async def post_state(self) -> Any:
        async def run() -> Any:
            payload = await _json_body()
            state = payload.get("state", payload)
            if not isinstance(state, Mapping):
                raise ToolboxWebError("偏好格式不正确")
            saved = await self._service.save_state(state)
            return _json({"state": saved})

        return await self._guard(run)


__all__ = [
    "ANIMATION_FORMATS",
    "FONT_SOURCE_LABELS",
    "MAX_CHAIN_LENGTH",
    "MAX_COMPOSE_ITEMS",
    "OPS",
    "OPS_BY_KEY",
    "PAGE_NAME",
    "PLUGIN_NAME",
    "STATIC_FORMATS",
    "MediaSession",
    "OpSpec",
    "ParamSpec",
    "SessionStore",
    "ToolboxService",
    "ToolboxWebApi",
    "ToolboxWebError",
    "coerce_params",
    "probe_media",
]
