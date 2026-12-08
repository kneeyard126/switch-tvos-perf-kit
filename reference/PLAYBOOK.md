# Universal Switch-to-Apple-Silicon & tvOS (2 GiB Jetsam) Performance & Memory Playbook

[English](PLAYBOOK.md) | [简体中文](PLAYBOOK.zh-CN.md)

Porting heavy 4 GB Nintendo Switch titles to Apple Silicon — and especially to **Apple TV 4K (3rd Gen, A15 Bionic, 4 GB RAM)** — hits two hard platform walls:

1. **tvOS `~2.04 GiB` Jetsam hard cap**: Unlike iOS/iPadOS/visionOS, `com.apple.developer.kernel.increased-memory-limit` is unsupported on tvOS. Exceeding `~2,048 MiB` `physFootprint` triggers an immediate `per-process-limit` Jetsam kill with zero warning.
2. **A15/A16 GPUs lack hardware BC1–BC7 texture decompression (`supportsBCTextureCompression == false`)**: Naively unpacking Switch BC1–BC7 textures into uncompressed `RGBA8` inflates texture VRAM and GPU texture fetch bandwidth by **4× to 8×** (`600–1,000+ MB` of pure texture bloat).

This playbook documents **7 universal, engine-level pillars** proven across multiple Nintendo Switch titles on Apple Silicon and Apple TV 4K.

---

## Pillar 1: Hardware GPU BC1/2/3 & CPU BC7 → ASTC 4×4 Transcoding (`DM_BC_ASTC=1`)

Every Apple GPU (A8+, A15, M1–M4) natively decodes **`MTLPixelFormatASTC_4x4_LDR`** and **`MTLPixelFormatASTC_4x4_sRGB`** at **8 bits/pixel (16 bytes per 4×4 block)** in hardware texture units.

### Why Closed-Form GPU BC → ASTC 4×4 Works Without Search Overhead
- A BC1/BC2/BC3 block is already a `4×4` pixel tile with two RGB565 endpoints and 2-bit per-pixel weights.
- Transcoding it into an ASTC 4×4 block is a **closed-form analytical bit-packing kernel** (~30 integer ops per 4×4 block, zero iterative search), using Metal's single-cycle `reverse_bits()` instruction for ASTC's reversed weight bitstream:
  - **BC1 4-color (`c0 > c1`)** → Single-plane ASTC 4×4 (`BlockMode 0x042`, 2-bit weights, `CEM=8` full 8-bit RGB direct). Practically bit-exact (`≤ 1/255` error).
  - **BC1 3-color opaque (`c0 ≤ c1`, no index 3)** → Single-plane ASTC 4×4 (`BlockMode 0x051`, 3-level trit weights `{0, 0.5, 1.0}`, `CEM=8` full 8-bit RGB direct). **100% bit-exact (`0/255` error)**.
  - **BC1 transparent / BC2 / BC3 (varying alpha)** → Dual-plane ASTC 4×4 (`BlockMode 0x442`, 2-bit RGB + 2-bit Alpha weights, `CEM=12` range-47 BISE endpoints using Khronos Table C.2.17 `C=22`, `CCS=3` alpha plane). Blocks with constant opaque alpha `255` automatically take the lossless single-plane path.
  - **BC7 (`0x4d`/`0x4e`)** → Decoded per 4×4 block in L1 cache and packed analytically via principal-axis projection into `BlockMode 0x053` (single-plane 3-bit / 8-level weights, full 8-bit RGB) when opaque or `0x442` dual-plane when translucent.
- **Bonus architectural win**: The GPU compute kernel writes 16-byte ASTC blocks into a private staging buffer, followed by a hardware `copyFromBuffer:toTexture:` blit. The final `MTLTexture` needs **neither `MTLTextureUsageShaderWrite` nor `MTLTextureUsagePixelFormatView`**, preserving Apple GPU lossless compression and optimal private tiling.

### 6 Mandatory Engineering Guardrails
1. **Prevent ASTC Blue-Contraction (`CEM=8/12`)**: In ASTC LDR direct modes, if `sum(unq(e0.rgb)) > sum(unq(e1.rgb))`, hardware swaps endpoints and contracts R/G toward B. Always compare **unquantized** RGB endpoint sums and swap `(e0 ↔ e1)` + invert weights when `s0 > s1`.
2. **Never Transcode Uninitialized GPU-Only BC Textures**: In ASTC, an all-zero 16-byte block decodes as **bright error magenta `(1, 0, 1, 1)`**. Only transcode storage-backed packaged asset textures; keep GPU-only BC cubemaps/targets on the zero-filled uncompressed path.
3. **Never Transcode `snorm` (`BC4_S`, `BC5_S`), `BC6H` (HDR), or 3D Textures**: ASTC LDR is `[0,1]` 2D/Array/Cube only. Keep `BC4` as `R8` (already 1 B/px), `BC5` as `RG8` (exact normal maps), and `BC6H` as `RGBA16F`.
4. **Register `{ASTC_4x4_LDR, ASTC_4x4_sRGB}` as a Free View Pair**: Avoid unnecessary `MTLTextureUsagePixelFormatView` copy-upgrades when shaders alternate between sRGB and linear views.
5. **Block ASTC→BC Readback Mirrors**: Because ASTC 4×4 and BC2/BC3/BC7 both have 16-byte blocks, `mirror_readback()` must check encoding compatibility (not only block byte size) so ASTC bytes are never written back into guest BC storage.
6. **Combine Input + Output Staging in One Allocation**: Allocate `(aligned_bc_bytes + astc_bytes)` in a single upload staging slice so batch splitting can never separate the deswizzle output from the ASTC transcode input.

---

## Pillar 2: Budget-Driven Idle Packaged-Texture Eviction + `spare` Reclamation (`DM_NVN_TEX_BUDGET_MB`)

When guest RAM lives in a sparse file (`DM_GUEST_FILE=1`), every read-only packaged texture retains its canonical source bytes outside `physFootprint`.

- **Always-on `spare` reclamation**: Re-uploaded textures (e.g., video/UI streams) keep a double-buffered `spare` texture; reclaim it once the GPU fence finishes and it goes idle for ~3 s.
- **LRU budget eviction (`tex_age`)**: When resident packaged VRAM exceeds `DM_NVN_TEX_BUDGET_MB` (with 10% hysteresis), evict oldest idle read-only textures (`last_sub + idle < g_sub_serial`), **drop all cached descriptor views and view-cache entries** (critical: views hold strong references to parent textures!), and transparently re-upload from guest RAM if sampled again.
- **Strict safety guards**: Never evict GPU-written (`gpu_wr` from RT/copy/clear/image), bindless-pool (`pinned`), sparse, or placement-heap textures. On `mtl_drain()` (tvOS suspend), release evicted allocations directly after GPU drain instead of deferring to `g_fence + 1`.

---

## Pillar 3: Sparse-File Guest RAM (`DM_GUEST_FILE=1`)

Map the 3.2 GiB guest heap onto an unlinked sparse file in `Library/Caches/` with `F_PUNCHHOLE + MADV_DONTNEED`. Zero-copy Metal buffers, atomics, and page-fault dirty tracking continue working while guest heap pages stay outside tvOS `physFootprint`.

---

## Pillar 4: Right-Size `MTL4CommandAllocator` Pools (`ALLOC_MAX`)

Every `MTL4CommandAllocator` reserves permanent wired GPU memory (`~3–10 MiB` each; 96 allocators consume `~297 MiB` of `physFootprint` permanently!). Cap `ALLOC_MAX` to `8–36` depending on game submission depth.

---

## Pillar 5: Cap Present-Pass Output Width (`DM_PRESENT_MAX_WIDTH=1280`)

On 4K Apple TV displays, spatial upscaling to 3840×2160 inside the game's present pass wastes `1.4–2.9 ms` of GPU time every frame. Capping present width to `1280` delegates scaling to tvOS's hardware display compositor, cutting present GPU time by **6–14×** (`~2.8 ms → ~0.2 ms`) and saving intermediate canvas VRAM.

---

## Pillar 6: Pool Unwiring, Upload Staging Reclaim, and Leak-Free Residency Sets

- Enable `DM_NVN_POOL_UNWIRE=1` with tight aging (`DM_NVN_POOL_AGE_EVERY=150`, `DM_NVN_POOL_AGE_IDLE=90`) so one-shot asset loading pools unwire within seconds after level loads.
- Reclaim idle upload staging slots (`DM_NVN_UPLOAD_IDLE=180`) to free up to `192 MB` of transient private staging buffers post-load.
- Never replace resident Metal buffers in static variables without retiring the old buffer via fence-deferred `res_remove()` (e.g., use a bounded LRU cache for repeated fill pattern buffers).

---

## Pillar 7: Empirical A/B Discipline

Never assume a switch is universally safe:
- **`DM_NVN_BARRIER=game`**: Can reduce inter-pass GPU bubbles on multi-pass engines, **but** can introduce multi-second stalls or hazards on games with missing NVN barriers. Always verify with `switch-perf-kit ab-compare` + screenshot inspection.
- **Shader-variant pruning**: Remove unused variant `.metallib` families (e.g., unused vertex-pulling / framebuffer-fetch variants) to shrink IPA size and binary archive memory by hundreds of MB.
- **Pre-harvested PSO binary archives**: Merge runtime-hit PSO manifests so cold gameplay has zero shader stutter.
