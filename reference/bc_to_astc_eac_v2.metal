// switch-tvos-perf-kit v2.0 — Full-Mode GPU BC1/2/3/7 -> ASTC 4x4 & BC4/BC5 -> EAC R11/RG11
//
// Pure Apple-GPU compute transcoders for devices without hardware BC1-BC7 support
// (Apple TV 4K A15, iPhone A15/A16, or DM_TEST_NO_BC=1):
//   1. bc_to_astc   : Closed-form BC1 / BC2 / BC3 -> MTLPixelFormatASTC_4x4_{LDR,sRGB} (16 B/block)
//   2. bc7_to_astc  : Full-mode (Modes 0..7) GPU BC7 -> MTLPixelFormatASTC_4x4_{LDR,sRGB} (16 B/block)
//   3. bc45_to_eac  : Closed-form BC4 / BC5 (Unorm & Snorm) -> MTLPixelFormatEAC_{R11,RG11}{Unorm,Snorm}
//                     (8 B/block for R11, 16 B/block for RG11 — 2x smaller than R8/RG8 with 11-bit precision)
//
// Output is written to a staging buffer for hardware copyFromBuffer:toTexture: blits,
// avoiding MTLTextureUsageShaderWrite and preserving Apple GPU lossless compression.

#include <metal_stdlib>
using namespace metal;

// ============================================================================
// Section 1: Shared ASTC 4x4 Closed-Form Bitstream Builders
// ============================================================================

static inline uint pack5trits(uint t0, uint t1, uint t2, uint t3, uint t4, constant uchar *lut) {
    return (uint)lut[(((t4 * 3u + t3) * 3u + t2) * 3u + t1) * 3u + t0];
}

static inline uint3 unpack565(uint c) {
    uint r = (c >> 11) & 31u, g = (c >> 5) & 63u, b = c & 31u;
    return uint3((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2));
}

// Single-plane 4x4, 2-bit weights (BlockMode 0x042), 1 partition, CEM=8 (8-bit LDR RGB direct).
static inline ulong2 emit_sp_2b(uint3 e0, uint3 e1, uint w2) {
    bool sw = (e0.r + e0.g + e0.b) > (e1.r + e1.g + e1.b);
    uint3 a = sw ? e1 : e0, b = sw ? e0 : e1;
    uint w = sw ? (w2 ^ 0xFFFFFFFFu) : w2;
    ulong lo = 0x10042ul
             | ((ulong)a.r << 17) | ((ulong)b.r << 25)
             | ((ulong)a.g << 33) | ((ulong)b.g << 41)
             | ((ulong)a.b << 49) | ((ulong)b.b << 57);
    ulong hi = ((ulong)(b.b >> 7) & 1ul) | ((ulong)reverse_bits(w) << 32);
    return ulong2(lo, hi);
}

// Single-plane 4x4, 3-bit / 8-level weights (BlockMode 0x053), 1 partition, CEM=8 (8-bit LDR RGB direct).
// 17 config bits + 48 endpoint bits + 48 weight bits = 113/128 bits.
// Weight bits k=0..47 occupy block bits 127..80 (hi bits 63..16), leaving hi[0] (b.b >> 7) untouched.
static inline ulong2 emit_sp_3b(uint3 e0, uint3 e1, ulong w48) {
    bool sw = (e0.r + e0.g + e0.b) > (e1.r + e1.g + e1.b);
    uint3 a = sw ? e1 : e0, b = sw ? e0 : e1;
    ulong w = sw ? (w48 ^ 0x0000FFFFFFFFFFFFul) : (w48 & 0x0000FFFFFFFFFFFFul);
    uint w_lo32 = (uint)(w & 0xFFFFFFFFul);
    uint w_hi16 = (uint)((w >> 32) & 0xFFFFul);
    ulong lo = 0x10053ul
             | ((ulong)a.r << 17) | ((ulong)b.r << 25)
             | ((ulong)a.g << 33) | ((ulong)b.g << 41)
             | ((ulong)a.b << 49) | ((ulong)b.b << 57);
    ulong hi = ((ulong)(b.b >> 7) & 1ul)
             | ((ulong)reverse_bits(w_lo32) << 32)
             | (ulong)reverse_bits(w_hi16);
    return ulong2(lo, hi);
}

// Single-plane 4x4, trit weights 0..2 -> {0, 0.5, 1.0} (BlockMode 0x051), 1 partition, CEM=8.
static inline ulong2 emit_sp_trit(uint3 e0, uint3 e1, uint ix, constant uchar *t5lut) {
    bool sw = (e0.r + e0.g + e0.b) > (e1.r + e1.g + e1.b);
    uint3 a = sw ? e1 : e0, b = sw ? e0 : e1;
    uint tr[16];
    for (uint i = 0u; i < 16u; i++) {
        uint idx = (ix >> (2u * i)) & 3u;
        uint v = (idx == 0u) ? 0u : (idx == 1u) ? 2u : 1u;
        tr[i] = sw ? (2u - v) : v;
    }
    uint T0 = pack5trits(tr[0], tr[1], tr[2], tr[3], tr[4], t5lut);
    uint T1 = pack5trits(tr[5], tr[6], tr[7], tr[8], tr[9], t5lut);
    uint T2 = pack5trits(tr[10], tr[11], tr[12], tr[13], tr[14], t5lut);
    uint T3 = pack5trits(tr[15], 0u, 0u, 0u, 0u, t5lut);
    uint w26 = T0 | (T1 << 8) | (T2 << 16) | ((T3 & 3u) << 24);
    ulong lo = 0x10051ul
             | ((ulong)a.r << 17) | ((ulong)b.r << 25)
             | ((ulong)a.g << 33) | ((ulong)b.g << 41)
             | ((ulong)a.b << 49) | ((ulong)b.b << 57);
    ulong hi = ((ulong)(b.b >> 7) & 1ul) | ((ulong)reverse_bits(w26) << 32);
    return ulong2(lo, hi);
}

// Dual-plane 4x4, 2-bit weights (BlockMode 0x442), 1 partition, CEM=12 (range 47, C=22), CCS=3 (alpha).
// q47_lut[c] = uchar2(encoded_0_to_47, hardware_unquantized_byte) prevents ASTC blue-contraction.
static inline ulong2 emit_dp_rgba_2b(uint4 e0, uint4 e1, uint wc, uint wa,
                                     constant uchar *t5lut, constant uchar2 *q47_lut) {
    uchar2 qr0 = q47_lut[e0.r & 255u], qr1 = q47_lut[e1.r & 255u];
    uchar2 qg0 = q47_lut[e0.g & 255u], qg1 = q47_lut[e1.g & 255u];
    uchar2 qb0 = q47_lut[e0.b & 255u], qb1 = q47_lut[e1.b & 255u];
    uchar2 qa0 = q47_lut[e0.a & 255u], qa1 = q47_lut[e1.a & 255u];
    bool sw = ((uint)qr0.y + (uint)qg0.y + (uint)qb0.y) > ((uint)qr1.y + (uint)qg1.y + (uint)qb1.y);
    uint v0 = sw ? qr1.x : qr0.x, v1 = sw ? qr0.x : qr1.x;
    uint v2 = sw ? qg1.x : qg0.x, v3 = sw ? qg0.x : qg1.x;
    uint v4 = sw ? qb1.x : qb0.x, v5 = sw ? qb0.x : qb1.x;
    uint v6 = sw ? qa1.x : qa0.x, v7 = sw ? qa0.x : qa1.x;
    uint rwc = sw ? (wc ^ 0xFFFFFFFFu) : wc;
    uint rwa = sw ? (wa ^ 0xFFFFFFFFu) : wa;
    uint T0 = pack5trits(v0 >> 4, v1 >> 4, v2 >> 4, v3 >> 4, v4 >> 4, t5lut);
    uint T1 = pack5trits(v5 >> 4, v6 >> 4, v7 >> 4, 0u, 0u, t5lut);
    ulong ep = ((ulong)(v0 & 15u)       <<  0)
             | ((ulong)(T0 & 3u)        <<  4)
             | ((ulong)(v1 & 15u)       <<  6)
             | ((ulong)((T0 >> 2) & 3u) << 10)
             | ((ulong)(v2 & 15u)       << 12)
             | ((ulong)((T0 >> 4) & 1u) << 16)
             | ((ulong)(v3 & 15u)       << 17)
             | ((ulong)((T0 >> 5) & 3u) << 21)
             | ((ulong)(v4 & 15u)       << 23)
             | ((ulong)((T0 >> 7) & 1u) << 27)
             | ((ulong)(v5 & 15u)       << 28)
             | ((ulong)(T1 & 3u)        << 32)
             | ((ulong)(v6 & 15u)       << 34)
             | ((ulong)((T1 >> 2) & 3u) << 38)
             | ((ulong)(v7 & 15u)       << 40)
             | ((ulong)((T1 >> 4) & 1u) << 44);
    ulong lo = 0x18442ul | (ep << 17) | (3ul << 62);
    uint wlo = 0u, whi = 0u;
    for (uint i = 0u; i < 8u; i++) {
        wlo |= (((rwc >> (2u * i)) & 3u) | (((rwa >> (2u * i)) & 3u) << 2)) << (4u * i);
        whi |= (((rwc >> (2u * (i + 8u))) & 3u) | (((rwa >> (2u * (i + 8u))) & 3u) << 2)) << (4u * i);
    }
    ulong hi = ((ulong)reverse_bits(wlo) << 32) | (ulong)reverse_bits(whi);
    return ulong2(lo, hi);
}

static inline uint remap_bc_2b(uint ix) {
    uint b0 = ix & 0x55555555u;
    uint b1 = (ix >> 1) & 0x55555555u;
    return (b0 ^ b1) | (b0 << 1);
}

struct TranscodeParams {
    uint src_off, src_pitch, dst_off, nbx, nby, fmt, flags, pad0;
};

// ============================================================================
// Section 2: Kernel 1 — BC1 / BC2 / BC3 -> ASTC 4x4 (p.fmt = 1, 2, 3)
// ============================================================================

kernel void bc_to_astc(device const uchar *src_base [[buffer(0)]],
                       device uchar *dst_base [[buffer(1)]],
                       constant TranscodeParams &p [[buffer(2)]],
                       constant uchar *t5lut [[buffer(3)]],
                       constant uchar2 *q47_lut [[buffer(4)]],
                       uint2 g [[thread_position_in_grid]]) {
    if (g.x >= p.nbx || g.y >= p.nby) return;
    uint bb = (p.fmt == 1u) ? 8u : 16u;
    device const uchar *b = src_base + p.src_off + g.y * p.src_pitch + g.x * bb;
    device const uchar *cb = (p.fmt == 1u) ? b : (b + 8);
    uint c0 = (uint)cb[0] | ((uint)cb[1] << 8);
    uint c1 = (uint)cb[2] | ((uint)cb[3] << 8);
    uint ix = (uint)cb[4] | ((uint)cb[5] << 8) | ((uint)cb[6] << 16) | ((uint)cb[7] << 24);
    uint3 e0 = unpack565(c0), e1 = unpack565(c1);
    ulong2 out;
    if (p.fmt == 1u) {
        if (c0 > c1) {
            out = emit_sp_2b(e0, e1, remap_bc_2b(ix));
        } else {
            uint mask3 = (ix & (ix >> 1)) & 0x55555555u;
            if (mask3 == 0u) {
                out = emit_sp_trit(e0, e1, ix, t5lut);
            } else {
                uint wc = 0u, wa = 0u;
                uint dark_w = (e0.r + e0.g + e0.b <= e1.r + e1.g + e1.b) ? 0u : 3u;
                for (uint i = 0u; i < 16u; i++) {
                    uint idx = (ix >> (2u * i)) & 3u;
                    uint cw = (idx == 0u) ? 0u : (idx == 1u) ? 3u : (idx == 2u) ? 1u : dark_w;
                    uint aw = (idx == 3u) ? 0u : 3u;
                    wc |= cw << (2u * i);
                    wa |= aw << (2u * i);
                }
                out = emit_dp_rgba_2b(uint4(e0, 0u), uint4(e1, 255u), wc, wa, t5lut, q47_lut);
            }
        }
    } else if (p.fmt == 2u) {
        uint amin = 255u, amax = 0u;
        uint a16[16];
        for (uint i = 0u; i < 16u; i++) {
            uint a4 = (b[i >> 1] >> (4u * (i & 1u))) & 15u;
            uint a = (a4 << 4) | a4;
            a16[i] = a;
            amin = min(amin, a);
            amax = max(amax, a);
        }
        uint wc = remap_bc_2b(ix);
        if (amin == 255u && amax == 255u) {
            out = emit_sp_2b(e0, e1, wc);
        } else {
            uint wa = 0u, span = amax - amin;
            for (uint i = 0u; i < 16u; i++) {
                uint q = span ? ((a16[i] - amin) * 3u + (span >> 1)) / span : 0u;
                wa |= min(q, 3u) << (2u * i);
            }
            out = emit_dp_rgba_2b(uint4(e0, amin), uint4(e1, amax), wc, wa, t5lut, q47_lut);
        }
    } else {
        uint a0 = b[0], a1 = b[1];
        uint lo24 = (uint)b[2] | ((uint)b[3] << 8) | ((uint)b[4] << 16);
        uint hi24 = (uint)b[5] | ((uint)b[6] << 8) | ((uint)b[7] << 16);
        uint pal[8];
        pal[0] = a0; pal[1] = a1;
        if (a0 > a1) {
            for (uint k = 2u; k < 8u; k++) pal[k] = ((8u - k) * a0 + (k - 1u) * a1 + 3u) / 7u;
        } else {
            for (uint k = 2u; k < 6u; k++) pal[k] = ((6u - k) * a0 + (k - 1u) * a1 + 2u) / 5u;
            pal[6] = 0u; pal[7] = 255u;
        }
        uint amin = 255u, amax = 0u;
        uint a16[16];
        for (uint i = 0u; i < 16u; i++) {
            uint ai = (i < 8u) ? ((lo24 >> (3u * i)) & 7u) : ((hi24 >> (3u * (i - 8u))) & 7u);
            uint a = pal[ai];
            a16[i] = a;
            amin = min(amin, a);
            amax = max(amax, a);
        }
        uint wc = remap_bc_2b(ix);
        if (amin == 255u && amax == 255u) {
            out = emit_sp_2b(e0, e1, wc);
        } else {
            uint wa = 0u, span = amax - amin;
            for (uint i = 0u; i < 16u; i++) {
                uint q = span ? ((a16[i] - amin) * 3u + (span >> 1)) / span : 0u;
                wa |= min(q, 3u) << (2u * i);
            }
            out = emit_dp_rgba_2b(uint4(e0, amin), uint4(e1, amax), wc, wa, t5lut, q47_lut);
        }
    }
    device ulong2 *dst = (device ulong2 *)(dst_base + p.dst_off);
    dst[g.y * p.nbx + g.x] = out;
}

// ============================================================================
// Section 3: Kernel 2 — Full-Mode (Modes 0..7) GPU BC7 -> ASTC 4x4
// ============================================================================

// Canonical Khronos GL_ARB_texture_compression_bptc / D3D11 BC7 2-subset & 3-subset tables
constant ushort BC7_PART2[64] = {
    0xCCCC, 0x8888, 0xEEEE, 0xECC8, 0xC880, 0xFEEC, 0xFEC8, 0xEC80,
    0xC800, 0xFFEC, 0xFE80, 0xE800, 0xFFE8, 0xFF00, 0xFFF0, 0xF000,
    0xF710, 0x008E, 0x7100, 0x08CE, 0x008C, 0x7310, 0x3100, 0x8CCE,
    0x088C, 0x3110, 0x6666, 0x366C, 0x17E8, 0x0FF0, 0x718E, 0x399C,
    0xAAAA, 0xF0F0, 0x5A5A, 0x33CC, 0x3C3C, 0x55AA, 0x9696, 0xA55A,
    0x73CE, 0x13C8, 0x324C, 0x3BDC, 0x6996, 0xC33C, 0x9966, 0x0660,
    0x0272, 0x04E4, 0x4E40, 0x2720, 0xC936, 0x936C, 0x39C6, 0x639C,
    0x9336, 0x9CC6, 0x817E, 0xE718, 0xCCF0, 0x0FCC, 0x7744, 0xEE22
};

constant uchar BC7_ANCHOR2[64] = {
    15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15,
    15,  2,  8,  2,  2,  8,  8, 15,  2,  8,  2,  2,  8,  8,  2,  2,
    15, 15,  6,  8,  2,  8, 15, 15,  2,  8,  2,  2,  2, 15, 15,  6,
     6,  2,  6,  8, 15, 15,  2,  2, 15, 15, 15, 15, 15,  2,  2, 15
};

constant uint BC7_PART3[64] = {
    0xAA685050u, 0x6A5A5040u, 0x5A5A4200u, 0x5450A0A8u, 0xA5A50000u, 0xA0A05050u, 0x5555A0A0u, 0x5A5A5050u,
    0xAA550000u, 0xAA555500u, 0xAAAA5500u, 0x90909090u, 0x94949494u, 0xA4A4A4A4u, 0xA9A59450u, 0x2A0A4250u,
    0xA5945040u, 0x0A425054u, 0xA5A5A500u, 0x55A0A0A0u, 0xA8A85454u, 0x6A6A4040u, 0xA4A45000u, 0x1A1A0500u,
    0x0050A4A4u, 0xAAA59090u, 0x14696914u, 0x69691400u, 0xA08585A0u, 0xAA821414u, 0x50A4A450u, 0x6A5A0200u,
    0xA9A58000u, 0x5090A0A8u, 0xA8A09050u, 0x24242424u, 0x00AA5500u, 0x24924924u, 0x24499224u, 0x50A50A50u,
    0x500AA550u, 0xAAAA4444u, 0x66660000u, 0xA5A0A5A0u, 0x50A050A0u, 0x69286928u, 0x44AAAA44u, 0x66666600u,
    0xAA444444u, 0x54A854A8u, 0x95809580u, 0x96969600u, 0xA85454A8u, 0x80959580u, 0xAA141414u, 0x96960000u,
    0xAAAA1414u, 0xA05050A0u, 0xA0A5A5A0u, 0x96000000u, 0x40804080u, 0xA9A8A9A8u, 0xAAAAAA44u, 0x2A4A5254u
};

constant uchar BC7_ANCHOR3A[64] = {
     3,  3, 15, 15,  8,  3, 15, 15,  8,  8,  6,  6,  6,  5,  3,  3,
     3,  3,  8, 15,  3,  3,  6, 10,  5,  8,  8,  6,  8,  5, 15, 15,
     8, 15,  3,  5,  6, 10,  8, 15, 15,  3, 15,  5, 15, 15, 15, 15,
     3, 15,  5,  5,  5,  8,  5, 10,  5, 10,  8, 13, 15, 12,  3,  3
};

constant uchar BC7_ANCHOR3B[64] = {
    15,  8,  8,  3, 15, 15,  3,  8, 15, 15, 15, 15, 15, 15, 15,  8,
    15,  8, 15,  3, 15,  8, 15,  8,  3, 15,  6, 10, 15, 15, 10,  8,
    15,  3, 15, 10, 10,  8,  9, 10,  6, 15,  8, 15,  3,  6,  6,  8,
    15,  3, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15,  3, 15, 15,  8
};

constant uchar BC7_W2[4]  = { 0, 21, 43, 64 };
constant uchar BC7_W3[8]  = { 0,  9, 18, 27, 37, 46, 55, 64 };
constant uchar BC7_W4[16] = { 0,  4,  9, 13, 17, 21, 26, 30, 34, 38, 43, 47, 51, 55, 60, 64 };

struct Bc7ModeInfo {
    uchar nsubsets;
    uchar part_bits;
    uchar rot_bits;
    uchar isel_bits;
    uchar c_bits;
    uchar a_bits;
    uchar ep_pbits;
    uchar sp_pbits;
    uchar idx_bits;
    uchar idx2_bits;
};

constant Bc7ModeInfo BC7_MODES[8] = {
    { 3, 4, 0, 0, 4, 0, 1, 0, 3, 0 }, // Mode 0
    { 2, 6, 0, 0, 6, 0, 0, 1, 3, 0 }, // Mode 1
    { 3, 6, 0, 0, 5, 0, 0, 0, 2, 0 }, // Mode 2
    { 2, 6, 0, 0, 7, 0, 1, 0, 2, 0 }, // Mode 3
    { 1, 0, 2, 1, 5, 6, 0, 0, 2, 3 }, // Mode 4
    { 1, 0, 2, 0, 7, 8, 0, 0, 2, 2 }, // Mode 5
    { 1, 0, 0, 0, 7, 7, 1, 0, 4, 0 }, // Mode 6
    { 2, 6, 0, 0, 5, 5, 1, 0, 2, 0 }  // Mode 7
};

static inline uint bstream_read(ulong lo, ulong hi, thread uint &bitpos, uint nbits) {
    if (nbits == 0u) return 0u;
    uint pos = bitpos;
    bitpos += nbits;
    ulong mask = (1ul << nbits) - 1ul;
    if (pos + nbits <= 64u) {
        return (uint)((lo >> pos) & mask);
    } else if (pos >= 64u) {
        return (uint)((hi >> (pos - 64u)) & mask);
    } else {
        uint lo_bits = 64u - pos;
        ulong v = (lo >> pos) | (hi << lo_bits);
        return (uint)(v & mask);
    }
}

static inline uint expand_quant(uint val, uint bits, uint has_pbit, uint pbit) {
    uint total = bits + has_pbit;
    uint v = has_pbit ? ((val << 1) | (pbit & 1u)) : val;
    return ((v << (8u - total)) | (v >> (2u * total - 8u))) & 255u;
}

static inline uint bc7_weight(uint idx, uint ibits) {
    if (ibits == 2u) return BC7_W2[idx & 3u];
    if (ibits == 3u) return BC7_W3[idx & 7u];
    return BC7_W4[idx & 15u];
}

static inline void decode_bc7_block(ulong lo, ulong hi, thread uint4 (&texels)[16]) {
    uint b0 = (uint)(lo & 0xFFul);
    if (b0 == 0u) {
        // Reserved mode 8 -> D3D11 / Khronos spec mandates transparent black (0,0,0,0).
        for (uint i = 0u; i < 16u; i++) texels[i] = uint4(0u);
        return;
    }
    uint mode = ctz(b0);
    uint bitpos = mode + 1u;
    Bc7ModeInfo mi = BC7_MODES[mode];

    uint part = bstream_read(lo, hi, bitpos, mi.part_bits);
    uint rot  = bstream_read(lo, hi, bitpos, mi.rot_bits);
    uint isel = bstream_read(lo, hi, bitpos, mi.isel_bits);

    uint nep = (uint)mi.nsubsets * 2u;
    uint ep_r[6], ep_g[6], ep_b[6], ep_a[6], pbits[6];
    for (uint e = 0u; e < nep; e++) ep_r[e] = bstream_read(lo, hi, bitpos, mi.c_bits);
    for (uint e = 0u; e < nep; e++) ep_g[e] = bstream_read(lo, hi, bitpos, mi.c_bits);
    for (uint e = 0u; e < nep; e++) ep_b[e] = bstream_read(lo, hi, bitpos, mi.c_bits);
    if (mi.a_bits > 0u) {
        for (uint e = 0u; e < nep; e++) ep_a[e] = bstream_read(lo, hi, bitpos, mi.a_bits);
    } else {
        for (uint e = 0u; e < nep; e++) ep_a[e] = 255u;
    }

    uint has_p = (mi.ep_pbits | mi.sp_pbits);
    if (mi.ep_pbits) {
        for (uint e = 0u; e < nep; e++) pbits[e] = bstream_read(lo, hi, bitpos, 1u);
    } else if (mi.sp_pbits) {
        for (uint s = 0u; s < (uint)mi.nsubsets; s++) {
            uint pb = bstream_read(lo, hi, bitpos, 1u);
            pbits[2u * s] = pb;
            pbits[2u * s + 1u] = pb;
        }
    } else {
        for (uint e = 0u; e < nep; e++) pbits[e] = 0u;
    }

    for (uint e = 0u; e < nep; e++) {
        ep_r[e] = expand_quant(ep_r[e], mi.c_bits, has_p, pbits[e]);
        ep_g[e] = expand_quant(ep_g[e], mi.c_bits, has_p, pbits[e]);
        ep_b[e] = expand_quant(ep_b[e], mi.c_bits, has_p, pbits[e]);
        if (mi.a_bits > 0u) {
            ep_a[e] = expand_quant(ep_a[e], mi.a_bits, has_p, pbits[e]);
        }
    }

    uint idx1[16], idx2[16];
    for (uint i = 0u; i < 16u; i++) {
        bool is_anchor = (i == 0u);
        if (mi.nsubsets == 2u && i == (uint)BC7_ANCHOR2[part]) is_anchor = true;
        if (mi.nsubsets == 3u && (i == (uint)BC7_ANCHOR3A[part] || i == (uint)BC7_ANCHOR3B[part])) is_anchor = true;
        uint nbits = is_anchor ? ((uint)mi.idx_bits - 1u) : (uint)mi.idx_bits;
        idx1[i] = bstream_read(lo, hi, bitpos, nbits);
    }
    if (mi.idx2_bits > 0u) {
        for (uint i = 0u; i < 16u; i++) {
            uint nbits = (i == 0u) ? ((uint)mi.idx2_bits - 1u) : (uint)mi.idx2_bits;
            idx2[i] = bstream_read(lo, hi, bitpos, nbits);
        }
    }

    ushort mask2 = BC7_PART2[part & 63u];
    uint mask3 = BC7_PART3[part & 63u];

    for (uint i = 0u; i < 16u; i++) {
        uint subset = 0u;
        if (mi.nsubsets == 2u) subset = (mask2 >> i) & 1u;
        else if (mi.nsubsets == 3u) subset = (mask3 >> (2u * i)) & 3u;

        uint wc, wa;
        if (mi.idx2_bits > 0u) {
            uint c_idx = isel ? idx2[i] : idx1[i];
            uint a_idx = isel ? idx1[i] : idx2[i];
            uint c_ib  = isel ? mi.idx2_bits : mi.idx_bits;
            uint a_ib  = isel ? mi.idx_bits : mi.idx2_bits;
            wc = bc7_weight(c_idx, c_ib);
            wa = bc7_weight(a_idx, a_ib);
        } else {
            wc = bc7_weight(idx1[i], mi.idx_bits);
            wa = wc;
        }

        uint e0 = 2u * subset, e1 = e0 + 1u;
        uint r = ((64u - wc) * ep_r[e0] + wc * ep_r[e1] + 32u) >> 6;
        uint g = ((64u - wc) * ep_g[e0] + wc * ep_g[e1] + 32u) >> 6;
        uint b = ((64u - wc) * ep_b[e0] + wc * ep_b[e1] + 32u) >> 6;
        uint a = (mi.a_bits > 0u) ? (((64u - wa) * ep_a[e0] + wa * ep_a[e1] + 32u) >> 6) : 255u;

        if (rot == 1u) { uint t = a; a = r; r = t; }
        else if (rot == 2u) { uint t = a; a = g; g = t; }
        else if (rot == 3u) { uint t = a; a = b; b = t; }

        texels[i] = uint4(r, g, b, a);
    }
}

kernel void bc7_to_astc(device const uchar *src_base [[buffer(0)]],
                        device uchar *dst_base [[buffer(1)]],
                        constant TranscodeParams &p [[buffer(2)]],
                        constant uchar *t5lut [[buffer(3)]],
                        constant uchar2 *q47_lut [[buffer(4)]],
                        uint2 g [[thread_position_in_grid]]) {
    if (g.x >= p.nbx || g.y >= p.nby) return;
    device const ulong *blk = (device const ulong *)(src_base + p.src_off + g.y * p.src_pitch + g.x * 16u);
    ulong lo = blk[0], hi = blk[1];

    uint4 px[16];
    decode_bc7_block(lo, hi, px);

    uint3 cmin = uint3(255u), cmax = uint3(0u);
    uint amin = 255u, amax = 0u;
    float3 mean = float3(0.0f);
    for (uint i = 0u; i < 16u; i++) {
        cmin = min(cmin, px[i].rgb);
        cmax = max(cmax, px[i].rgb);
        amin = min(amin, px[i].a);
        amax = max(amax, px[i].a);
        mean += float3(px[i].rgb);
    }
    mean *= (1.0f / 16.0f);

    // 2-iteration power-method principal axis refinement initialized from bounding-box diagonal
    float3 axis = float3(cmax) - float3(cmin);
    float axis_len2 = dot(axis, axis);
    ulong2 out;

    if (axis_len2 < 1e-3f) {
        if (amin == 255u && amax == 255u) {
            out = emit_sp_3b(cmin, cmin, 0ul);
        } else {
            uint wa = 0u, aspan = amax - amin;
            for (uint i = 0u; i < 16u; i++) {
                uint q = aspan ? ((px[i].a - amin) * 3u + (aspan >> 1)) / aspan : 0u;
                wa |= min(q, 3u) << (2u * i);
            }
            out = emit_dp_rgba_2b(uint4(cmin, amin), uint4(cmax, amax), 0u, wa, t5lut, q47_lut);
        }
    } else {
        for (uint it = 0u; it < 2u; it++) {
            float3 acc = float3(0.0f);
            for (uint i = 0u; i < 16u; i++) {
                float3 d = float3(px[i].rgb) - mean;
                acc += d * dot(d, axis);
            }
            float l2 = dot(acc, acc);
            if (l2 > 1e-4f) axis = acc * rsqrt(l2);
        }
        axis = normalize(axis);

        float tmin = 1e9f, tmax = -1e9f;
        float tproj[16];
        for (uint i = 0u; i < 16u; i++) {
            float t = dot(float3(px[i].rgb) - mean, axis);
            tproj[i] = t;
            tmin = min(tmin, t);
            tmax = max(tmax, t);
        }
        uint3 e0 = uint3(clamp(rint(mean + axis * tmin), 0.0f, 255.0f));
        uint3 e1 = uint3(clamp(rint(mean + axis * tmax), 0.0f, 255.0f));
        float inv_span = (tmax > tmin + 1e-4f) ? (1.0f / (tmax - tmin)) : 0.0f;

        if (amin == 255u && amax == 255u) {
            ulong w48 = 0ul;
            for (uint i = 0u; i < 16u; i++) {
                uint q = (uint)clamp(rint((tproj[i] - tmin) * inv_span * 7.0f), 0.0f, 7.0f);
                w48 |= ((ulong)q) << (3u * i);
            }
            out = emit_sp_3b(e0, e1, w48);
        } else {
            uint wc = 0u, wa = 0u;
            uint aspan = amax - amin;
            for (uint i = 0u; i < 16u; i++) {
                uint qc = (uint)clamp(rint((tproj[i] - tmin) * inv_span * 3.0f), 0.0f, 3.0f);
                uint qa = aspan ? ((px[i].a - amin) * 3u + (aspan >> 1)) / aspan : 0u;
                wc |= qc << (2u * i);
                wa |= min(qa, 3u) << (2u * i);
            }
            out = emit_dp_rgba_2b(uint4(e0, amin), uint4(e1, amax), wc, wa, t5lut, q47_lut);
        }
    }

    device ulong2 *dst = (device ulong2 *)(dst_base + p.dst_off);
    dst[g.y * p.nbx + g.x] = out;
}

// ============================================================================
// Section 4: Kernel 3 — Closed-Form BC4 / BC5 -> Hardware EAC R11 / RG11
//   p.fmt = 4: BC4_UNORM -> MTLPixelFormatEAC_R11Unorm  (8 B/block)
//   p.fmt = 5: BC4_SNORM -> MTLPixelFormatEAC_R11Snorm  (8 B/block)
//   p.fmt = 6: BC5_UNORM -> MTLPixelFormatEAC_RG11Unorm (16 B/block)
//   p.fmt = 7: BC5_SNORM -> MTLPixelFormatEAC_RG11Snorm (16 B/block)
// ============================================================================

// Official Khronos OpenGL ES 3.0 Table C.2.3 (16 3-bit modifier tables for EAC)
constant char EAC_MODS[16][8] = {
    { -3, -6,  -9, -15, 2, 5, 8, 14 },
    { -3, -7, -10, -13, 2, 6, 9, 12 },
    { -2, -5,  -8, -13, 1, 4, 7, 12 },
    { -2, -4,  -6, -13, 1, 3, 5, 12 },
    { -3, -6,  -8, -12, 2, 5, 7, 11 },
    { -3, -7,  -9, -11, 2, 6, 8, 10 },
    { -4, -7,  -8, -11, 3, 6, 7, 10 },
    { -3, -5,  -8, -11, 2, 4, 7, 10 },
    { -2, -6,  -8, -10, 1, 5, 7,  9 },
    { -2, -5,  -8, -10, 1, 4, 7,  9 },
    { -2, -4,  -8, -10, 1, 3, 7,  9 },
    { -2, -5,  -7, -10, 1, 4, 6,  9 },
    { -3, -4,  -7, -10, 2, 3, 6,  9 },
    { -1, -2,  -3, -10, 0, 1, 2,  9 },
    { -4, -6,  -8,  -9, 3, 5, 7,  8 },
    { -3, -5,  -7,  -9, 2, 4, 6,  8 }
};

static inline ulong bswap64(ulong x) {
    x = ((x & 0x00FF00FF00FF00FFul) << 8)  | ((x >> 8)  & 0x00FF00FF00FF00FFul);
    x = ((x & 0x0000FFFF0000FFFFul) << 16) | ((x >> 16) & 0x0000FFFF0000FFFFul);
    return (x << 32) | (x >> 32);
}

// Decode one 8-byte BC4 channel into 16 11-bit targets in EAC column-major order (p = x*4 + y):
//   is_snorm == false -> target in [0, 2047]
//   is_snorm == true  -> target in [-1023, 1023]
static inline void decode_bc4_to_11bit(device const uchar *b, bool is_snorm, thread int (&v11)[16]) {
    uint lo24 = (uint)b[2] | ((uint)b[3] << 8) | ((uint)b[4] << 16);
    uint hi24 = (uint)b[5] | ((uint)b[6] << 8) | ((uint)b[7] << 16);
    int pal[8];

    if (!is_snorm) {
        int e0 = (int)b[0], e1 = (int)b[1];
        // Scale 8-bit [0,255] -> exact 11-bit [0,2047]: (c * 2047 + 127) / 255 == (c << 3) | (c >> 5)
        int p0 = (e0 << 3) | (e0 >> 5);
        int p1 = (e1 << 3) | (e1 >> 5);
        pal[0] = p0;
        pal[1] = p1;
        if (e0 > e1) {
            for (int k = 2; k < 8; k++) pal[k] = ((8 - k) * p0 + (k - 1) * p1 + 3) / 7;
        } else {
            for (int k = 2; k < 6; k++) pal[k] = ((6 - k) * p0 + (k - 1) * p1 + 2) / 5;
            pal[6] = 0;
            pal[7] = 2047;
        }
    } else {
        int e0 = max((int)(char)b[0], -127);
        int e1 = max((int)(char)b[1], -127);
        int p0 = (e0 * 1023) / 127;
        int p1 = (e1 * 1023) / 127;
        pal[0] = p0;
        pal[1] = p1;
        if ((int)(char)b[0] > (int)(char)b[1]) {
            for (int k = 2; k < 8; k++) pal[k] = ((8 - k) * p0 + (k - 1) * p1) / 7;
        } else {
            for (int k = 2; k < 6; k++) pal[k] = ((6 - k) * p0 + (k - 1) * p1) / 5;
            pal[6] = -1023;
            pal[7] = 1023;
        }
    }

    for (uint y = 0u; y < 4u; y++) {
        for (uint x = 0u; x < 4u; x++) {
            uint rm = y * 4u + x;  // BC4 row-major texel index
            uint cm = x * 4u + y;  // EAC column-major texel index
            uint idx = (rm < 8u) ? ((lo24 >> (3u * rm)) & 7u) : ((hi24 >> (3u * (rm - 8u))) & 7u);
            v11[cm] = pal[idx];
        }
    }
}

// Fit 16 column-major 11-bit samples into a single 64-bit big-endian hardware EAC block.
static inline ulong encode_eac_11bit(thread const int (&v11)[16], bool is_snorm) {
    int vmin = v11[0], vmax = v11[0];
    for (uint i = 1u; i < 16u; i++) {
        vmin = min(vmin, v11[i]);
        vmax = max(vmax, v11[i]);
    }
    int span = vmax - vmin;

    // 4 maximally distinct Khronos EAC tables: uniform (15), wide (0), mid-asymmetric (8), fine (13)
    const uint kCandTables[4] = { 15u, 8u, 5u, 0u };
    uint best_err = 0xFFFFFFFFu;
    ulong best_word = 0ul;

    int lo_clamp = is_snorm ? -1023 : 0;
    int hi_clamp = is_snorm ?  1023 : 2047;

    for (uint ti = 0u; ti < 4u; ti++) {
        uint tbl = kCandTables[ti];
        int mod_min = (int)EAC_MODS[tbl][3]; // most negative
        int mod_max = (int)EAC_MODS[tbl][7]; // most positive
        int tbl_span = mod_max - mod_min;    // 17..29

        uint mult = 0u;
        if (span > tbl_span) {
            mult = clamp((uint)((span + tbl_span * 4) / (tbl_span * 8)), 1u, 15u);
        }
        int step = (mult == 0u) ? 1 : (int)(8u * mult);

        // Solve center + 0.5*(mod_min + mod_max)*step ~= 0.5*(vmin + vmax)
        // Note: in all 16 Khronos tables, mod_min + mod_max == -1!
        int desired_center = ((vmin + vmax) + step) >> 1;
        int base_enc;
        int center;
        if (!is_snorm) {
            base_enc = clamp((desired_center - 4 + 4) >> 3, 0, 255);
            center = base_enc * 8 + 4;
        } else {
            // Khronos EAC snorm forbids -128; valid signed base is [-127, 127].
            int sb = clamp((desired_center >= 0 ? (desired_center + 4) : (desired_center - 4)) / 8, -127, 127);
            base_enc = sb & 0xFF;
            center = sb * 8;
        }

        uint err = 0u;
        ulong pix48 = 0ul;
        for (uint p = 0u; p < 16u; p++) {
            int target = v11[p];
            uint best_k = 0u;
            uint best_d = 0xFFFFFFFFu;
            for (uint k = 0u; k < 8u; k++) {
                int rec = clamp(center + (int)EAC_MODS[tbl][k] * step, lo_clamp, hi_clamp);
                int diff = target - rec;
                uint d2 = (uint)(diff * diff);
                if (d2 < best_d) {
                    best_d = d2;
                    best_k = k;
                }
            }
            err += best_d;
            pix48 = (pix48 << 3) | (ulong)best_k;
        }

        if (err < best_err) {
            best_err = err;
            ulong hdr = (((ulong)(uint)base_enc) << 56)
                      | (((ulong)(mult & 15u))   << 52)
                      | (((ulong)(tbl & 15u))    << 48)
                      | (pix48 & 0x0000FFFFFFFFFFFFul);
            best_word = bswap64(hdr);
            if (err == 0u) break;
        }
    }
    return best_word;
}

kernel void bc45_to_eac(device const uchar *src_base [[buffer(0)]],
                        device uchar *dst_base [[buffer(1)]],
                        constant TranscodeParams &p [[buffer(2)]],
                        uint2 g [[thread_position_in_grid]]) {
    if (g.x >= p.nbx || g.y >= p.nby) return;
    bool is_bc5   = (p.fmt == 6u || p.fmt == 7u);
    bool is_snorm = (p.fmt == 5u || p.fmt == 7u);
    uint bb = is_bc5 ? 16u : 8u;

    device const uchar *src = src_base + p.src_off + g.y * p.src_pitch + g.x * bb;
    int ch0[16];
    decode_bc4_to_11bit(src, is_snorm, ch0);
    ulong eac0 = encode_eac_11bit(ch0, is_snorm);

    uint idx = g.y * p.nbx + g.x;
    if (!is_bc5) {
        device ulong *dst = (device ulong *)(dst_base + p.dst_off);
        dst[idx] = eac0;
    } else {
        int ch1[16];
        decode_bc4_to_11bit(src + 8, is_snorm, ch1);
        ulong eac1 = encode_eac_11bit(ch1, is_snorm);
        device ulong2 *dst = (device ulong2 *)(dst_base + p.dst_off);
        dst[idx] = ulong2(eac0, eac1);
    }
}
