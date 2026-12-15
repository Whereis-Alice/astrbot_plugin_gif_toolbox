# 爱丽丝的 GIF 工具箱

在 AstrBot 聊天里给图片配字、给动图调速，或把视频片段做成 GIF。需要预览效果、逐帧编辑时，可以打开网页工作台。

## 安装

在 AstrBot 管理面板的「插件」里选择从仓库安装，粘贴下面的地址。

```text
https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox
```

启用后发送 `工具箱`，收到速查卡就可以用了。如果机器人设置了指令前缀，记得带上，例如 `/工具箱`。

## 试一试

回复一张图片、动图或一段视频，发送对应的指令。也可以把素材和指令放在同一条消息里。

| 想做什么 | 发送 |
| --- | --- |
| 在图片底部加字幕 | `配字 今天也要开心 下方 内嵌` |
| 让动图快一倍 | `加速 2` |
| 反向播放动图 | `倒放` |
| 把视频前 3 秒做成动图 | `视频转动图 0-3秒` |

**网页工作台**在管理面板的「插件 → 爱丽丝的 GIF 工具箱 → 页面」里。上传素材，点「加工序」选效果，再点「开始处理」预览并下载。

[全部指令](docs/commands.md) · [工作台用法](docs/workbench.md) · [插件设置](docs/configuration.md) · [视频画质与压缩](docs/video-quality.md) · [常见问题](docs/faq.md) · [更新日志](changelog.md)

基于 [shskjw 的 GIF 裁剪插件](https://github.com/shskjw/astrbot_plugin_gifcaijian) 开发，字符画参考 [kamicry 的字符画插件](https://github.com/kamicry/astrbot_plugin_char_draw)。[许可协议](LICENSE)
