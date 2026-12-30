# 研途智策 · 宣发视频

本目录保存公开版宣发视频说明文档。成片与封面位于：

- 视频：[../../frontend/public/media/promo/研途智策_UI交互动画宣发_1080P.mp4](../../frontend/public/media/promo/研途智策_UI交互动画宣发_1080P.mp4)
- 封面：[../../frontend/public/media/promo/研途智策_UI交互动画宣发_封面.jpg](../../frontend/public/media/promo/研途智策_UI交互动画宣发_封面.jpg)
- 制作说明：[UI交互动画宣发版说明.md](UI交互动画宣发版说明.md)
- README 预览动图：[docs/images/promo-ui-motion-preview.gif](../../docs/images/promo-ui-motion-preview.gif)

## 成片规格

- 文件：`研途智策_UI交互动画宣发_1080P.mp4`
- 画面：1920×1080，16:9，30 fps，H.264
- 时长：45.00 秒
- 声音：原创 128 BPM 电子科技风 BGM，AAC

## 首页展示

客户端首页 `/` 的宣发视频模块使用封面作为 `poster`，默认 `preload=metadata`，用户点击播放后才加载视频体积，不自动播放。视频路径按 `import.meta.env.BASE_URL` 生成，支持部署在子路径。

> 视频仅做产品功能与品牌展示，不包含二维码、公网 IP、网址、扫码提示或用户个人信息。
