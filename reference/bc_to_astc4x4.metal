// GPU transcoding of BC1 / BC2 / BC3 blocks to native Apple GPU ASTC 4x4 blocks
// (MTLPixelFormatASTC_4x4_LDR / MTLPixelFormatASTC_4x4_sRGB) on GPUs without BC support
// (A15 Apple TV 4K, A15/A16 iPhones, or DM_TEST_NO_BC=1). Cuts RGBA BC VRAM and texture
// bandwidth by 4x compared to uncompressed RGBA8 while keeping native mip resolution and
// avoiding MTLTextureUsageShaderWrite on the destination texture.
#include <metal_stdlib>
using namespace metal;

static inline uint pack5trits(uint t0, uint t1, uint t2, uint t3, uint t4, constant uchar *lut) {
    return (uint)lut[(((t4 * 3u + t3) * 3u + t2) * 3u + t1) * 3u + t0];
}

static inline uint3 unpack565(uint c) {
    uint r = (c >> 11) & 31u, g = (c >> 5) & 63u, b = c & 31u;
    return uint3((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2));
}

// Single-plane 4x4, 2-bit weights (BlockMode 0x042), 1 partition, CEM=8 (8-bit LDR RGB direct).
// 32 weight bits sit bit-reversed in bits 96..127 -> hi[63:32] = reverse_bits(w).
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

// Dual-plane 4x4, 2-bit weights (BlockMode 0x442), 1 partition, CEM=12 (range 47), CCS=3 (alpha).
// q47_lut[c] = uchar2(encoded_0_to_47, hardware_unquantized_byte) so swap check prevents
// ASTC blue-contraction on 100% of blocks.
static inline ulong2 emit_dp_rgba_2b(uint4 e0, uint4 e1, uint wc, uint wa, constant uchar *t5lut, constant uchar2 *q47_lut) {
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

// Vectorized BC1/2/3 4-color index remap: {0,1,2,3} -> {0,3,1,2}
static inline uint remap_bc_2b(uint ix) {
    uint b0 = ix & 0x55555555u;
    uint b1 = (ix >> 1) & 0x55555555u;
    return (b0 ^ b1) | (b0 << 1);
}

struct P {
    uint src_off, src_pitch, dst_off, nbx, nby, fmt, pad0, pad1;
};

kernel void bc_to_astc(device const uchar *src_base [[buffer(0)]],
                       device uchar *dst_base [[buffer(1)]],
                       constant P &p [[buffer(2)]],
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
