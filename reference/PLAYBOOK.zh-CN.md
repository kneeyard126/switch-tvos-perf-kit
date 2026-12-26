# Switch → Apple Silicon / Apple TV 4K（2 GiB Jetsam 红线）通用性能与内存优化手册 v2.0（10 大支柱）

[English](PLAYBOOK.md) | [简体中文](PLAYBOOK.zh-CN.md)

将重型 4 GB 主机游戏移植到 Apple Silicon——尤其是 **Apple TV 4K（第 3 代，A15，4 GB 总内存）** 与 A15/A16 iPhone——会直接面对三道平台级硬墙：

1. **tvOS `~2.04 GiB` Jetsam 硬上限**：tvOS 不支持 `com.apple.developer.kernel.increased-memory-limit`，前台进程 `physFootprint` 一旦越过 `~2,048 MiB` 立即触发 `per-process-limit` 强杀。
2. **A15/A16 GPU 缺少硬件 BC1–BC7 解压（`supportsBCTextureCompression == false`）**：直接解压为 `RGBA8` / `RG8` 会让贴图显存与采样带宽暴涨 **2×～8×**（单局凭空多出 `600–1,000+ MB` 显存膨胀）。
3. **tvOS 线程调度与 30Hz 掉帧陷阱**：盲开 Mach 实时线程策略（`DM_RT=1`）在双大核 A15 上反而会抢占 Metal 提交线程或被内核降级；未显式锁 60Hz 时显示链路容易滑落至 `33.3 ms` 半刷新率。

v2.0 手册将实战验证的通用引擎架构升级为 **10 大核心支柱**（覆盖 NVN→Metal 与 Vulkan→Metal 双管线）。

---

## 支柱 1：全模式 GPU BC1/2/3/7 → 硬件 ASTC 4×4 实时转码（`DM_BC_ASTC=1`）

所有 Apple GPU（A8+、A15、M1–M4）均在硬件纹理单元原生支持 **`MTLPixelFormatASTC_4x4_LDR`** 与 **`MTLPixelFormatASTC_4x4_sRGB`**（每 4×4 块固定 16 字节 = 8 bpp，比 `RGBA8` 省 **75% / 4 倍**显存与带宽）。

- **BC1 / BC2 / BC3 闭式转码（`bc_to_astc`）**：利用单周期 `reverse_bits()` 指令零搜索组装 ASTC 位流：
  - **BC1 四色（`c0 > c1`）** → 单平面 2-bit（`BlockMode 0x042`，`CEM=8` 全 8-bit RGB）。
  - **BC1 三色不透明（`c0 ≤ c1` 无索引 3）** → 单平面 trit（`BlockMode 0x051`，**误差 `0/255` 逐比特无损**）。
  - **BC1 透明 / BC2 / BC3** → 双平面 2-bit（`BlockMode 0x442`，`CEM=12` range-47 `C=22` 反量化查表，`CCS=3` 独立 Alpha 平面）；全不透明块自动短路回单平面。
- **v2.0 重磅升级 — 全模式（Modes `0..7`）GPU BC7 → ASTC 4×4（`bc7_to_astc`）**：
  - 彻底告别 CPU 解码 BC7 的上传卡顿：在 GPU 计算着色器内完整实现 Khronos/D3D11 全部 8 种 BC7 模式（含 64 项双子集/三子集分区掩码、官方 Anchor 索引表、通道旋转 `0..3`、`idxMode` 交换与 P-bit 扩展）。
  - 对解码后的 16 个像素执行 2 轮幂迭代主轴精化：不透明块直接打包为 **单平面 3-bit / 8 级权重（`BlockMode 0x053`，全 8-bit RGB 端点，仅占 `113/128` bits）**；半透明块打包为双平面 `0x442`；保留模式 8（全零块）严格输出透明黑 `(0,0,0,0)`，绝不触发 ASTC 全零品红错误块。
- **私有中转 + Blit 架构**：计算核写入私有 Buffer 后用 `copyFromBuffer:toTexture:` 拷入纹理，目标纹理**无需 `MTLTextureUsageShaderWrite`**，完整保留 Apple GPU 硬件无损压缩。

### 必守 ASTC 护栏
1. **反量化 RGB 求和防蓝通道收缩（Blue Contraction）**：当 `sum(unq(e0.rgb)) > sum(unq(e1.rgb))` 时交换端点并翻转权重。
2. **严禁转码未初始化的 GPU 私有 BC 贴图**（防全零品红块），严禁将 `BC6H`（HDR，保持 `RGBA16Float`）或 3D 贴图转 ASTC LDR。
3. **注册 `{ASTC_4x4_LDR, ASTC_4x4_sRGB}` 免费视图对**，并在 `mirror_readback()` 拦截 ASTC→BC 反向写回。

---

## 支柱 2：闭式 GPU BC4/BC5 → 硬件 EAC R11/RG11 法线与单双通道压缩（`DM_BC_EAC=1`）

v1.0 中为了保护有符号法线精度，`BC4`/`BC5` 被解压为 `R8`（8 bpp）与 `RG8`（16 bpp）。实际上所有 Apple GPU 均原生支持 **ETC2 / EAC 11-bit 硬件单/双通道格式**：

- `BC4_UNORM`（8 B/块）→ **`MTLPixelFormatEAC_R11Unorm`**（8 B/块 = **4 bpp**，比 `R8` 再省 **50% / 2×**）。
- `BC4_SNORM`（8 B/块）→ **`MTLPixelFormatEAC_R11Snorm`**（8 B/块 = **4 bpp**，原生硬件有符号 `[-1, 1]`）。
- `BC5_UNORM`（16 B/块）→ **`MTLPixelFormatEAC_RG11Unorm`**（16 B/块 = **8 bpp**，比 `RG8` 省 **50% / 2×** 且内部 **11-bit** 高精度）。
- `BC5_SNORM`（16 B/块）→ **`MTLPixelFormatEAC_RG11Snorm`**（16 B/块 = **8 bpp**，原生 11-bit 切线空间法线贴图）。

### `bc45_to_eac` 关键实现细节
- 直接将 BC4 调色板插值到 11-bit 整数域（无符号 `[0, 2047]` / 有符号 `[-1023, 1023]`）；
- 将 BC4 的**行主序** `(y*4 + x)` 精确转置为 EAC 硬件要求的**列主序** `(x*4 + y)` MSB-first 48-bit 索引流；
- 严格遵守 Khronos 规范将 Snorm `base_codeword` 钳位在 `[-127, 127]`（避开禁止值 `-128`），支持 `multiplier = 0` 精细步进，并通过 `bswap64` 输出大端 64-bit EAC 硬件字。

---

## 支柱 3：Vulkan-on-Metal（`hle_vk`）统一硬件 BC → ASTC/EAC 转码管线

采用 Vulkan 渲染后端的游戏（`VK_FORMAT_BC1..BC7`）在 A15/A16 上同样面临贴图解压膨胀：
- 在 `vkCmdCopyBufferToImage` 上传路径复用同一套 `bc_to_astc`、`bc7_to_astc`、`bc45_to_eac` GPU 计算核 + 中转 Buffer Blit；
- 底层 `MTLTexture` 直接采用 `ASTC_4x4_{LDR,sRGB}` 与 `EAC_{R11,RG11}{Unorm,Snorm}`，在 NVN 与 Vulkan 双管线上实现完全一致的 4×/2× 显存与带宽压缩。

---

## 支柱 4：预算驱动的闲置打包纹理淘汰 + `spare` 回收（`DM_NVN_TEX_BUDGET_MB`）

配合 `DM_GUEST_FILE=1`，常驻打包贴图超出 `DM_NVN_TEX_BUDGET_MB`（含 10% 回滞）时按 LRU 淘汰闲置只读贴图，并同步清理描述符表与视图缓存强引用；流式重传残留的 `spare` 贴图在 fence 完成后约 3 秒自动回收。

---

## 支柱 5：稀疏文件承载客体内存（`DM_GUEST_FILE=1`）

将 3.2 GiB 客体堆映射至 `Library/Caches/` 下已 unlink 的稀疏文件（`F_PUNCHHOLE + MADV_DONTNEED`），零拷贝缓冲与页脏追踪照常工作，同时避免客体堆计入 tvOS `physFootprint`。

---

## 支柱 6：收敛 `MTL4CommandAllocator` 池大小（`ALLOC_MAX`）

每个 `MTL4CommandAllocator` 永久占用 `~3–10 MiB` `physFootprint`。按提交深度收敛至 `8–36` 可立即省下 `150–250+ MiB` 常驻内存。

---

## 支柱 7：限制 Present 输出宽度（`DM_PRESENT_MAX_WIDTH=1280`）与编码器融合（`DM_NVN_FUSE=1`）

把 4K 空间放大交给 tvOS 硬件显示合成器（Present GPU 耗时直降 **6–14 倍**），并开启 `DM_NVN_FUSE=1` 合并相邻兼容编码器以降低高 Pass 场景的驱动提交开销。

---

## 支柱 8：内存池去常驻、上传中转回收与零泄漏 Residency 管理

开启 `DM_NVN_POOL_UNWIRE=1`（`EVERY=150 / IDLE=90`）与 `DM_NVN_UPLOAD_IDLE=180` 自动释放过关后的加载池与高达 `192 MB` 的上传中转槽；静态填充缓冲统一走有界 LRU + fence 延迟解绑。

---

## 支柱 9：tvOS `DM_RT=0` 大核调度与 `DM_FPS=60` 防 30Hz 降频锁帧

Apple TV 4K（A15）仅有 **2 颗性能核（P-core）+ 4 颗能效核（E-core）**：
- **`DM_RT=0` 优于 `DM_RT=1`**：在 tvOS 上把多个客体线程设为 Mach 实时约束策略（`DM_RT=1`）会挤占仅有的 2 颗 P-core，阻塞 Metal 提交与音频线程，甚至触发内核实时超时惩罚降入小核。设为 **`DM_RT=0`**（`QOS_CLASS_USER_INTERACTIVE`）既能让主渲染线程稳驻 P-core，又保证驱动与音频平滑协作。
- **`DM_FPS=60` 杜绝 30Hz 半刷新率锁定**：显式声明 60Hz 目标帧率，防止偶发加载波动后 `CADisplayLink` / `MTKView` 锁死在 `33.3 ms`（30 fps）。

---

## 支柱 10：Siri 遥控器 `GCMicroGamepad` 原生支持 + `TCP_NODELAY` 单手无障碍辅助输入

- **Siri 遥控器即插即玩（`DM_SIRI_REMOTE=1`）**：支持 `GCMicroGamepad`（`allowsRotation = YES`、相对触摸板映射平滑模拟左摇杆），并通过 **双击播放/暂停键（≤350ms）或 `Menu + A` 组合键**触发 `350 ms` 的 **`L + R` 脉冲**，单手仅凭电视遥控器即可通过手柄配对弹窗与菜单。
- **手机虚拟手柄低延迟与无障碍辅助栏**：收发两端开启 `TCP_NODELAY` 消除 Nagle 40ms 体感/按键抖动；提供 **`Auto-A`（自动油门/连发保持）**、**`Auto-Run`（持续加速跑）** 以及一键 **`L+R` / `SL+SR`** 宏按键，大幅减轻手指持续按压负担。
- **全舰队数据驱动核验**：使用 `switch-perf-kit fleet` 与 `ab-compare` 统一量化多款游戏的显存水位、Jetsam 余量与帧时间分位数。
