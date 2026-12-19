# 订单03 人员晕倒、跌倒识别

面向公安视频巡查场景的本地离线识别服务：对上传图片、视频截帧、时序图片与本机摄像头单帧做**初筛提示**，
对疑似倒地给出检测框、动作判别与持续时间证据，由复核员人工确认。系统不自动定性、不做人脸识别、不向第三方上传数据。

## 项目说明

本作品围绕「视频巡查中发现人员晕倒、跌倒并持续告警」这一公安实战场景，提供一套**本地离线、只做初筛提示**的识别工作台：
上传单张图片、同一机位时序图片、本地视频截帧或本机摄像头单帧即可完成识别，给出检测框、动作判别、持续时间与人工复核闭环。项目亮点：

1. **多模态融合而非单模型硬判**：`fall.pt` 负责倒地 / 坐地 / 站立定位，`fall_scene_classifier.pt` 提供整图场景分，`yolo11n-pose.pt` 做人体关键点复核，CLIP 动作判别器输出 9 类语义（倒地姿态、坐下、蹲下、弯腰、拍照下蹲、系鞋带、躺卧休息、站立或行走、其他场景），多路证据共同决定是否作为候选提示。
2. **正常动作排除，降低误报**：坐下、蹲下、系鞋带、弯腰、拍照下蹲等日常动作可分别开关排除（`score < 0.25` 且对应规则开启时不作为提示），同时高置信定位（≥ 0.80）仍保留给复核员，避免“一刀切”漏掉真实倒地。
3. **持续时间判定，符合 10 秒业务规则**：时序图片、视频抽帧、摄像头连续取帧按相邻帧一对一跟踪，同一画面不重复计时；单帧只给姿态线索，满足持续阈值（默认 10 秒，3–60 秒可配）才提示「疑似持续倒地」。
4. **人工复核闭环与 SQLite 历史记录**：待复核 → 已确认 / 误报 / 已处置，可撤回复核、圈选区域做局部 / 周边辅助核对、人工补报；所有记录落本地 SQLite（`data/history.db`），支持关键词、状态、来源筛选与分页，清空工作台只归档队列、不删历史，历史记录可一键载入工作台。
5. **公安后台专业界面**：浅色 / 深色双主题一键切换，组件、表格、弹窗、状态色均按公安后台规范适配；前端不内置模拟 / 演示数据，队列全部来自本机真实上传推理。
6. **本地离线、合规可控**：不调用外部服务、不上传图片，不做人脸识别与身份关联，不自动定性或处置，结果仅作提示由民警确认。
7. **工程化交付**：业务规则抽为纯函数并由 pytest 覆盖，ruff / Prettier / ESLint / EditorConfig 统一规范，权重与运行数据通过 `.gitignore` 隔离。

## 功能特性

- **单图识别**：`models/fall.pt` 定位倒地 / 坐地 / 站立候选，`models/fall_scene_classifier.pt` 提供整图场景分，
  `models/review_visual.pt` + `review_prompts.pt` + `posture_gate.json` 提供 CLIP 动作判别（坐下、蹲下、系鞋带、弯腰、拍照下蹲、躺卧休息、站立或行走、倒地姿态、其他场景）。
- **正常动作排除**：动作判别为正常动作且规则开启时，弱倒地框不再作为提示；高置信定位（≥ 0.80）仍保留供人工复核。
- **时序 / 视频 / 摄像头取帧**：相邻帧一对一跟踪，按持续时长触发告警；同一画面不重复计时。
- **人工复核**：待复核 → 已确认 / 误报 / 已处置，可撤回复核；支持圈选区域辅助核对与人工补报。
- **历史记录**：记录写入本地 SQLite（`data/history.db`），支持关键词、状态、来源筛选与分页；清空工作台只归档队列不删历史，历史记录可重新载入工作台查看与复核。
- **规则可配置**：持续时间阈值（3–60 秒）、最低置信度（0.20–0.95）、四类正常动作排除开关。
- **主题**：公安后台视觉规范，浅色 / 深色一键切换（`html[data-theme="dark"]` 变量体系）。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 服务端 | Python 3.10 + Flask 3.1（Jinja2 模板） |
| 模型推理 | Ultralytics YOLO 8.4 + PyTorch 2.7（CUDA 11.8，RTX 3050 Ti 4GB） |
| 动作判别 | OpenCLIP ViT 编码器 + 线性门控系数 |
| 前端 | 原生 JavaScript（IIFE，无构建步骤）+ 原生 CSS 变量主题 |
| 测试与质量 | pytest、ruff、Prettier、ESLint、EditorConfig |

## 项目结构

```
app.py                 Flask 路由、事件队列、复核流转、设置与上传接口
fall_rules.py          业务规则纯函数（标签归类、正常动作排除、候选筛选、持续轨迹）
yolo_engine.py         YOLO 封装：FallEngine（定位 + 场景 + 姿态 + 动作判别）与通用 YoloEngine
posture_verifier.py    CLIP 动作判别器（加载 review_visual / review_prompts / posture_gate）
clip_vision.py         视觉编码器前向
dual_fall.py           双模型融合引擎（存在 models/dual_fall.enabled 时启用）
capture_frames.py      视频 / 摄像头单帧取帧与分段
history_store.py       本地 SQLite 历史记录与工作台队列存储（events / settings / meta）
review_assist.py       局部 / 周边对照辅助核对
media_utils.py         图片校验与保存、视频探测与转码抽帧
templates/index.html   页面模板（静态资源带版本参数）
static/js/app.js       页面状态、渲染、复核、设置
static/js/capture.js   本地视频 / 摄像头取帧与上传
static/css/app.css     主题变量与页面样式
tests/                 pytest 业务规则测试
docs/screenshots/      项目运行截图（真实推理与后端接口）
models/                运行权重与动作判别门控（部署时放置）
weights/               公开预训练权重（部署时放置）
datasets/              微调数据集与 YOLO data.yaml（开发用，不随库提交）
```

## 快速开始

### 环境要求

- Windows 10/11，Python 3.10（推荐 conda 环境 `C:\Users\18083\Anaconda\envs\yolov8-env`）
- 如需 GPU 加速：PyTorch CUDA 版本（本机为 `torch 2.7.1+cu118`）
- 可选 Node.js（仅前端格式与检查，运行时不依赖）

### 安装与运行

```powershell
C:\Users\18083\Anaconda\envs\yolov8-env\python.exe -m pip install -r requirements.txt
C:\Users\18083\Anaconda\envs\yolov8-env\python.exe app.py
```

启动后访问：

| 入口 | 地址 |
| --- | --- |
| 业务页面 | `http://127.0.0.1:8103/` |
| 状态快照 | `http://127.0.0.1:8103/api/state` |
| 健康检查 | `http://127.0.0.1:8103/api/health` |

### 权重放置

| 路径 | 说明 |
| --- | --- |
| `models/fall.pt` | 倒地定位检测器（`fallen / sitting / standing`） |
| `models/fall_scene_classifier.pt` | 整图疑似跌倒场景分类器 |
| `models/review_visual.pt`、`models/review_prompts.pt` | CLIP 视觉与文本编码（动作判别） |
| `models/posture_gate.json` | 动作判别线性门控系数与标签 |
| `weights/yolo11n-pose.pt` | 人体关键点复核（缺失时状态提示降级） |
| `weights/yolo11n.pt` 等 | 通用预训练权重（备用） |

### 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | `8103` | 服务监听端口（仅绑定 `127.0.0.1`） |
| `ORDER_MODEL_PATH` | `models/fall.pt` | 指定单一定位权重，降级为通用 `YoloEngine` |
| `ORDER_HISTORY_DB` | `data/history.db` | 历史记录 SQLite 数据库路径 |
| `ORDER_RESTORE_QUEUE_PATH` | 空 | 启动时恢复本地导出的复核队列快照 |

### 常用脚本

```powershell
python -m pytest tests -q     # 业务规则测试（10 项）
python -m ruff check .        # Python 静态检查
npm run format:check          # 前端 Prettier 格式检查
npm run lint                  # 前端 ESLint 检查
```

## 接口概览

| 方法与路径 | 说明 |
| --- | --- |
| `GET /` | 页面入口 |
| `GET /api/state` | 当前事件队列、设置、支持排除项、模型状态 |
| `GET /api/health` | 健康检查与详细模型状态 |
| `POST /api/select` | 切换选中事件 |
| `POST /api/events/<id>/compare` | 局部 / 周边画面辅助核对 |
| `POST /api/events/<id>/review` | 复核动作：`confirm / misreport / dispose / miss / reopen` |
| `POST /api/settings` | 更新阈值与排除开关 |
| `POST /api/capture/frame` | 视频 / 摄像头单帧上传与入库 |
| `POST /api/upload` | 静态图片上传（支持视频 / 摄像头截帧标记） |
| `POST /api/upload_sequence` | 同一机位时序图片上传（2–122 张） |
| `GET /api/sequence_progress/<job>` | 时序上传进度 |
| `GET /api/history` | 历史记录分页查询（`q / status / channel / page / page_size`） |
| `POST /api/history/<id>/restore` | 历史记录重新载入工作台队列 |
| `POST /api/reset` | 清空工作台队列（历史记录保留） |

## 正常动作排除规则

动作判别器输出 `{label, score, gap}`，线性分数越低越倾向该标签。规则判定位于 `fall_rules.py`：

- 映射：`坐下 → exclude_sit`、`蹲下 / 系鞋带 → exclude_squat`、`弯腰 → exclude_bend`、`拍照下蹲 → exclude_photo`。
- 命中条件：对应开关为真，且 `score < 0.25`。
- 效果：弱倒地框不再作为提示（事件标记 `excluded=true`、结果显示“动作排除”）；高置信定位框（≥ 0.80）仍保留供人工复核。
- `躺卧休息`、`站立或行走` 不属于排除表，不自动排除。

## 测试

```powershell
C:\Users\18083\Anaconda\envs\yolov8-env\python.exe -m pytest tests -q
```

- 10 项纯函数测试覆盖动作判别映射、开关与分数门槛、弱框排除 / 高框保留、检测框与易混姿态 IoU 抑制、观察项合并、持续轨迹计时与断帧重置。
- 测试不加载模型权重，可在无 GPU 环境运行。

## 工程规范

- **分层**：`app.py` 只做路由与状态装配；业务规则集中在 `fall_rules.py`（纯函数）；引擎在 `yolo_engine.py`；取帧在 `capture_frames.py`。
- **风格**：ruff（`pyproject.toml`，行宽 120、导入排序、未使用变量等按错误处理）+ Prettier（单引号、分号、2 空格、120 列）+ ESLint 9 flat config + EditorConfig（LF、UTF-8）。
- **提交流程**：`.gitignore` 排除权重、数据集、运行时上传与日志；提交前执行 `ruff check`、`pytest`、`npm run check`。
- **注释**：只解释原因与约束；对外函数保持简短中文说明。

## 项目截图

截图均来自本机真实运行与真实推理（测试图来自 `static/test-cases/` 公开授权样例，不使用模拟数据），存放于 `docs/screenshots/`：

| 编号 | 文件 | 展示内容 |
| --- | --- | --- |
| 1 | `docs/screenshots/01-workspace-light.png` | 浅色主题工作台：素材选择、检测画面、人工复核、本次复核记录 |
| 2 | `docs/screenshots/02-workspace-dark.png` | 深色主题工作台，公安后台视觉规范 |
| 3 | `docs/screenshots/03-detect-fall.png` | 上传真实测试图后的识别结果：检测框、姿态置信度 87%、动作判别 |
| 4 | `docs/screenshots/04-result-detail.png` | 人工复核卡片：初筛姿态、置信度阈值、排除动作与人工复核操作 |
| 5 | `docs/screenshots/05-settings-dialog.png` | 识别规则设置弹窗：置信度阈值、连续倒地持续时间、正常动作排除开关 |
| 6 | `docs/screenshots/06-history-dialog.png` | 历史记录弹窗：SQLite 存储的筛选、分页与载入工作台 |
| 7 | `docs/screenshots/07-normal-action-exclude.png` | 正常动作排除：拍照下蹲被识别为「动作排除」，不作为倒地提示 |
| 8 | `docs/screenshots/08-api-health.png` | 后端接口 `/api/health`：模型加载、设备 CUDA、权重状态 |
| 9 | `docs/screenshots/09-api-history.png` | 后端接口 `/api/history`：SQLite 历史记录分页返回 |

![工作台（浅色）](docs/screenshots/01-workspace-light.png)

![遮挡/倒地识别结果](docs/screenshots/03-detect-fall.png)

![历史记录（SQLite）](docs/screenshots/06-history-dialog.png)

## 合规与红线

- AI 仅对姿态与持续时间做初筛提示，不构成医疗诊断，是否跌倒须由现场人员或复核员确认。
- 本地推理与本地存储，不调用任何外部服务；不上传图片或视频。
- 不做人脸识别与身份关联；不自动处置、不自动定性。
- 前端不内置模拟 / 演示数据，事件队列全部来自本机真实上传推理。

## 已知限制

- 侧卧、遮挡、半身特写等场景可能漏检或需人工补报。
- 动作判别为视觉语义判别，分数不是概率；阈值已在验证集上校准，实际部署可按点位微调。
- 动作判别模型与场景模型任一缺失时，`/api/health` 会标记 `degraded`，页面提示人工核实。