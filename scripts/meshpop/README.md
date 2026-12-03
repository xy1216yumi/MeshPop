# MeshPop 基线对照测试手册（P10）

目标：用**同一批输入**分别跑两组，量化 harness（评估 + 自愈重试）相对直连 TRELLIS 的差异：

- **direct 组**：脚本绕过插件，直连网关，不做 VLM 评估、不重试。
- **harness 组**：前端对话走插件工具，接地评估 + 后台有限次自愈重试。

## 0. 前置确认

- **启动服务**：双击仓库根目录 `start-meshpop.cmd`（黑窗口保持打开，关窗口即停服务）；或在终端跑 `.venv\Scripts\octop.exe run`。
- 服务已启动：浏览器或 `http://127.0.0.1:8088` 返回 200。
- venv 解释器：`D:\AAAApython\Octop_harness\MeshPop\.venv\Scripts\python.exe`
- 指标目录：`MeshPop_data\agents\ZYVMVW\metrics\`
  - `generations.jsonl`：harness 组每次尝试自动写入
  - `baseline_direct.jsonl`：direct 组脚本写入
- 每条文生首跑约 60–90 秒；harness 组若触发重试，最多再跑 2 次（`MESHPOP_RETRY_MAX=3`）。

## 1. 跑 direct 基线组（脚本）

在 PowerShell 中：

```powershell
cd D:\AAAApython\Octop_harness\MeshPop
$py = ".\.venv\Scripts\python.exe"

# 文生：多条提示词用英文逗号分隔
& $py scripts\meshpop\baseline_direct.py --pipeline text `
  --prompts "a simple wooden chair,a cute chibi catgirl with purple hair,a photorealistic metal ring with a diamond,a low-poly stylized house,a glossy red ceramic vase" `
  --rounds 1 --agent ZYVMVW

# 图生：传本地图片路径（逗号分隔）
& $py scripts\meshpop\baseline_direct.py --pipeline image `
  --images "MeshPop_data\agents\ZYVMVW\generated\diamond.png" --rounds 1 --agent ZYVMVW

# 多视图：至少 2 张同物不同角度照片，逗号分隔
& $py scripts\meshpop\baseline_direct.py --pipeline multiview `
  --images "shot1.png,shot2.png,shot3.png" --rounds 1 --agent ZYVMVW
```

提示词较多时可写成 `prompts.txt`（每行一条），用 `--prompts-file prompts.txt`。
每条输入想重复多次取平均，加 `--rounds 2`。

跑完记录追加到 `baseline_direct.jsonl`，终端会打印 `task_id / status / 耗时ms`。

## 2. 跑 harness 组（前端对话）

1. 浏览器打开 `http://127.0.0.1:8088`，登录后进入 **3D 专家**（agent `ZYVMVW`）。
2. **新建一个会话**，逐条发与第 1 步**相同**的提示词（中文也可，工具会翻译；为便于对照，建议直接发英文）。
3. 观察回复：
   - 工具调用 `generate_3d_from_text`（图生为 `generate_3d_from_image`）；
   - 成功时回复含「第 1 次：通过（置信 xx%，归因 …）」与 GLB / 预览视频链接；
   - 若评估建议重试，会自动出现「第 2 次 / 第 3 次」行并标注本轮动作（调参或改写提示词），**不需要你重复发送**；
   - 图生：先上传图片，再发「根据这张图生成 3D 模型」。
4. 一条出结果后再发下一条，避免同一会话内并发串帧。

harness 组记录自动写入 `generations.jsonl`，无需手动操作。

## 3. 聚合对比

```powershell
cd D:\AAAApython\Octop_harness\MeshPop
& .\.venv\Scripts\python.exe scripts\meshpop\aggregate_metrics.py --agent ZYVMVW
```

输出表字段：

| 列 | 含义 |
| --- | --- |
| 样本 | 尝试记录条数 |
| 流水线成功率 | 网关是否跑完（`pipeline_status=success`） |
| 评估通过率 | VLM 判定 `success` 的比例；direct 组未接评估，显示 `-` |
| 平均尝试 | 每条平均跑了几轮（harness 组 >1 即触发过重试） |
| 重试率 | 尝试轮次 >1 的记录占比 |
| 平均生成ms | 单次生成端到端耗时 |

加 `--out report.json` 可把汇总写成 JSON。

## 4. 记录字段（排查用）

`generations.jsonl` / `baseline_direct.jsonl` 每行一条 JSON：

- `group`：`harness` / `direct`
- `pipeline`：`text` / `image` / `multiview`
- `prompt` / `reference`：文生提示词 / 图生图片路径
- `preset`：命中的风格预设 id（harness 文生）
- `params`：本轮采样参数
- `task_id`：网关任务号，可在 A 机 `final_outputs/<task_id>.*` 对照日志
- `pipeline_status`：网关成败；`status`：评估结论（success / retry / unverified）
- `category`：归因分类；`issues`：VLM 列出的问题；`confidence`：评估置信度
- `attempt` / `total_attempts`：第几轮 / 总轮数
- `gen_elapsed_ms`：生成耗时；`eval_elapsed_ms`：评估耗时

## 5. 注意事项

- **公平对照**：两组用同一批提示词、同一时段跑；direct 先跑或 harness 先跑均可，但不要中途改参数。
- 评估为 `unverified`（抽帧失败 / VLM 调用失败）不会触发重试，也不计为评估通过。
- 想暂时关掉自愈重试做对照：把 `.env` 加 `MESHPOP_RETRY_ENABLED=0`，重启服务；恢复改回 `1`。
- 多视图链路（`generate_3d_from_multiview`）尚未接评估，不纳入本次对照。

## 6. 记忆隔离回归与治理（P3）

### 6.1 回归脚本

```powershell
cd D:\AAAApython\Octop_harness\MeshPop
& .\.venv\Scripts\python.exe scripts\meshpop\test_memory_scope.py   # 记忆隔离 22 项
& .\.venv\Scripts\python.exe scripts\meshpop\test_retry_styles.py    # 归因调参 + 风格预设 17 项
& .\.venv\Scripts\python.exe scripts\meshpop\test_eval_multiview.py  # 多视图闭环 + 评估鲁棒 17 项
```

`test_memory_scope.py` 在临时目录的独立记忆库上验证：任务级信息拒写、偏好/项目事实放行并打 scope 标记、session 级原始事件跨会话不可见、user/agent 级跨会话可见；跑完临时目录即删。

`test_eval_multiview.py` 不发网络请求：校验三链路参数起点差异、多视图评估/重试/指标留痕接线、参考图列表编码、首帧抽帧与 JSON 宽松解析（含失败重提取）。

### 6.2 记忆隔离治理脚本 `memory_isolation.py`

内置中间件会把每轮对话捕获为原始事件，并在会话结束时自动提取提升为长期 atom，这条链路不经过插件白名单。治理脚本：

1. 关闭目标 agent 的自动提取/提升（`memory.extract_on_session_end=false`）；原始事件仍按会话留存用于当轮召回，跨会话长期记忆只来自通过白名单的显式 `memory_save`。
2. 扫描现有未撤销 atom，命中任务级白名单模式的按规则软撤销（置 `deprecated_at`，不删行）。

```powershell
# 先 dry-run，只看将改什么
& .\.venv\Scripts\python.exe scripts\meshpop\memory_isolation.py
# 写库并撤销命中 atom
& .\.venv\Scripts\python.exe scripts\meshpop\memory_isolation.py --apply
# 指定 agent
& .\.venv\Scripts\python.exe scripts\meshpop\memory_isolation.py --agent ZYVMVW --apply
```

> 关闭自动提取后，长期沉淀靠模型显式调用 `memory_save`（白名单只放行用户偏好、项目级稳定事实、可复用规则）。

### 6.3 旧会话与漂移清理 `cleanup_legacy.py`

修正工作区路径漂移，并删除 MeshPop 之前的探测会话及其缓存产物；执行前自动备份主库（sqlite 一致性快照）并导出旧会话消息 JSON。

```powershell
# 先 dry-run，列出将删除的线程、消息、轨迹事件、缓存文件与旧 home 目录
& .\.venv\Scripts\python.exe scripts\meshpop\cleanup_legacy.py
# 备份后执行：修配置 + 删记录 + 清缓存 + 清空旧 home 残留
& .\.venv\Scripts\python.exe scripts\meshpop\cleanup_legacy.py --apply
```

- 保留：MeshPop 时代会话、`metrics/` 指标库、当前记忆库中未撤销的原子。
- 删除：`threads / thread_messages / trajectory_events / thread_history_projection / usage_log` 中旧会话行；记忆库对应原始事件；工作区 `generated/`、`inbound/`、旧会话日志与临时脚本；旧 home 残留目录整目录清空。
- 白名单线程清单与保留范围写在脚本顶部常量，改动前先看 `LEGACY_THREADS`。
