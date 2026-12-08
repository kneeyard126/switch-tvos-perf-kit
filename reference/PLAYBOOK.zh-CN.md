# Switch → Apple Silicon / Apple TV 4K（2 GiB Jetsam 红线）通用性能与内存优化手册

[English](PLAYBOOK.md) | [简体中文](PLAYBOOK.zh-CN.md)

将重型 4 GB Switch 游戏移植到 Apple Silicon——尤其是 **Apple TV 4K（第 3 代，A15，4 GB 总内存）**——必然撞上两堵硬墙：

1. **tvOS `~2.04 GiB` Jetsam 硬上限**：与 iOS/iPadOS/visionOS 不同，`com.apple.developer.kernel.increased-memory-limit` 在 tvOS 上不受支持。前台进程 `physFootprint` 一旦越过 `~2,048 MiB` 就会被系统瞬间按 `per-process-limit` 强杀。
2. **A15/A16 GPU 不支持硬件 BC1–BC7 纹理（`supportsBCTextureCompression == false`）**：如果直接解压成未压缩 `RGBA8` 存放，贴图显存与 GPU 采样带宽会瞬间暴涨 **4×～8×**（凭空多出 `600–1,000+ MB` 显存占用）。

本手册沉淀了经过多款 Switch 移植游戏实测验证的 **7 大通用引擎级优化支柱**。

---

## 支柱 1：GPU BC1/2/3 + CPU BC7 → 硬件 ASTC 4×4 实时转码（`DM_BC_ASTC=1`）

所有 Apple GPU（A8+、A15、M1–M4）都原生支持硬件 **`MTLPixelFormatASTC_4x4_LDR`** 与 **`MTLPixelFormatASTC_4x4_sRGB`**（8 bpp = 每 4×4 块仅 16 字节）。

### 为什么可以零搜索、微秒级 GPU 解析转码？
- BC1/BC2/BC3 本身就是 4×4 块、双 RGB565 端点 + 每像素 2-bit 权重。
- 在 Metal Compute Shader 中，利用 Apple GPU 单周期 **`reverse_bits()`** 指令直接组装 ASTC 4×4 位流（每块约 30 条整数指令，**零迭代搜索**）：
  - **BC1 四色模式（`c0 > c1`）** → 单平面 ASTC 4×4（`BlockMode 0x042`，2-bit 权重，`CEM=8` 全 8-bit RGB 端点），误差 `≤ 1/255`。
  - **BC1 三色不透明模式（`c0 ≤ c1` 且无索引 3）** → 单平面 ASTC 4×4（`BlockMode 0x051`，三值 trit 权重 `{0, 0.5, 1.0}`，`CEM=8` 全 8-bit RGB 端点），**100% 逐比特精确（误差 `0/255`）**。
  - **BC1 透明 / BC2 / BC3（含变化 Alpha）** → 双平面 ASTC 4×4（`BlockMode 0x442`，RGB+Alpha 双 2-bit 权重，`CEM=12` range-47 端点，采用 Khronos 表 C.2.17 `C=22` 反量化查表，`CCS=3` Alpha 独立平面）；全不透明块自动退回单平面无损路径。
  - **BC7（`0x4d`/`0x4e`）** → 解码到 L1 缓存后用主轴投影快速解析编码为单平面 3-bit 权重（`0x053`，8 级权重 + 全 8-bit RGB）或双平面 2-bit（`0x442`）。
- **额外架构收益**：计算着色器把 16 字节 ASTC 块写入私有中转缓冲，再用一次硬件 `copyFromBuffer:toTexture:` 拷入目标纹理。最终 `MTLTexture` **无需 `MTLTextureUsageShaderWrite` 与 `MTLTextureUsagePixelFormatView`**，完整保留 Apple GPU 硬件无损压缩与最优私有平铺。

### 6 条必须守住的工程护栏
1. **防止 ASTC 蓝通道收缩（Blue Contraction）**：ASTC `CEM=8/12` 若 `sum(unq(e0.rgb)) > sum(unq(e1.rgb))` 会触发硬件交换并收缩 R/G 通道。必须按**反量化后的 RGB 和**比较并在 `s0 > s1` 时交换端点与反转权重。
2. **禁止对未初始化的 GPU 私有 BC 贴图转 ASTC**：ASTC 中全 0 的 16 字节块会被硬件解码成**亮品红错误色 `(1,0,1,1)`**。仅对存储区打包资产纹理启用 ASTC 转码，GPU 私有 BC 立方体贴图/渲染目标保持零填充未压缩路径。
3. **禁止转码 `snorm`（`BC4_S`/`BC5_S`）、`BC6H`（HDR）及 3D 纹理**：ASTC LDR 仅支持 `[0,1]` 2D/Array/Cube；`BC4` 保持 `R8`（本来就是 1 B/px），`BC5` 保持 `RG8`（法线精度无损），`BC6H` 保持 `RGBA16F`。
4. **注册 `{ASTC_4x4_LDR, ASTC_4x4_sRGB}` 免费视图对**：避免 sRGB/线性视图切换触发无谓的纹理拷贝升级。
5. **拦截 ASTC→BC 写回镜像**：ASTC 4×4 与 BC2/BC3/BC7 同样是 16 字节/块，`mirror_readback()` 必须校验编码格式一致，严禁把 ASTC 块写回客体 BC 内存。
6. **输入与输出中转缓冲单次合并分配**：一次性分配 `(aligned_bc + astc_out)`，防止跨批次切分把解瓦片输出和 ASTC 转码输入拆散。

---

## 支柱 2：预算驱动的闲置打包纹理淘汰 + `spare` 回收（`DM_NVN_TEX_BUDGET_MB`）

当客体内存由稀疏文件承载（`DM_GUEST_FILE=1`）时，只读打包纹理的原始字节永久安全地躺在客体内存中（几乎不占 `physFootprint`）。

- **闲置 `spare` 自动回收**：流式重传纹理残留的旧双缓冲 `spare` 在 GPU fence 完成且闲置约 3 秒后立即释放。
- **LRU 预算淘汰（`tex_age`）**：常驻打包纹理超过 `DM_NVN_TEX_BUDGET_MB`（留 10% 回滞）时，淘汰最久未采样的只读打包纹理，**同步清空描述符表与视图缓存（`g_treg` / `g_vc`）以免视图强引用父纹理导致显存不降**；下次用到时从客体内存透明重传。
- **严格不淘汰条件**：GPU 写过的纹理（RT/拷贝目标/Clear/Image）、Bindless 池表（`pinned`）、稀疏纹理与放置堆纹理永不淘汰；tvOS 切后台（`mtl_drain`）在 GPU 排空后直接同步移出 residency set 并释放。

---

## 支柱 3：稀疏文件承载客体内存（`DM_GUEST_FILE=1`）

将 3.2 GiB 客体堆映射到 `Library/Caches/` 下的已 unlink 稀疏文件，并结合 `F_PUNCHHOLE + MADV_DONTNEED`，使绝大部分客体内存不计入 tvOS `physFootprint`。

---

## 支柱 4：收敛 `MTL4CommandAllocator` 池大小（`ALLOC_MAX`）

每个 `MTL4CommandAllocator` 会永久占用 `~3–10 MiB` 的 `physFootprint`（96 个分配器会永久吃掉 `~297 MiB`！）。按游戏提交深度收敛至 `8–36` 可立刻稳定腾出上百 MiB。

---

## 支柱 5：限制 Present 阶段输出宽度（`DM_PRESENT_MAX_WIDTH=1280`）

在 4K 电视上把空间放大交给 tvOS 硬件显示合成器，而不是在游戏 Present 通道里直接渲染 4K 中间画布，Present GPU 耗时可下降 **6–14 倍**（`~2.8 ms → ~0.2 ms`）。

---

## 支柱 6：内存池去常驻、上传中转回收与零泄漏 Residency 管理

- 开启 `DM_NVN_POOL_UNWIRE=1`（4 GB tvOS 推荐 `EVERY=150 / IDLE=90`），关卡加载完成后自动解绑一次性加载池。
- 回收闲置上传中转槽（`DM_NVN_UPLOAD_IDLE=180`），释放高达 `192 MB` 加载期私有中转显存。
- 所有静态填充缓冲（如 `mtl_sub_fill`）改用有界 LRU + fence 延迟移出 residency set，杜绝常驻集合缓慢泄漏。

---

## 支柱 7：数据驱动的 A/B 实测纪律

任何运行期开关都不可盲开：
- **`DM_NVN_BARRIER=game`**：在多通道引擎上可减少通道间 GPU 气泡，但对缺少显式屏障的游戏可能引入卡顿或竞态，必须用 `switch-perf-kit ab-compare` 结合真实渲染截图逐项验证。
- **剔除无用着色器变体 + 预合并 PSO 归档**：减少数百 MB 安装包体积与冷启动编译卡顿。
