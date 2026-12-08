# switch-tvos-perf-kit

**[English](README.md) | [简体中文](README.zh-CN.md)**

面向 **Nintendo Switch → Apple Silicon / Apple TV 4K（tvOS `~2.04 GiB` Jetsam 红线、A15 无硬件 BC GPU）** Metal 移植项目的通用性能与内存优化工具包，内含 **GPU BC → ASTC 4×4 硬件压缩转码参考着色器**、零依赖诊断/对比 CLI、7 大通用优化手册与开箱即用的 AI Agent Skill。

> **配套存储清理工具：** 安装大型 Switch 移植包前若遇到 Apple TV 隐藏缓存占满空间，可搭配 [kneeyard126/appletv-cache-reclaim](https://github.com/kneeyard126/appletv-cache-reclaim) 使用。

---

## 解决什么核心难题？

将 4 GB 级别的现代 Nintendo Switch 游戏移植到 **Apple TV 4K（第 3 代，A15，4 GB 总内存）** 或 A15/A16 iPhone，会直接撞上两堵硬墙：

1. **tvOS `~2.04 GiB` Jetsam 硬上限**：tvOS 不支持 `increased-memory-limit` 权限，前台进程 `physFootprint` 一旦越过 `~2,048 MiB` 就会触发 `per-process-limit` 闪退。
2. **A15/A16 GPU 缺少硬件 BC1–BC7 解压**：直接把 Switch 的 BC1–BC7 贴图解压成未压缩 `RGBA8`，会让贴图显存与 GPU 采样带宽暴涨 **4×～8×**（单局凭空多出 `600–1,000+ MB` 显存膨胀）。

本仓库把经过实测验证的 **7 大通用引擎级优化方法**——核心是 **零搜索闭式 GPU BC1/2/3 + CPU BC7 → 硬件 ASTC 4×4 实时转码（Metal `reverse_bits()` 单周期组装）** 与 **预算驱动的闲置打包纹理淘汰**——完整沉淀成开源工具、参考实现与 AI Skill。

---

## 实测数据对比

### 案例 1 — 重型竞速游戏（`v4.0.1`，模拟 Apple TV 4K A15 无 BC + 稀疏客体内存，4,800 帧完整赛道实测）

| 指标 | 优化前（解压 RGBA8） | 优化后（BC→ASTC 4×4 + 内存池去常驻 + 预算淘汰） | 变化幅度 |
|---|---:|---:|---:|
| **常驻 GPU 对象显存（wired VRAM）** | `1,346 MB`（峰值 `1,488 MB`） | **`620 MB`** | **`-53.9%`（直降 `726 MB`）** |
| **非 RT RGBA8/sRGB 贴图膨胀** | `648 MB`（419 张） | **`0 MB` RGBA8 → `165 MB` 硬件 ASTC 4×4** | **`-74.5%`（保留原生全 Mip！）** |
| **峰值 / 稳态总 GPU 分配** | `1,850 MB` / `1,708 MB` | **`1,401 MB` / `1,239 MB`** | **`-24.3%` / `-27.5%`** |
| **常驻客体内存池** | `342 MB`（408 个池） | **`83 MB`**（99 个池） | **`-75.7%`（直降 `259 MB`）** |
| **赛道 GPU `p95` / 帧耗时 `p99`** | `6.081 ms` / `18.178 ms` | **`5.572 ms` / `17.706 ms`**（稳锁 60 fps） | **GPU `p95` `-8.4%`** |

### 案例 2 — Apple TV 4K（第 3 代，A15）真机实测

- **大型派对棋盘游戏（原 `2,123 MiB` Jetsam 闪退）**：收敛 `MTL4CommandAllocator`（`ALLOC_MAX 96 → 36`）+ 限制 Present 宽度（`DM_PRESENT_MAX_WIDTH=1280`）+ 内存池与上传中转紧致回收后，真机 `physFootprint` 从 **`1,532–1,589 MiB` 降至 `1,053 MiB`**（可用余量达 `1,044 MiB`），Present GPU `p50` 提速 **6 倍**，11,700+ 帧稳锁 60.0 fps 零闪退。
- **大型 3D 平台动作游戏**：开启 `DM_PRESENT_MAX_WIDTH=1280` 后，Present GPU `p50` 提速 **14.5 倍**（`2.784 ms → 0.191 ms`），真机 `physFootprint` 从 **`852–889 MiB` 降至 `734.5 MiB`**。

---

## 仓库内容

| 模块 | 路径 | 用途 |
|---|---|---|
| **诊断与预算 CLI** | [`src/switch_perf_kit/`](src/switch_perf_kit/) | 零依赖 Python 3 命令行工具：`analyze-log`、`analyze-jetsam`、`ab-compare`、`budget` |
| **GPU BC → ASTC 4×4 着色器** | [`reference/bc_to_astc4x4.metal`](reference/bc_to_astc4x4.metal) | 独立 MIT 开源的 Metal 计算着色器，实现 BC1/BC2/BC3 → ASTC 4×4 闭式硬件转码 |
| **7 大优化支柱手册** | [`reference/PLAYBOOK.zh-CN.md`](reference/PLAYBOOK.zh-CN.md) / [`PLAYBOOK.md`](reference/PLAYBOOK.md) | 完整架构设计与 6 条避坑护栏（蓝通道收缩反转、立方体贴图防品红、淘汰防悬空视图等） |
| **AI Agent Skill** | [`SKILL.md`](SKILL.md) / [`skills/switch-tvos-perf-kit/SKILL.md`](skills/switch-tvos-perf-kit/SKILL.md) | 可直接供 Antigravity、Claude Code、Codex 加载复用的通用优化技能 |
| **离线单元测试** | [`tests/test_perf_kit.py`](tests/test_perf_kit.py) | 验证日志解析、Jetsam 剖析、ASTC range-47 `C=22` 数学表与 CLI 端到端行为 |

---

## 快速上手

```bash
# 本地安装（Python 3.9+，零第三方依赖）
pip install -e .

# 1. 测算 BC -> ASTC 4x4 显存节省并生成 Apple TV 4K 推荐环境变量
switch-perf-kit budget --device appletv-4k-a15 --bc1 40 --bc23 60 --bc7 30 --bc4 20 --bc5 35

# 2. 分析运行期 Metal/NVN 日志与逐帧耗时 TSV，自动输出瓶颈与优化建议
switch-perf-kit analyze-log game.log --tsv frames.tsv --start-frame 3300

# 3. 解析 Apple TV / iOS 的 JetsamEvent-*.ips 内存强杀日志
switch-perf-kit analyze-jetsam JetsamEvent-2026-12-04.ips

# 4. 自动生成优化前后 Markdown 对比表
switch-perf-kit ab-compare \
  --before-log before.log --after-log after.log \
  --before-tsv before.tsv --after-tsv after.tsv \
  --start-frame 3300
```

---

## 运行单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## 合规声明

本仓库**仅包含原创工程工具、参考着色器、文档与单元测试**，不包含任何游戏文件、ROM、密钥、固件或受版权保护素材。

## 许可证

[MIT](LICENSE)
