# Universal Switch-to-Apple-Silicon & tvOS (2 GiB Jetsam) Performance & Memory Playbook v2.0 (10 Pillars)

[English](PLAYBOOK.md) | [简体中文](PLAYBOOK.zh-CN.md)

Porting heavy 4 GB console titles to Apple Silicon — and especially to **Apple TV 4K (3rd Gen, A15 Bionic, 4 GB RAM)** and A15/A16 iPhones — hits three structural platform walls:

1. **tvOS `~2.04 GiB` Jetsam hard cap**: `com.apple.developer.kernel.increased-memory-limit` is unsupported on tvOS. Exceeding `~2,048 MiB` `physFootprint` triggers an immediate `per-process-limit` kill.
2. **A15/A16 GPUs lack hardware BC1–BC7 texture decompression (`supportsBCTextureCompression == false`)**: Naively unpacking BC1–BC7 textures into uncompressed `RGBA8` / `RG8` inflates texture VRAM and GPU sampling bandwidth by **2× to 8×** (`600–1,000+ MB` of pure bloat).
3. **tvOS scheduler & display pacing pitfalls**: Mach real-time thread policies (`THREAD_TIME_CONSTRAINT_POLICY`) and implicit display-link negotiation can counter-intuitively starve Metal/audio workers or drop 4K TV output to 30 Hz half-rate.

This v2.0 playbook documents **10 universal, engine-level pillars** proven across NVN-to-Metal and Vulkan-to-Metal ports on Apple Silicon and Apple TV 4K.

---

## Pillar 1: Full-Mode GPU BC1/2/3/7 → Hardware ASTC 4×4 Transcoding (`DM_BC_ASTC=1`)

Every Apple GPU (A8+, A15, M1–M4) natively decodes **`MTLPixelFormatASTC_4x4_LDR`** and **`MTLPixelFormatASTC_4x4_sRGB`** at **8 bits/pixel (16 bytes per 4×4 block)** in hardware texture units.

- **BC1 / BC2 / BC3 (`bc_to_astc`)**: Closed-form analytical bit-packing (~30 integer ops/block, zero iterative search) using Metal's single-cycle `reverse_bits()`:
  - **BC1 4-color (`c0 > c1`)** → Single-plane ASTC 4×4 (`BlockMode 0x042`, 2-bit weights, `CEM=8` full 8-bit RGB direct).
  - **BC1 3-color opaque (`c0 ≤ c1`, no index 3)** → Single-plane ASTC 4×4 (`BlockMode 0x051`, trit weights `{0, 0.5, 1.0}`, `CEM=8` full 8-bit RGB direct, **0/255 bit-exact**).
  - **BC1 transparent / BC2 / BC3** → Dual-plane ASTC 4×4 (`BlockMode 0x442`, `CEM=12` range-47 BISE endpoints using Khronos Table C.2.17 `C=22`, `CCS=3` alpha plane); constant-255 opaque blocks short-circuit to lossless single-plane.
- **v2.0 Upgrade — Full-Mode (`0..7`) GPU BC7 → ASTC 4×4 (`bc7_to_astc`)**:
  - Eliminates CPU BC7 upload stalls by decoding all 8 Khronos/D3D11 BC7 modes (`Modes 0..7`, including 2/3-subset 64-entry partition tables, official anchor indices, channel rotation `0..3`, `idxMode` swap, and P-bits) directly on the GPU.
  - Fits 16 decoded texels via 2-step power-method principal-axis refinement into **Single-Plane 3-bit / 8-level weights (`BlockMode 0x053`, full 8-bit RGB direct, `113/128` bits)** when opaque, or **Dual-Plane 2-bit (`BlockMode 0x442`)** when translucent.
  - Reserved BC7 Mode 8 (`b0 == 0`) decodes to spec-mandated transparent black `(0,0,0,0)` rather than emitting an all-zero ASTC magenta error block.
- **Staging-Buffer Blit Architecture**: Compute kernels write 16-byte ASTC blocks into a private staging buffer followed by `copyFromBuffer:toTexture:`, avoiding `MTLTextureUsageShaderWrite` and preserving Apple GPU lossless compression.

### Mandatory ASTC Guardrails
1. **Prevent ASTC Blue-Contraction (`CEM=8/12`)**: Compare **unquantized** RGB endpoint sums and swap `(e0 ↔ e1)` + invert weights whenever `s0 > s1`.
2. **Never Transcode Uninitialized GPU-Only BC Textures**: All-zero 16-byte ASTC blocks decode as **bright error magenta `(1, 0, 1, 1)`**. Only transcode storage-backed packaged textures.
3. **Never Transcode `BC6H` (HDR) or 3D Textures to ASTC LDR**: Keep `BC6H` as `RGBA16Float`.
4. **Register `{ASTC_4x4_LDR, ASTC_4x4_sRGB}` as a Free View Pair** and **block ASTC→BC readback mirrors** in `mirror_readback()`.

---

## Pillar 2: Closed-Form GPU BC4/BC5 → Hardware EAC R11/RG11 Compression (`DM_BC_EAC=1`)

In v1.0, `BC4` (`R`) and `BC5` (`RG` tangent-space normal maps) were unpacked to `R8` (8 bpp) and `RG8` (16 bpp) because ASTC LDR cannot represent signed `[-1, 1]` `snorm` channels cleanly without cross-talk.

Every Apple GPU natively supports **hardware ETC2 / EAC single- and dual-channel 11-bit textures**:
- `BC4_UNORM` (8 B/block) → **`MTLPixelFormatEAC_R11Unorm`** (8 B/block = **4 bpp**, **2× smaller** than `R8Unorm`).
- `BC4_SNORM` (8 B/block) → **`MTLPixelFormatEAC_R11Snorm`** (8 B/block = **4 bpp**, native hardware signed `[-1, 1]`).
- `BC5_UNORM` (16 B/block) → **`MTLPixelFormatEAC_RG11Unorm`** (16 B/block = **8 bpp**, **2× smaller** than `RG8Unorm`).
- `BC5_SNORM` (16 B/block) → **`MTLPixelFormatEAC_RG11Snorm`** (16 B/block = **8 bpp**, hardware signed 11-bit normal maps).

### Key EAC Engineering Details (`bc45_to_eac`)
- Decodes BC4's 8-entry / 6-entry interpolated palette directly into 11-bit domain (`[0, 2047]` for Unorm, `[-1023, 1023]` for Snorm).
- Transposes BC4's **row-major** `(y * 4 + x)` texel layout into EAC's **column-major** `(x * 4 + y)` MSB-first 48-bit index stream, clamps Snorm `base_codeword` to `[-127, 127]` (`-128` is forbidden by Khronos EAC spec), supports `multiplier == 0` fine sub-LSB stepping, and byte-swaps into 64-bit big-endian hardware EAC words.

---

## Pillar 3: Unified Vulkan-on-Metal (`hle_vk`) Hardware BC → ASTC/EAC Pipeline

Titles built on Vulkan (`VK_FORMAT_BC1_RGB_*` through `VK_FORMAT_BC7_*`) suffer the exact same `RGBA8`/`RG8` decompression bloat on no-BC Apple GPUs when translated naively.

- Intercept `vkCmdCopyBufferToImage` uploads targeting compressed `VK_FORMAT_BC1..BC7` 2D/Array/Cube images on `supportsBCTextureCompression == false` devices.
- Dispatch the exact same `bc_to_astc`, `bc7_to_astc`, and `bc45_to_eac` Metal compute kernels into a transient staging buffer, then blit into `ASTC_4x4_{LDR,sRGB}` / `EAC_{R11,RG11}{Unorm,Snorm}` backing `MTLTexture`s.
- Preserve `VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT` linear/sRGB view compatibility via `{ASTC_4x4_LDR, ASTC_4x4_sRGB}` view pairs without adding `ShaderWrite`.

---

## Pillar 4: Budget-Driven Idle Packaged-Texture Eviction + `spare` Reclamation (`DM_NVN_TEX_BUDGET_MB`)

When guest RAM is backed by a sparse file (`DM_GUEST_FILE=1`), read-only packaged textures retain their canonical source bytes outside `physFootprint`.

- Reclaim double-buffered `spare` streaming textures ~3 s after their GPU fence retires.
- When resident packaged VRAM exceeds `DM_NVN_TEX_BUDGET_MB` (with 10% hysteresis), evict LRU idle read-only textures and **drop all cached descriptor/view-cache references** so parent `MTLTexture` allocations actually release; re-upload transparently on demand.
- Never evict GPU-written (`gpu_wr`), bindless-pinned, sparse, or placement-heap textures.

---

## Pillar 5: Sparse-File Guest RAM (`DM_GUEST_FILE=1`)

Map the multi-GiB guest heap onto an unlinked sparse file in `Library/Caches/` with `F_PUNCHHOLE + MADV_DONTNEED`. Zero-copy Metal buffers, atomics, and page-fault dirty tracking continue working while guest heap pages stay outside tvOS `physFootprint`.

---

## Pillar 6: Right-Size `MTL4CommandAllocator` Pools (`ALLOC_MAX`)

Every `MTL4CommandAllocator` permanently wires `~3–10 MiB` of `physFootprint` (96 allocators waste `~297 MiB` permanently). Cap `ALLOC_MAX` to `8–36` based on in-flight submission depth.

---

## Pillar 7: Cap Present-Pass Output Width (`DM_PRESENT_MAX_WIDTH=1280`) & Fuse Encoders (`DM_NVN_FUSE=1`)

- Capping present-pass output width to `1280` delegates 4K spatial upscaling to tvOS's dedicated display compositor, cutting present GPU cost by **6–14×** (`~2.8 ms → ~0.2 ms`).
- Enabling command-encoder fusion (`DM_NVN_FUSE=1`) collapses back-to-back compatible compute/blit dispatches and reduces driver submission overhead on high-encoder-count frames.

---

## Pillar 8: Pool Unwiring, Upload Staging Reclaim, and Leak-Free Residency Sets

- Enable `DM_NVN_POOL_UNWIRE=1` with tight aging (`EVERY=150`, `IDLE=90`) so one-shot loading pools unwire promptly after level transitions.
- Reclaim idle upload staging slots (`DM_NVN_UPLOAD_IDLE=180`) to free up to `192 MB` of transient private buffers.
- Retire replaced static/fill buffers through bounded LRU + fence-deferred `res_remove()`.

---

## Pillar 9: tvOS `DM_RT=0` P-Core Scheduling & `DM_FPS=60` Anti-30Hz-Throttle

Apple TV 4K (A15 Bionic) has **2 Performance (P) cores + 4 Efficiency (E) cores** and strict thermal/real-time watchdogs:

- **Why `DM_RT=0` beats `DM_RT=1` on tvOS**: Putting multiple guest CPU threads onto Mach `THREAD_TIME_CONSTRAINT_POLICY` (`DM_RT=1`) contends on the 2 P-cores, preempts Metal driver submission and CoreAudio threads, and risks kernel real-time demotion into E-cores on long bursts. Setting **`DM_RT=0`** uses `QOS_CLASS_USER_INTERACTIVE`, keeping active render/game threads on P-cores cooperatively while letting Metal command compilation and audio run jitter-free.
- **Why `DM_FPS=60` prevents 30 Hz half-rate drops**: Without an explicit 60 Hz frame-rate hint (`preferredFramesPerSecond = 60` / `CAFrameRateRange(minimum: 60, maximum: 60, preferred: 60)`), transient load spikes can cause tvOS `CADisplayLink` / `MTKView` pacing to latch onto a 2-VSync (`33.3 ms` = 30 fps) cadence even when GPU `p95` is `< 8 ms`. Setting **`DM_FPS=60`** locks 60 Hz pacing.

---

## Pillar 10: Siri Remote `GCMicroGamepad` + Low-Latency `TCP_NODELAY` One-Hand Assist Input

Living-room tvOS ports must be playable immediately even when no Bluetooth `GCExtendedGamepad` is paired, and accessible for one-handed play:

- **Native Siri Remote (`GCMicroGamepad`, `DM_SIRI_REMOTE=1`)**:
  - Enable `microGamepad.allowsRotation = YES` and `reportsAbsoluteDpadValues = NO` for natural vertical or horizontal one-hand touch steering mapped smoothly to analog Left Stick (`lx`, `ly`).
  - Map Clickpad center (`buttonA`) → `A`, Play/Pause (`buttonX`) → `B`, Menu → `+`, and **double-tap `buttonX` (≤ 350 ms) or `Menu + A` chord** to pulse **`L + R` (350 ms)** so players pass controller-pairing applets using only the Siri Remote.
- **Companion iPhone Controller (`TCP_NODELAY` + Assist Bar)**:
  - Set `TCP_NODELAY` on both sender and receiver sockets to eliminate Nagle's 40 ms gyro/button latency spikes.
  - Provide one-hand accessibility toggles: sticky **`Auto-A`** (auto-accelerate), sticky **`Auto-Run`** (hold `Y`), and single-tap **`L+R`** / **`SL+SR`** macro buttons.
- **Empirical A/B Discipline**: Always validate runtime switches (`DM_NVN_BARRIER=game`, `DM_NVN_FUSE=1`, `DM_BC_ASTC=1`, `DM_BC_EAC=1`) across real gameplay routes using `switch-perf-kit ab-compare` and `switch-perf-kit fleet`.
