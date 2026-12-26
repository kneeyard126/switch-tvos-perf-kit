"""Texture memory & Jetsam budget calculator (v2.0: ASTC 4x4 + Hardware EAC R11/RG11)."""
from __future__ import annotations

from dataclasses import dataclass

# Bytes per 4x4 block (16 pixels) for Switch BC formats vs Apple GPU hardware targets
BC_FORMATS: dict[str, dict[str, float | bool | str]] = {
    "BC1": {
        "bc_bpb": 8,
        "rgba_bpp": 4,
        "astc4x4_bpb": 16,
        "eac_bpb": 0,
        "astc_safe": True,
        "eac_safe": False,
        "v2_target": "MTLPixelFormatASTC_4x4_LDR/sRGB",
        "notes": "8x bloat as RGBA8; 4x smaller as GPU ASTC 4x4",
    },
    "BC2": {
        "bc_bpb": 16,
        "rgba_bpp": 4,
        "astc4x4_bpb": 16,
        "eac_bpb": 0,
        "astc_safe": True,
        "eac_safe": False,
        "v2_target": "MTLPixelFormatASTC_4x4_LDR/sRGB",
        "notes": "4x bloat as RGBA8; 1:1 block parity as GPU ASTC 4x4",
    },
    "BC3": {
        "bc_bpb": 16,
        "rgba_bpp": 4,
        "astc4x4_bpb": 16,
        "eac_bpb": 0,
        "astc_safe": True,
        "eac_safe": False,
        "v2_target": "MTLPixelFormatASTC_4x4_LDR/sRGB",
        "notes": "4x bloat as RGBA8; 1:1 block parity as GPU ASTC 4x4",
    },
    "BC4_U": {
        "bc_bpb": 8,
        "rgba_bpp": 1,
        "astc4x4_bpb": 16,
        "eac_bpb": 8,
        "astc_safe": False,
        "eac_safe": True,
        "v2_target": "MTLPixelFormatEAC_R11Unorm",
        "notes": "2x bloat as R8Unorm; 1:1 block parity (4 bpp, 11-bit) as GPU EAC_R11Unorm",
    },
    "BC4_S": {
        "bc_bpb": 8,
        "rgba_bpp": 1,
        "astc4x4_bpb": 16,
        "eac_bpb": 8,
        "astc_safe": False,
        "eac_safe": True,
        "v2_target": "MTLPixelFormatEAC_R11Snorm",
        "notes": "Signed [-1,1]; never ASTC LDR, 1:1 block parity (4 bpp, 11-bit) as GPU EAC_R11Snorm",
    },
    "BC5_U": {
        "bc_bpb": 16,
        "rgba_bpp": 2,
        "astc4x4_bpb": 16,
        "eac_bpb": 16,
        "astc_safe": False,
        "eac_safe": True,
        "v2_target": "MTLPixelFormatEAC_RG11Unorm",
        "notes": "2x bloat as RG8Unorm; 1:1 block parity (8 bpp, 11-bit) as GPU EAC_RG11Unorm",
    },
    "BC5_S": {
        "bc_bpb": 16,
        "rgba_bpp": 2,
        "astc4x4_bpb": 16,
        "eac_bpb": 16,
        "astc_safe": False,
        "eac_safe": True,
        "v2_target": "MTLPixelFormatEAC_RG11Snorm",
        "notes": "Signed normal map; never ASTC LDR, 1:1 block parity (8 bpp, 11-bit) as GPU EAC_RG11Snorm",
    },
    "BC6H": {
        "bc_bpb": 16,
        "rgba_bpp": 8,
        "astc4x4_bpb": 16,
        "eac_bpb": 0,
        "astc_safe": False,
        "eac_safe": False,
        "v2_target": "MTLPixelFormatRGBA16Float",
        "notes": "HDR half-float -> keep RGBA16Float",
    },
    "BC7": {
        "bc_bpb": 16,
        "rgba_bpp": 4,
        "astc4x4_bpb": 16,
        "eac_bpb": 0,
        "astc_safe": True,
        "eac_safe": False,
        "v2_target": "MTLPixelFormatASTC_4x4_LDR/sRGB",
        "notes": "4x bloat as RGBA8; Full-Mode (0..7) GPU bc7_to_astc (1:1 block parity)",
    },
}

DEVICE_PROFILES: dict[str, dict[str, int | str]] = {
    "appletv-4k-a15": {
        "label": "Apple TV 4K (3rd Gen, A15, 4 GB RAM)",
        "jetsam_cap_mb": 2048,
        "safe_target_mb": 1550,
        "has_bc_hw": 0,
        "recommended_alloc_max": 8,
        "recommended_present_max_width": 1280,
        "recommended_tex_budget_mb": 384,
        "recommended_pool_age_every": 150,
        "recommended_pool_age_idle": 90,
        "recommended_upload_idle": 180,
        "recommended_dm_rt": 0,
        "recommended_dm_fps": 60,
        "recommended_siri_remote": 1,
    },
    "iphone-a15-a16": {
        "label": "iPhone 13/14 (A15/A16, 4-6 GB RAM, no BC)",
        "jetsam_cap_mb": 2800,
        "safe_target_mb": 2100,
        "has_bc_hw": 0,
        "recommended_alloc_max": 16,
        "recommended_present_max_width": 1280,
        "recommended_tex_budget_mb": 512,
        "recommended_pool_age_every": 180,
        "recommended_pool_age_idle": 90,
        "recommended_upload_idle": 180,
        "recommended_dm_rt": 0,
        "recommended_dm_fps": 60,
        "recommended_siri_remote": 0,
    },
    "apple-silicon-bc": {
        "label": "Apple Silicon Mac / A17 Pro+ / M-series iPad (Native BC)",
        "jetsam_cap_mb": 6144,
        "safe_target_mb": 4500,
        "has_bc_hw": 1,
        "recommended_alloc_max": 16,
        "recommended_present_max_width": 0,
        "recommended_tex_budget_mb": 0,
        "recommended_pool_age_every": 300,
        "recommended_pool_age_idle": 150,
        "recommended_upload_idle": 300,
        "recommended_dm_rt": 0,
        "recommended_dm_fps": 60,
        "recommended_siri_remote": 0,
    },
}


@dataclass
class TextureBudgetEstimate:
    native_bc_mb: float
    unpacked_rgba_mb: float
    astc4x4_mb: float
    saved_vs_rgba_mb: float
    reduction_pct: float
    astc_eac_v2_mb: float = 0.0
    saved_v2_vs_rgba_mb: float = 0.0
    reduction_v2_pct: float = 0.0


def estimate_texture_footprint(
    bc1_mb: float = 0.0,
    bc23_mb: float = 0.0,
    bc7_mb: float = 0.0,
    bc4_mb: float = 0.0,
    bc5_mb: float = 0.0,
) -> TextureBudgetEstimate:
    """Compute no-BC unpacked RGBA8 vs v1 (ASTC 4x4 + R8/RG8) and v2 (GPU ASTC 4x4 + EAC R11/RG11) VRAM."""
    native = bc1_mb + bc23_mb + bc7_mb + bc4_mb + bc5_mb
    # Unpacked multipliers on no-BC GPU: BC1=8x, BC2/3=4x, BC7=4x, BC4->R8=2x, BC5->RG8=2x
    rgba = bc1_mb * 8.0 + bc23_mb * 4.0 + bc7_mb * 4.0 + bc4_mb * 2.0 + bc5_mb * 2.0
    # v1 (BC1-3/7 -> ASTC 4x4; BC4/5 kept as R8/RG8 = 2x native)
    astc_v1 = bc1_mb * 2.0 + bc23_mb * 1.0 + bc7_mb * 1.0 + bc4_mb * 2.0 + bc5_mb * 2.0
    # v2 (Full GPU BC1-3/7 -> ASTC 4x4 + GPU BC4/5 -> Hardware EAC R11/RG11 = 1x native!)
    astc_eac_v2 = bc1_mb * 2.0 + bc23_mb * 1.0 + bc7_mb * 1.0 + bc4_mb * 1.0 + bc5_mb * 1.0

    saved_v1 = max(0.0, rgba - astc_v1)
    pct_v1 = (saved_v1 / rgba * 100.0) if rgba > 0 else 0.0
    saved_v2 = max(0.0, rgba - astc_eac_v2)
    pct_v2 = (saved_v2 / rgba * 100.0) if rgba > 0 else 0.0

    return TextureBudgetEstimate(
        native_bc_mb=round(native, 1),
        unpacked_rgba_mb=round(rgba, 1),
        astc4x4_mb=round(astc_v1, 1),
        saved_vs_rgba_mb=round(saved_v1, 1),
        reduction_pct=round(pct_v1, 1),
        astc_eac_v2_mb=round(astc_eac_v2, 1),
        saved_v2_vs_rgba_mb=round(saved_v2, 1),
        reduction_v2_pct=round(pct_v2, 1),
    )


def recommend_env_profile(device: str) -> dict[str, str]:
    if device not in DEVICE_PROFILES:
        raise ValueError(f"Unknown device profile {device!r}; choose from {sorted(DEVICE_PROFILES)}")
    p = DEVICE_PROFILES[device]
    no_bc = not p["has_bc_hw"]
    env = {
        "DM_GUEST_FILE": "1" if int(p["jetsam_cap_mb"]) <= 3000 else "0",
        "DM_BC_ASTC": "1" if no_bc else "0",
        "DM_BC_EAC": "1" if no_bc else "0",
        "DM_RT": str(p["recommended_dm_rt"]),
        "DM_FPS": str(p["recommended_dm_fps"]),
        "DM_NVN_POOL_UNWIRE": "1" if int(p["jetsam_cap_mb"]) <= 3000 else "0",
        "DM_NVN_POOL_AGE_EVERY": str(p["recommended_pool_age_every"]),
        "DM_NVN_POOL_AGE_IDLE": str(p["recommended_pool_age_idle"]),
        "DM_NVN_UPLOAD_IDLE": str(p["recommended_upload_idle"]),
        "DM_NVN_TEX_BUDGET_MB": str(p["recommended_tex_budget_mb"]),
    }
    if p["recommended_present_max_width"]:
        env["DM_PRESENT_MAX_WIDTH"] = str(p["recommended_present_max_width"])
    if p["recommended_siri_remote"]:
        env["DM_SIRI_REMOTE"] = str(p["recommended_siri_remote"])
    return env
