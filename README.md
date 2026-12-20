# 澄影 PureDy · 抖音无损原画下载器

克制、零广告、字节级无损直出的抖音视频 / 图集 / 实况图下载器。前后端采用统一 REST API v1 + SSE 实时事件流契约，默认同源一键启动，也支持前后端独立分离部署。

## 核心特点

- **真正无损原画母版**：主力解析自动探测 `aweme.snssdk.com/aweme/v1/play/?ratio=default` —— 直接命中字节跳动 TOS **未转码原始母版路径 (`tos-cn-v-*`)**，保留原始分辨率（如 2K / 1080P）、原始帧率（如 60fps）、原始码率与 AAC 音轨，全程无水印、零二次重编码。
  - 在本机实测同一条视频时，普通 `ratio=1080p` 转码流仅 **8.65 MB / 514 kbps**，而本工具直连的原画母版流高达 **109.41 MB / 6505 kbps (2558×1436)** —— 码率相差 **12.6 倍**。
- **零依赖 MP4 Box 元数据探测器**：通过两次轻量化 HTTP Range 字节请求（无需安装 `ffprobe` / `ffmpeg`），直接解析 MP4 `moov` / `tkhd` / `mdhd` / `stsd` / `stsz` 原子，精准展示每档流的真实分辨率、编码（H.264 / HEVC / AV1）、帧率、码率、音轨与精确文件大小。
- **多策略解析回退**：`ttwid` 自动注册 → `iesdouyin` SSR `_ROUTER_DATA`（免 Cookie 主力） → 可选抖音 Web Cookie 增强 `bit_rate` 表 → 可选本地 `yt-dlp` 兜底。
- **高可靠下载引擎**：多线程并发队列、`.part` 断点续传、原子重命名、MP4 / 图片魔数校验（防误存错误页面）、可选 SHA-256 哈希校验、SSE 实时进度与剩余时间估算。
- **完整媒体类型**：单条/批量（最多 20 条）解析、口令文本自动提取链接、视频（原画母版 / 1080P 高兼容 / 720P）、图集原图（支持多选与灯箱预览）、实况图 LivePhoto 视频轨、无水印封面与原声音频。

## 设计与开源参考

- **交互架构参考 [imputnet/cobalt](https://github.com/imputnet/cobalt)**：极简聚焦的输入体验——"粘贴链接 → 检视真实画质参数 → 一键原流直下"，无弹窗广告与多余装饰。
- **解析思路参考 [Evil0ctal/Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) 与 [JoeanAmier/TikTokDownloader](https://github.com/JoeanAmier/TikTokDownloader)**：多引擎回退、按 `原始母版 > 分辨率 > 帧率 > 码率 > 体积` 排序、Cookie 增强与完整元数据提取。
- **视觉语言参考 Linear / Vercel Geist / shadcn/ui**：严格中性单色阶层（深色曜石 `#09090b` / 浅色纸面 `#fafafa`）、`1px` 发丝边框、高对比黑白反色主按钮、`tabular-nums` 等宽数字展示技术规格，遵循深浅色系统自适应与原生无障碍语义。

## 快速启动

### 方式一：独立运行 EXE（推荐，无需安装 Python）

直接双击 **`dist/PureDy.exe`**（约 19.5 MB，单文件免安装）：
- 无黑框控制台，自动以独立应用窗口（优先 Edge / Chrome `--app` 模式，否则默认浏览器）打开界面
- 右下角系统托盘常驻，支持「打开窗口 / 在浏览器中打开 / 打开下载目录 / 退出程序」
- 自动在 `PureDy.exe` 同级目录生成 `data/` 与 `downloads/`，移动 EXE 即可便携使用
- 重复双击会自动唤起已运行实例界面，不重复启动进程

如需自行重新打包，双击 **`build_exe.bat`** 或执行：

```bash
pip install -U httpx pyinstaller pystray pillow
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
| `POST` | `/api/v1/parse` | 单条解析（支持完整分享口令、短链、长链、纯 ID） |
| `POST` | `/api/v1/parse/batch` | 批量解析（最多 20 条） |
| `POST` | `/api/v1/downloads` | 创建下载任务（视频 / 图集 / 实况 / 封面 / 原声） |
| `GET` | `/api/v1/tasks` | 获取下载任务队列 |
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
│   └── PureDy.exe          # 独立免安装 Windows 可执行程序（含前端与证书）
├── puredy.spec             # PyInstaller 打包配置
├── build_exe.bat           # 一键重新构建 EXE 脚本
├── assets/
│   └── puredy.ico          # 多分辨率单色应用图标
├── run.py                  # 统一启动入口（单实例、托盘、应用窗口）
├── start.bat               # Windows 源码一键启动脚本
├── requirements.txt        # 依赖清单（仅 httpx）
├── backend/
│   ├── config.py           # 设置读写与 Cookie 脱敏
│   ├── storage.py          # SQLite 任务与历史持久化
│   ├── mp4_probe.py        # 零依赖 MP4 Box 元数据探测（Range）
│   ├── downloader.py       # 并发无损直下引擎 + 断点续传 + SSE 广播
│   ├── server.py           # REST API v1 + Range 预览代理 + 静态托管
│   └── douyin/
│       ├── extractor.py    # 分享口令提取与短链解析
│       └── client.py       # ttwid + SSR + Cookie 增强 + yt-dlp 兜底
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
