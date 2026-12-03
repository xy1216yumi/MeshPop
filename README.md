# MeshPop

> Agent 驱动的 3D 内容生成工作台 —— 把「一张图 / 一句话 / 多视角照片」直接变成可下载、可预览的 3D 模型。

![MeshPop](assets/hero.jpg)

MeshPop 基于开源 Agent Harness（[Octop](https://github.com/TencentCloud/Octop)，MIT License）二次开发：保留其会话、工具调度、技能与插件体系，前端改造成 MeshPop 品牌与 3D 作品库，并在算法侧以插件（`plugins/generate-3d`）接入远程 3D 生成网关。用户只发图片或一句话，Agent 负责判断该走哪条流水线、传什么参数、失败后怎么重试，最后把 GLB 与预览视频直接回填到对话里。

## 核心能力

![能力链路](assets/pipeline.jpg)

五个生成入口，一个 Agent 统一编排，三类产物（GLB 模型 / 预览视频 / 作品库归档）。

| 能力 | 工具 | 后端 | 说明 |
| --- | --- | --- | --- |
| 文生 3D | `generate_3d_from_text` | `POST /api/generate_text` | 中文描述 → 英文提示词 → 单图生成 → 重建 |
| 图生 3D | `generate_3d_from_image` | `POST /api/generate` | 单图重建，带 VLM 质量评估与参数重试 |
| 多视图重建 | `generate_3d_from_multiview` | `POST /api/generate_multiview` | 2–4 张同物不同角度联合重建 |
| 局部重绘 | `smart_edit_3d` | `POST /api/repaint` | 颜色 / 材质 / 光照重绘后再重建 |
| 语义分割 | `segment_and_generate` | `POST /api/segment` | SAM2 分割多物体，逐件输出并可分别生成 |

## 界面一览

以下均为本地实际运行 MeshPop 时的页面截图（`.\start-meshpop.cmd` 启动后访问 `http://127.0.0.1:8088`），不是示意图。

![对话与模型预览](assets/ui-preview.jpg)

对话即操作：左侧是专家与会话列表，右侧整条链路都在同一个会话里完成——一句话或一张图 → Agent 判断该走哪条流水线 → GLB 内嵌 360° 预览（可拖动旋转、滚轮缩放、直接下载）→ 预览视频与产物一并回填到对话。

### 质量评估：通过的一轮

![评估通过](assets/demo-eval-pass.jpg)

`质量评估（置信度 62%，结论：通过）`，逐维度给出结构完整性 / 风格一致性 / 目标一致性 / 纹理材质 / 渲染伪影的结果与依据，而不是一句「看起来还行」。这一轮结构完整性、风格一致性均为「通过」，其余三项为「基本通过」。

### 质量评估：未通过并触发自愈重试

![评估与归因](assets/demo-eval-retry.jpg)

顶部评估卡片给出总判断（建议重试 / 缺部件 / 置信度 72%）与五维标记（通过 ✓ / 警告 ! / 失败 ✗），下面「自愈轮次（3）」逐轮列出每轮的问题与归因，Agent 据此决定下一轮是补采样步数、收紧 guidance 还是改写提示词。评估不合格时如实报「建议重试」，不粉饰结果。

## 架构

```mermaid
flowchart LR
  U[用户] --> FE[MeshPop 前端<br/>React + Vite]
  FE <--> K[Octop 内核<br/>FastAPI :8088]
  K <--> P[plugins/generate-3d<br/>工具注册 / 作用域 / 评估 / 重试]
  P <--> G[生成网关 :8080<br/>任务队列 / 轮询 / 静态产物]
  G --> T[TRELLIS :7860<br/>图 → 3D]
  G --> S[SDXL :5000<br/>局部重绘]
  G --> M[SAM2 :5001<br/>语义分割]
```

- **本地机**：只跑 Agent 内核与前端，不做推理，通过 `MESHPOP_GATEWAY_URL` 指向 GPU 机网关。
- **GPU 机**：TRELLIS / SDXL / SAM2 三套环境相互隔离，由网关统一编排任务、轮询状态、回传产物。
- **插件**：`plugins/generate-3d` 是唯一与算法侧耦合的模块，其余均为通用 Harness 能力。

## 快速开始

环境要求：Python 3.12、Node.js 18+、一台可访问的 GPU 生成网关。

```powershell
# 1. 准备配置
copy .env.example .env      # 填入网关地址与 VLM Key

# 2. 安装后端依赖
uv sync                     # 或 pip install -e .

# 3. 构建前端（仓库不含构建产物，首次必须执行）
cd dashboard; npm install; npm run build; cd ..

# 4. 启动（脚本内部固定 OCTOP_HOME 指向 ..\MeshPop_data）
.\start-meshpop.cmd
#    等价手动启动：
#    .\.venv\Scripts\octop.exe run      # 默认 http://127.0.0.1:8088
```

**运行数据目录**：专家工作区、`octop.db`（会话与消息）、记忆库、插件运行副本都放在 `OCTOP_HOME` 内，默认 `~/.octop`。建议将它放在仓库**同级**的 `MeshPop_data` 目录（如 `<上级目录>\MeshPop_data`），刻意不进仓库——里面含聊天记录与密钥表，一旦误提交就会泄露。

**前端开发**：

```powershell
cd dashboard
npm install
npm run build     # 产物输出到 src/octop/dashboard
```

## 配置项

全部通过环境变量 / env 文件注入，代码中不含任何密钥与地址。

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `MESHPOP_GATEWAY_URL` | 是 | 生成网关根地址，如 `http://<host>:<port>`（不含 `/api`） |
| `MESHPOP_VLM_API_KEY` | 是 | 质量评估 VLM 的 API Key |
| `MESHPOP_VLM_BASE_URL` | 否 | 默认 `https://api.deepseek.com` |
| `MESHPOP_VLM_MODEL` | 否 | 默认 `deepseek-flash` |
| `MESHPOP_VLM_TIMEOUT` | 否 | 默认 60 秒 |
| `MESHPOP_POLL_INTERVAL_MIN/MAX` | 否 | 任务轮询间隔（秒），默认 3 / 6 |
| `MESHPOP_EVAL_ENABLED` | 否 | 接地评估开关，默认开 |
| `MESHPOP_EVAL_FRAMES` | 否 | 评估抽帧数，默认 4（1–8） |
| `MESHPOP_EVAL_MIN_CONFIDENCE` | 否 | 重试所需最低置信度，默认 0.5 |
| `MESHPOP_RETRY_ENABLED` | 否 | 自愈重试闭环开关，默认开 |
| `MESHPOP_RETRY_MAX` | 否 | 总尝试次数（含首跑），默认 3（1–5） |
| `MESHPOP_AGENTS_ROOT` | 否 | 工作区根目录，默认 `~/.octop/agents` |

查找顺序：`MESHPOP_ENV_FILE` → `~/.octop/env` → `~/.octop/.env` → 项目根 `.env` → 当前目录 `.env`；进程环境变量始终优先。

## 目录结构

```
src/octop/            Agent 内核（会话、工具、记忆、技能、渠道）
dashboard/            前端源码（React + Vite）
plugins/generate-3d/  3D 生成插件（工具注册 / 评估 / 重试 / 作用域）
tests/                后端测试
scripts/              运维与对照实验脚本
docker/               容器化部署
assets/               README 配图
```

## 关键改造

### v0.2 会话级资产作用域

原版插件用 `glob` 在整个 `~/.octop/agents` 里按文件名找图，并取 `matched[0]`（最旧的一张）。由于 Octop 的隔离单位是 Agent 而非 Conversation，同一专家下的对话共享 `inbound/`、`generated/`、`outbound/`，于是「换了个问题还在用上一轮的图」。

改造后（`plugins/generate-3d/scope.py`）：

1. **作用域键**：从工具上下文 `get_config()["configurable"]` 取 `agent_id` + `thread_id`，缺失时退化为 `session_key`。
2. **资产索引**：每次成功解析的图片登记到 `~/.octop/scopes/<agent>/<thread>/assets.json`，带 `asset_id`、路径、尺寸、来源与生成结果。
3. **解析顺序**：`asset_id` → 会话内绝对路径 → 本会话索引同名 → 本 thread 历史消息路径 → 会话时间窗内同 agent 文件（取最新）→ 报错。
4. **删除全局 glob**：跨对话旧文件因早于 `threads.created_at` 被时间窗挡掉；找不到就明确报错并列出可用 `asset_id`，绝不「猜一张图」。

### v0.3 接地质量评估

原来的 `evaluate_3d_quality` 只把**原图**喂给 VLM，提示词里写着「请你在脑海中假设你看到了这个 3D 模型」——等于让模型凭想象打分。现在 `evaluate.py` 把评估拉回可观测事实：

1. 下载网关返回的预览视频；
2. 用 `imageio-ffmpeg` 自带二进制均匀抽 N 帧（默认 4 帧，`scale=min(640,iw)`）；
3. 把「原图 + 渲染帧」一起送 VLM，要求输出 `{status, confidence, issues, suggestion}`；
4. `confidence < 0.5` 时不重试，任何一步失败返回 `unverified` 而不是假装通过；
5. 结论与耗时写入 `assets.json` 的 `eval` 字段，形成可回溯的质量基线。

### v0.4 会话作用域记忆

内置 `memory_save / memory_search` 把所有内容写进 Agent 级全局原子库，写入不带来源会话，召回也不隔离——本轮任务的图、模型链接、参数、评估结论会被提升成长期记忆，污染后续对话。

`memory_scope.py` 在插件层用同名工具覆盖内置实现（不改第三方包）：

1. **写入白名单**：命中任务级信号（文件 / 资产路径、本机绝对路径、网络地址、任务标识、本轮指代、评估结论、本次生成参数）一律拒绝写入；允许项分 `user`（长期偏好、称呼、语言等）与 `agent`（项目级稳定事实、可复用规则），并把 `agent_id / thread_id / kind` 打到原始事件的 `metadata.scope`。
2. **召回过滤**：`memory_search` 返回后按作用域过滤——`session` 级只在同一 thread 可见，`agent / user` 级跨会话可见；旧库中无标记的历史原子按 `legacy` 保留，不做破坏性迁移。

### v0.5 任务帧边界

会话级作用域只到 thread：同一对话里先后做多个任务时，旧图仍会被按文件名兜底到当前任务。`scope.py` 在 thread 内再加一层**任务帧**：

1. **切帧**：thread 内按最新一条用户消息切帧（帧 id = 该消息 seq），本轮的输入图、参数、产物归同一帧；
2. **解析优先级**：`asset_id` 可跨帧显式引用；文件名只在当前帧匹配；
3. **回写**：生成结果按 `asset_id` 挂回对应帧的资产，旧索引自动迁移到 `default` 帧。

### v0.6 自愈重试闭环与风格预设

v0.3 的评估只打分不行动；v0.6 把它接成闭环：

1. **归因分类**：VLM 结构化输出增加 `category`（缺部件 / 比例失调 / 纹理材质 / 渲染伪影 / 风格不符 / 未归类），同时支持图生（原图作参照）与文生（提示词作参照）两条链路。
2. **有限次自愈重试**（`retry.py`）：评估为 `retry` 且置信度达标才进入重试，总次数受 `MESHPOP_RETRY_MAX` 限制；按归因决定动作——几何类补采样步数，比例类收紧 SLAT guidance，纹理类提 SS guidance，风格类不改参数、由 VLM 改写提示词；所有参数压在安全区间内。
3. **过程透明可回溯**：每轮参数、任务号、评估结论、耗时写入 `metrics/generations.jsonl`，最终回复按轮次列出通过 / 重试与归因。
4. **风格预设库**（`styles.py`）：Q 版可爱 / 写实 / 低多边形 / 材质质感 / 3D 打印件五套预设，命中中文或英文风格词后自动装配提示词锚点与参数覆盖。
5. **基线对照**：`scripts/meshpop/baseline_direct.py` 绕过插件直连网关跑同一批输入，`aggregate_metrics.py` 汇总 harness / direct 两组的成功率、通过率、平均尝试次数与生成时延。

### v0.7 产物预览与媒体信封

1. **产物媒体信封**（`retry.py` `media_envelope()`）：生成工具成功后不再返回纯 markdown 外链，而是组装结构化 JSON 信封——`video` 块（MP4 内嵌播放器）+ `file` 块（GLB 下载卡片，`model/gltf-binary`）+ `text` 块（评估报告）+ `image` 块（分割 / 中间结果图）；外链直连静态服务，产物不落本地工作区。
2. **scope 上下文修复**：工具节点内优先从 `langgraph.config.get_config` 取 `agent_id / thread_id`，修复缺上下文时退化为 `unknown-agent / unscoped` 导致的指标错目录与记忆拒写。
3. **记忆隔离加固**：关闭内置「会话结束自动提取提升」；历史泄漏的任务级 atom 软撤销（`deprecated_at`，检索默认排除）。
4. **工作区漂移修正**：`workspace_dir` 指回 `OCTOP_HOME` 下工作区。

### v0.8 多视图闭环与品牌收敛

- 多视图链路接入评估与归因重试，参考图组与渲染帧一起送 VLM；参数起点按链路差异化。
- 抽帧与解析鲁棒性：首帧贴近起点 + 其余均匀分布；VLM 非 JSON 返回时按严格 schema 重提取一次。
- 前端面向用户称呼统一为 MeshPop（保留 `octop` 小写技术串），侧边栏瘦身、快速开始卡片改为 3D 场景、单专家锁定防误操作。

### v0.9 3D 分割链路治理

分割最初只有「整图 + 少数部件」的粗糙结果，逐层排查后做了四项修复与一个策略改造：

1. **假 RGBA**：SAM2 输出 RGBA 时只设 alpha、未清 mask 外 RGB，导致分割图看起来仍是整图。新增 `_render_masked()`：mask 外 RGB 置白、alpha=0。
2. **字段缺失**：服务端补 `area`（box 分支取 `mask.sum()`，自动分支取 `m["area"]`），插件侧改 `.get()` 容错。
3. **网关丢参数**：`/api/segment` 原来只收 `file`，`boxes` 被静默丢弃。补 `boxes: Form(None)` 并透传，box 提示模式才真正生效。
4. **部件截断**：自动模式 `sorted(...)[:3]` 硬截断，无背景图时只回前 3 个部件。改为按面积过滤碎屑后返回全部有效部件（上限 20）。
5. **金属架分离策略**：对白底商品图走「背景补集 − 部件并集」，把 SAM2 检出的各宝石从主体中扣除，剩余部分即金属骨架；非白底图自动降级为返回全部部件，不报错。

分割结果同样走媒体信封回传，前端可直接目视核对每个部件的掩码。

### RTX 50 系与 sm_120 兼容

在 RTX 5090（sm_120）上遇到两类问题并修复：`diff_gaussian_rasterization` 的虚假 CUDA OOM（实为显存统计误报），以及 TRELLIS 后台启动死锁。修复后 TRELLIS 在 50 系显卡可稳定出图，日志统一收敛到单一 combined 文件便于追踪。

## 已知问题与路线图

- **模型给框不可靠**：绑定的评测模型为 reasoning 型，思考链与最终 tool call 参数可能脱节，表现为「声称传了框、实际参数为空」。当前靠插件空参兜底取本轮图；更稳的做法是换非 reasoning 视觉模型，或在工具内部做自动检测。
- **非白底图的分割上限**：渐变 / 深色背景无法稳定分离出背景掩码，只能返回部件，拿不到主体骨架。
- **薄片镂空物体的重建上限**：单图重建对「薄 + 镂空 + 高反光」物体只能得到薄壳，厚度与刻面损失属算法边界，需多视角输入才能实质改善。
- **服务常驻策略**：SDXL / SAM2 为省显存默认不随开机启动，重启后需手动拉起。
- **执行层边界**：目前仅在工具描述中约束 Agent 不得绕过流水线自写脚本，尚未在执行层硬拦截。
- **基线样本量**：对照脚本已就绪，需用同一批输入扩样后给出稳定的成功率 / 重试 / 时延对照。

## 仓库边界

模型权重（TRELLIS / SDXL / SAM2 的 checkpoint）、生成产物（GLB / MP4）与 `MeshPop_data`（含聊天记录、密钥表）均不入版本库，需在目标机器上自行准备。`.env` 由 `.env.example` 复制后填入自己的密钥。

## 第三方依赖与许可

本仓库**不包含**下列模型的权重，仅通过 HTTP 调用远程推理服务；如需自行部署，请遵守各自许可证。

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| [Octop](https://github.com/TencentCloud/Octop) | Agent Harness 底座（本仓库主体） | MIT |
| [TRELLIS](https://github.com/microsoft/TRELLIS) | 图像 / 文本 → 3D 重建 | MIT |
| [Segment Anything 2](https://github.com/facebookresearch/sam2) | 图像语义分割 | Apache-2.0 |
| [Stable Diffusion XL](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0) | 图像局部重绘 | CreativeML Open RAIL++-M |
| [model-viewer](https://github.com/google/model-viewer) | 前端 GLB 内嵌预览 | Apache-2.0 |
| [FastAPI](https://github.com/fastapi/fastapi) / [React](https://react.dev) | 后端框架 / 前端框架 | MIT |
| [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) | 预览视频抽帧 | BSD-2-Clause（随附 ffmpeg 二进制遵循其自身许可） |

README 中除标注「示意」的插图（`assets/hero.jpg`、`assets/pipeline.jpg` 为 AI 生成的形态示意图）外，「界面一览」一节的三张截图为本地运行时的真实页面，标注的数据与结论均来自实际运行结果，能力与参数也都对应仓库内实际实现。

## 上游与许可

本项目基于 Octop 二次开发，遵循 MIT License 并保留原始版权声明，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。MeshPop 自有部分（品牌资源、`plugins/generate-3d`、作用域与评估改造、README 与配置样例）同样以 MIT 发布。
