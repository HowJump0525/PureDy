# 澄影 PureDy · 抖音 / B 站 / 小红书 / Instagram 无损下载器

克制、零广告、字节级无损直出的 **抖音 / B 站 / 小红书 / Instagram** 视频、图文、实况与多 P 下载器。统一智能识别输入框自动区分平台，前后端采用 REST API v1 + SSE 实时事件流契约，默认同源一键启动，也支持独立单文件 EXE 与前后端分离部署。

## 核心特点

- **Instagram 无损无水印 Reels 视频 & 最高清图文**：
  - 自动识别 `instagram.com/reel/...`、`instagram.com/p/...`、`instagram.com/tv/...`、`instagram.com/share/...` 与 `instagr.am` 短链，支持从聊天转发文本中直接提取，免登录解析公开作品。
  - **Reels / 视频**：自动解析 `video_dash_manifest` MPD 流并匹配最高分辨率/高帧率原流（实测可达 **1080×1920 60fps**），通过内置 `ffmpeg` 流复制无损合流 (`-c copy -movflags +faststart`)；同时探测 `video_versions` 单文件直出 MP4，兼顾最高原画与浏览器即时预览。
  - **图文 / 轮播图集**：从 `image_versions2` 自动筛选**未裁剪、无缩放上限**的最高清原图（实测可达 **3072×4096** 原始分辨率），支持图片与视频混排轮播帖逐项勾选下载。
  - **系统代理智能适配**：留空代理设置时，解析与下载 Instagram 会自动读取系统代理（Windows 注册表 / 环境变量），也可在设置中手动配置代理与可选 Instagram Cookie。

- **抖音真正无损原画母版**：自动探测 `aweme.snssdk.com/aweme/v1/play/?ratio=default`，直接命中字节 TOS **未转码原始母版路径 (`tos-cn-v-*`)**，保留原始分辨率（最高 4K）、帧率与高码率，全程无水印、零二次重编码；内置多镜像与 `UA` 切换自动重试，避免空响应失败。
- **小红书无水印无损图文 & 4K 原画母版视频**：
  - 自动识别 `xhslink.com` 短链与 `xiaohongshu.com` 笔记链接（自动保留 `xsec_token`），免登录解析。
  - **图文原图**：提取原始上传 `fileId` 直连 `sns-img-bd.xhscdn.com`，提供 **原图直出 / 无损 PNG / 高兼容 JPG** 三档导出，并自动识别实况图 LivePhoto 视频轨。
  - **原画母版视频**：提取 `video.consumer.originVideoKey` 直连 `sns-video-bd/hw/al.xhscdn.com`，实测可获取 **4K 60fps 22.7 Mbps** 原始未转码母版（远高于网页转码 720P 流）。
- **B 站 DASH 无损合流 & 免登录 1080P**：
  - 自动识别 `bilibili.com/video/BV...`、`av...`、`b23.tv` 短链与裸 BV/av 号，支持 **多 P 选集** 与 **一键下载全部分 P**。
  - **免登录即可提取 1080P DASH 高码率流**（通过 `try_look=1` + 最高音质音轨），内嵌 `ffmpeg` 通过 `-c copy -movflags +faststart` **流复制无损合流**为单个 MP4，零二次压缩。
  - 在设置中填入 B 站 Cookie（含 `SESSDATA`）后，自动切换 WBI 签名接口解锁 `1080P+`、`1080P60`、`4K`、`8K`、`HDR`、`杜比视界` 与 `Hi-Res FLAC` 无损音轨。
- **零依赖 MP4 Box 元数据探测**：无需额外安装 `ffprobe`，轻量化 Range 请求解析抖音与小红书 MP4 `moov` 原子，精确展示每档流分辨率、编码（H.264 / HEVC / AV1）、帧率、码率、音轨与文件大小。
- **高可靠下载引擎**：多线程并发队列、`.part` 断点续传（含 DASH 分段续传）、多镜像自动回退与空包校验、原子重命名、魔数校验、可选 SHA-256 校验、SSE 实时进度与剩余时间估算。
- **v2.0 批量直下双栏工作台**：
  - 彻底移除单条模式与手动画质选择，默认采用批量粘贴输入框（支持四平台混贴，单次最多 50 条）并锁定最高无损画质。
  - **一键解析并下载（默认）+ 仅解析**：逐条流式解析，每完成一条立即以最高无损原画/原图推送至右侧下载队列；也可先点击「仅解析」检视清单后按需或一键全部下载。
  - **解析与队列同屏融合**：顶部居中仅保留「下载 | 历史」双视图切换；下载页左栏上下排布「粘贴链接 + 解析清单」，右栏排布「实时队列 + 四格快捷操作栏（全部暂停 / 全部继续 / 清理已完成 / 打开目录）」，常规桌面窗口无多余外层滚动条。

## 设计与开源参考

- **交互架构参考 [imputnet/cobalt](https://github.com/imputnet/cobalt)**：极简聚焦的输入体验——"粘贴链接 → 检视真实画质参数 → 一键原流直下"，无弹窗广告与多余装饰。
- **解析思路参考 [Evil0ctal/Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) 与 [JoeanAmier/TikTokDownloader](https://github.com/JoeanAmier/TikTokDownloader)**：多引擎回退、按 `原始母版 > 分辨率 > 帧率 > 码率 > 体积` 排序、Cookie 增强与完整元数据提取。
- **视觉语言参考 Linear / Vercel Geist / shadcn/ui**：严格中性单色阶层（深色曜石 `#09090b` / 浅色纸面 `#fafafa`）、`1px` 发丝边框、高对比黑白反色主按钮、`tabular-nums` 等宽数字展示技术规格，遵循深浅色系统自适应与原生无障碍语义。

## 快速启动

### 方式一：独立运行 EXE（推荐，无需安装 Python）

直接双击 **`dist/PureDy.exe`**（约 19.5 MB，单文件免安装）：
- 无黑框控制台，直接以 **原生 WebView2 独立桌面窗口** 运行（不依赖浏览器标签页、无 Edge 账号登录/同步弹窗），默认居中适配桌面比例
- 右下角系统托盘常驻，点击窗口关闭键自动最小化至托盘不中断下载，支持「打开窗口 / 在浏览器中打开 / 打开下载目录 / 退出程序」
- 自动在 `PureDy.exe` 同级目录生成 `data/` 与 `downloads/`，移动 EXE 即可便携使用
- 重复双击会自动唤起并置前已运行的原生窗口，不重复启动进程

如需自行重新打包，双击 **`build_exe.bat`** 或执行：

```bash
pip install -U httpx imageio-ffmpeg pywebview pyinstaller pystray pillow
python -m PyInstaller --noconfirm --clean puredy.spec
```

### 方式二：源码运行

环境要求：Python 3.10+（推荐 3.12），依赖极简（仅需 `httpx`）。

```bash
pip install -r requirements.txt
python run.py
```

Windows 用户也可直接双击 **`start.bat`**，会自动启动服务并打开 `http://127.0.0.1:8765`。

### 可选参数

```bash
python run.py --host 0.0.0.0 --port 8765 --no-browser --no-tray
```

前后端分离部署时，可单独托管 `frontend/` 静态目录，并在页面右上角「设置 → 后端 API 地址」中填入后端地址（或通过 URL `?api=http://127.0.0.1:8765` 指定），后端已内置完整 CORS 支持。

## 前后端 API 契约 (`/api/v1`)

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/v1/health` | 健康检查与可用引擎状态 |
| `POST` | `/api/v1/links/extract` | 从混贴文本中去重提取四平台链接（最多 50 条） |
| `POST` | `/api/v1/parse` | 单条解析（支持完整分享口令、短链、长链、纯 ID） |
| `POST` | `/api/v1/parse/batch` | 批量解析（最多 50 条） |
| `POST` | `/api/v1/downloads` | 创建下载任务（默认锁定最高无损画质 / 无水印原图） |
| `GET` | `/api/v1/tasks` | 获取下载任务队列 |
| `POST` | `/api/v1/tasks/pause-all` | 一键暂停全部进行中/排队任务 |
| `POST` | `/api/v1/tasks/resume-all` | 一键继续/重试全部暂停或失败任务 |
| `POST` | `/api/v1/tasks/{id}/pause` | 暂停任务 |
| `POST` | `/api/v1/tasks/{id}/resume` | 继续或重试任务（支持 Range 断点续传） |
| `POST` | `/api/v1/tasks/{id}/cancel` | 取消任务 |
| `POST` | `/api/v1/tasks/{id}/open-folder` | 在系统文件管理器中定位文件 |
| `GET` | `/api/v1/tasks/{id}/file` | 浏览器直接下载已落盘文件 |
| `DELETE` | `/api/v1/tasks/{id}` | 删除任务（可选 `?deleteFile=true`） |
| `POST` | `/api/v1/tasks/clear` | 清理已完成/失败/已取消任务 |
| `GET` | `/api/v1/events` | SSE 实时任务状态与进度推送流 |
| `GET` | `/api/v1/history` | 搜索/查询历史记录（`?q=`） |
| `GET` | `/api/v1/history/{aweme_id}` | 读取单条历史完整解析结果 |
| `DELETE` | `/api/v1/history` / `/{aweme_id}` | 清空或删除历史 |
| `GET` / `PUT` | `/api/v1/settings` | 读取（Cookie 脱敏）/ 保存本地设置 |
| `GET` | `/api/v1/proxy/media?url=...` | 抖音 CDN 域名白名单预览代理（支持 HTTP Range） |

统一响应包格式：

```json
{ "ok": true, "data": {} }
{ "ok": false, "error": { "code": "ERROR_CODE", "message": "中文错误提示" } }
```

## 目录结构

```text
├── dist/
│   └── PureDy.exe          # 独立免安装 Windows 可执行程序（含前端、证书与 ffmpeg）
├── puredy.spec             # PyInstaller 打包配置
├── build_exe.bat           # 一键重新构建 EXE 脚本
├── assets/
│   └── puredy.ico          # 多分辨率单色应用图标
├── run.py                  # 统一启动入口（单实例、托盘、应用窗口）
├── start.bat               # Windows 源码一键启动脚本
├── requirements.txt        # 依赖清单（httpx + imageio-ffmpeg）
├── backend/
│   ├── config.py           # 设置读写与双平台 Cookie 脱敏
│   ├── storage.py          # SQLite 任务与历史持久化（自动迁移）
│   ├── providers.py        # 统一平台识别与混合批量提取
│   ├── ffmpeg_util.py      # 无损流复制合流工具（-c copy）
│   ├── mp4_probe.py        # 零依赖 MP4 Box 元数据探测（Range）
│   ├── downloader.py       # 并发直下 + DASH 分段续传合流 + SSE 广播
│   ├── server.py           # REST API v1 + 双平台 Range 代理 + 静态托管
│   ├── douyin/             # 抖音解析器（ttwid + SSR + 多镜像 + Cookie + yt-dlp）
│   ├── bilibili/           # B 站解析器（WBI + try_look DASH + 多P + durl）
│   ├── xiaohongshu/        # 小红书解析器（H5/Web SSR + originVideoKey + 原图/实况）
│   └── instagram/          # Instagram 解析器（Web SSR + DASH 无损合流 + 最高清图集 + yt-dlp）
└── frontend/
    ├── index.html          # 语义化 HTML5 结构
    ├── css/tokens.css      # 深浅双主题设计令牌
    ├── css/app.css         # 现代 CSS 布局与组件样式
    └── js/
        ├── api.js          # 前后端 API 契约客户端
        ├── icons.js        # 统一线宽 SVG 图标
        ├── toast.js        # Popover 通知组件
        └── app.js          # 核心状态机与交互逻辑
```

> 说明：本工具仅用于个人学习与合规备份自有或获授权的内容，请遵守相关平台条款与版权法规。
