# switch-tvos-perf-kit

<p align="center">
  <a href="./README.md">English</a> | <strong>简体中文</strong>
</p>

[![Version](https://img.shields.io/badge/Version-2.0.0-blue.svg)](./pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B%20%7C%20Zero%20Deps-brightgreen.svg)](#快速上手)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-Antigravity%20%7C%20Claude%20Code%20%7C%20Codex-purple.svg)](#仓库内容)

面向 **Switch → Apple Silicon / Apple TV 4K（tvOS `~2.04 GiB` Jetsam 红线、A15 无硬件 BC GPU）** Metal 与 Vulkan-on-Metal 移植项目的 **v2.0** 通用性能与内存优化工具包：内含 **全模式 GPU BC1–BC7 → ASTC 4×4 及 BC4/BC5 → EAC R11/RG11 硬件压缩转码参考着色器**、多游戏**舰队横向对比 CLI（`fleet` / `--fleet` / `--json`）**、**10 大通用优化支柱手册**与开箱即用的 **AI Agent Skill**。

> **配套存储清理工具：** 安装大型移植包前若遇到 Apple TV 系统隔离区隐藏缓存占满空间，可搭配 [kneeyard126/appletv-cache-reclaim](https://github.com/kneeyard126/appletv-cache-reclaim) 使用。

---

## v2.0 核心升级（10 大支柱）

1. **全模式（Modes `0..7`）GPU `BC7 → ASTC 4×4`（`bc7_to_astc`）**：在 GPU 计算核内完整解码全部 8 种 BC7 模式（含保留模式 8 安全兜底），不透明块编码为单平面 3-bit / 8 级权重（`BlockMode 0x053` + 全 8-bit RGB），彻底消除 CPU 解码 BC7 的上传卡顿。
2. **闭式 GPU `BC4/BC5 → 硬件 EAC R11/RG11`（`bc45_to_eac`）**：将单/双通道遮罩与切线空间法线贴图（含 Unorm 与有符号 Snorm）直接转码为 Apple GPU 原生硬件 `MTLPixelFormatEAC_R11{Unorm,Snorm}`（4 bpp）与 `EAC_RG11{Unorm,Snorm}`（8 bpp），比 `R8`/`RG8` **再省 50%（2×）显存与带宽**且具备 **11-bit** 硬件精度。
3. **Vulkan-on-Metal（`hle_vk`）统一硬件压缩管线**：把同一套私有中转 GPU 计算转码 + Blit 架构扩展至 `VK_FORMAT_BC1..BC7` 游戏。
4. **tvOS `DM_RT=0` 大核调度 + `DM_FPS=60` 防 30Hz 降频锁帧**：消除双 P-core A15 上 Mach 实时线程抢占，杜绝显示链路滑落 30Hz 半刷新率。
5. **Siri 遥控器 `GCMicroGamepad` 原生适配 + `TCP_NODELAY` 单手无障碍辅助栏**：遥控器单手横竖握持模拟摇杆 + 双击/`Menu+A` 触发 `L+R` 过配对弹窗；配套手机手柄 `TCP_NODELAY` 零抖动及 `Auto-A` / `Auto-Run` / 一键 `L+R`、`SL+SR` 辅助宏。
6. **多游戏舰队横向分析器（`switch-perf-kit fleet` / `--fleet` + `--json`）**：一键输出多款游戏的显存水位、Jetsam 安全余量、贴图压缩收益与帧率状态对比表及机器可读 JSON。

---

## 解决什么核心难题？

将 4 GB 级别的现代主机游戏运行在 **Apple TV 4K（第 3 代，A15，4 GB 总内存）** 或 A15/A16 iPhone 上，会直接撞上两堵硬墙：

1. **tvOS `~2.04 GiB` Jetsam 硬上限**：tvOS 不支持 `increased-memory-limit` 权限，前台进程 `physFootprint` 越过 `~2,048 MiB` 即刻触发 `per-process-limit` 强杀。
2. **A15/A16 GPU 缺少硬件 BC1–BC7 解压**：直接解压成未压缩 `RGBA8` / `RG8` 会让贴图显存与采样带宽暴涨 **2×～8×**（单局凭空多出 `600–1,000+ MB` 显存膨胀）。

---

## 实测数据对比

### 案例 1 — 重型竞速游戏（模拟 Apple TV 4K A15 无 BC + 稀疏客体内存，4,800 帧完整赛道实测）

| 指标 | 优化前（解压 RGBA8/RG8） | 优化后（GPU BC→ASTC/EAC + 内存池去常驻 + 预算淘汰） | 变化幅度 |
|---|---:|---:|---:|
| **常驻 GPU 对象显存（wired VRAM）** | `1,346 MB`（峰值 `1,488 MB`） | **`620 MB`** | **`-53.9%`（直降 `726 MB`）** |
| **非 RT RGBA8/sRGB 贴图膨胀** | `648 MB`（419 张） | **`0 MB` RGBA8 → `165 MB` 硬件 ASTC 4×4** | **`-74.5%`（保留原生全 Mip！）** |
| **峰值 / 稳态总 GPU 分配** | `1,850 MB` / `1,708 MB` | **`1,401 MB` / `1,239 MB`** | **`-24.3%` / `-27.5%`** |
| **常驻客体内存池** | `342 MB`（408 个池） | **`83 MB`**（99 个池） | **`-75.7%`（直降 `259 MB`）** |
| **赛道 GPU `p95` / 帧耗时 `p99`** | `6.081 ms` / `18.178 ms` | **`5.572 ms` / `17.706 ms`**（稳锁 60 fps） | **GPU `p95` `-8.4%`** |

### 案例 2 — Apple TV 4K（第 3 代，A15）真机舰队实测

- **大型派对棋盘游戏（原 `2,123 MiB` Jetsam 闪退）**：收敛 `MTL4CommandAllocator`（`ALLOC_MAX 96 → 36`）+ `DM_PRESENT_MAX_WIDTH=1280` + `DM_RT=0` + `DM_FPS=60` 后，真机 `physFootprint` 从 **`1,589 MiB` 降至 `1,053 MiB`**（余量近 `1 GiB`），Present GPU `p50` 提速 **6 倍**，11,700+ 帧稳锁 60.0 fps 零闪退。
- **大型 3D 平台动作游戏**：开启 `DM_PRESENT_MAX_WIDTH=1280` 后，Present GPU `p50` 提速 **14.5 倍**（`2.784 ms → 0.191 ms`），真机 `physFootprint` 从 **`889 MiB` 降至 `734.5 MiB`**。

---

## 仓库内容

| 模块 | 路径 | 用途 |
|---|---|---|
| **诊断、预算与舰队对比 CLI** | [`src/switch_perf_kit/`](src/switch_perf_kit/) | 零依赖 Python 3 CLI：`analyze-log`、`analyze-jetsam`、`ab-compare`、`budget`、`fleet`（支持 `--fleet` / `--json`） |
| **v2 全模式 GPU ASTC + EAC 着色器** | [`reference/bc_to_astc_eac_v2.metal`](reference/bc_to_astc_eac_v2.metal) | 独立 MIT 开源 Metal 计算核：`bc_to_astc`（BC1–3）、`bc7_to_astc`（全模式 0–7）、`bc45_to_eac`（EAC R11/RG11） |
| **v1 经典 BC1–3 → ASTC 着色器** | [`reference/bc_to_astc4x4.metal`](reference/bc_to_astc4x4.metal) | 向后兼容的轻量级 BC1/BC2/BC3 → ASTC 4×4 计算核 |
| **10 大优化支柱手册（中英双语）** | [`docs/PLAYBOOK.zh-CN.md`](docs/PLAYBOOK.zh-CN.md) / [`docs/PLAYBOOK.md`](docs/PLAYBOOK.md) | 完整 v2.0 引擎架构设计与避坑护栏（同步镜像保留于 `reference/`） |
| **AI Agent Skill** | [`SKILL.md`](SKILL.md) / [`skills/switch-tvos-perf-kit/SKILL.md`](skills/switch-tvos-perf-kit/SKILL.md) | 供 Antigravity、Claude Code、Codex 直接加载复用的 v2.0 优化技能 |
| **离线单元测试** | [`tests/test_perf_kit.py`](tests/test_perf_kit.py) | 25+ 项离线单测：覆盖日志/舰队解析、EAC/BC7/ASTC 数学表与 Metal 真实编译校验 |

---

## 快速上手

```bash
# 本地安装（Python 3.9+，零第三方依赖）
pip install -e .

# 1. 测算 v1 (ASTC) 与 v2 (GPU ASTC + EAC R11/RG11) 显存节省及 Apple TV 4K 推荐环境变量
switch-perf-kit budget --device appletv-4k-a15 --bc1 40 --bc23 60 --bc7 30 --bc4 20 --bc5 35

# 2. 分析单款游戏运行期日志与逐帧耗时 TSV（含 30Hz 掉帧诊断建议）
switch-perf-kit analyze-log game.log --tsv frames.tsv --start-frame 3300

# 3. 多游戏舰队横向对比表（或加 --json 输出结构化 JSON）
switch-perf-kit fleet \
  --entry "RacingTitle=racing.log:racing_frames.tsv" \
  --entry "PartyBoard=party.log:party_frames.tsv" \
  --entry "Platformer3D=platformer.log" \
  --device appletv-4k-a15

#    （亦支持顶层 --fleet 简写 + --json）
switch-perf-kit --fleet "RacingTitle=racing.log:racing_frames.tsv" --fleet "PartyBoard=party.log" --json

# 4. 解析 Apple TV / iOS 的 JetsamEvent-*.ips 内存强杀日志
switch-perf-kit analyze-jetsam JetsamEvent-2026-12-04.ips

# 5. 生成优化前后 Markdown 或 JSON 对比报告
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
