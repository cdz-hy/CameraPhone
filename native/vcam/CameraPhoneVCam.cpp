// CameraPhone Virtual Camera - High-Compatibility, Ultra-Low-Latency DirectShow Source Filter
// Compatible with: OBS Studio, Bilibili Livehime, Douyin Live Companion, WeChat, QQ,
// Tencent Meeting, DingTalk, Zoom, Chrome/Edge, FFmpeg, etc.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <mmsystem.h>
#include <objbase.h>
#include <initguid.h>
#include <dshow.h>
#include <dvdmedia.h>
#include <strmif.h>
#include <ks.h>
#include <ksproxy.h>
#include <process.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <string>
#include <vector>

// CLSID_CameraPhoneVCam: {C8E5A1B2-4D3F-4A9E-9C21-7F0B6D5E4A11}
static const GUID CLSID_CameraPhoneVCam =
{ 0xc8e5a1b2, 0x4d3f, 0x4a9e, { 0x9c, 0x21, 0x7f, 0x0b, 0x6d, 0x5e, 0x4a, 0x11 } };

// IID_IAMFilterMiscFlags
static const GUID IID_IAMFilterMiscFlags_Local =
{ 0x2dd74950, 0xa890, 0x11d1, { 0xab, 0xe8, 0x00, 0xa0, 0xc9, 0x05, 0xf3, 0x75 } };

// IID_IAMDroppedFrames
static const GUID IID_IAMDroppedFrames_Local =
{ 0xc6e13344, 0x30ac, 0x11d0, { 0xa1, 0x8c, 0x00, 0xa0, 0xc9, 0x11, 0x80, 0x56 } };

// IID_IQualityControl
static const GUID IID_IQualityControl_Local =
{ 0x56a868a5, 0x0ad4, 0x11ce, { 0xb0, 0x3a, 0x00, 0x20, 0xaf, 0x0b, 0xa7, 0x70 } };

static const wchar_t* kFriendlyName   = L"CameraPhone Virtual Camera";
static const wchar_t* kMmfName        = L"Local\\CameraPhoneVCam";
static const wchar_t* kFrameEventName = L"Local\\CameraPhoneVCamFrame";
static const wchar_t* kPinName        = L"Capture";

#pragma pack(push, 1)
struct VCamHeader {
    uint32_t magic;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t format;   // 0 = BGR24 top-down, 1 = NV12
    uint32_t fps;
    uint64_t seq;
    uint64_t pts_ms;
    uint32_t frame_size;
    uint32_t reserved;
};
#pragma pack(pop)

static const uint32_t kMagic      = 0x50435643u; /* CVCP */
static const uint32_t kFmtBgr24   = 0u;
static const uint32_t kFmtNv12    = 1u;
static const uint64_t kMaxPixels  = 1920ull * 1080ull;
static const size_t   kMaxPayload = (size_t)(1920ull * 1080ull * 3ull);

static HINSTANCE g_hInst       = nullptr;
static LONG      g_serverLocks = 0;
static LONG      g_objects     = 0;
static void LockModule()   { InterlockedIncrement(&g_objects); }
static void UnlockModule() { InterlockedDecrement(&g_objects); }

static inline uint8_t clamp8(int v) {
    return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}

static void freeMedia(AM_MEDIA_TYPE* pmt) {
    if (!pmt) return;
    if (pmt->cbFormat && pmt->pbFormat) {
        CoTaskMemFree(pmt->pbFormat);
        pmt->cbFormat = 0;
        pmt->pbFormat = nullptr;
    }
    if (pmt->pUnk) {
        pmt->pUnk->Release();
        pmt->pUnk = nullptr;
    }
}

static bool copyMedia(AM_MEDIA_TYPE* dst, const AM_MEDIA_TYPE* src) {
    memset(dst, 0, sizeof(*dst));
    *dst = *src;
    dst->pbFormat = nullptr;
    dst->pUnk = nullptr;
    if (src->cbFormat && src->pbFormat) {
        dst->pbFormat = (BYTE*)CoTaskMemAlloc(src->cbFormat);
        if (!dst->pbFormat) {
            dst->cbFormat = 0;
            return false;
        }
        memcpy(dst->pbFormat, src->pbFormat, src->cbFormat);
    }
    if (src->pUnk) {
        dst->pUnk = src->pUnk;
        dst->pUnk->AddRef();
    }
    return true;
}

enum OutPixFmt {
    OUT_NV12  = 0,
    OUT_YUY2  = 1,
    OUT_RGB32 = 2,
    OUT_RGB24 = 3,
    OUT_COUNT = 4
};

static bool extractVideoInfo(const AM_MEDIA_TYPE* pmt,
                             int& outW, int& outH, int& outFps,
                             OutPixFmt& outFmt, bool& outTopDownRgb,
                             long& outSampleSize) {
    if (!pmt || pmt->majortype != MEDIATYPE_Video) return false;
    if (pmt->subtype == MEDIASUBTYPE_NV12)       outFmt = OUT_NV12;
    else if (pmt->subtype == MEDIASUBTYPE_YUY2)  outFmt = OUT_YUY2;
    else if (pmt->subtype == MEDIASUBTYPE_RGB32) outFmt = OUT_RGB32;
    else if (pmt->subtype == MEDIASUBTYPE_RGB24) outFmt = OUT_RGB24;
    else return false;

    const BITMAPINFOHEADER* bih = nullptr;
    REFERENCE_TIME avg = 0;
    if (pmt->formattype == FORMAT_VideoInfo && pmt->pbFormat && pmt->cbFormat >= sizeof(VIDEOINFOHEADER)) {
        const VIDEOINFOHEADER* vih = (const VIDEOINFOHEADER*)pmt->pbFormat;
        bih = &vih->bmiHeader;
        avg = vih->AvgTimePerFrame;
    } else if (pmt->formattype == FORMAT_VideoInfo2 && pmt->pbFormat && pmt->cbFormat >= sizeof(VIDEOINFOHEADER2)) {
        const VIDEOINFOHEADER2* vih2 = (const VIDEOINFOHEADER2*)pmt->pbFormat;
        bih = &vih2->bmiHeader;
        avg = vih2->AvgTimePerFrame;
    } else {
        return false;
    }

    if (!bih || bih->biWidth < 16) return false;
    int64_t rawH = (int64_t)bih->biHeight;
    uint64_t absH = (uint64_t)(rawH < 0 ? -rawH : rawH);
    if (absH < 16 || absH > 4096ull || bih->biWidth > 4096) return false;
    if ((uint64_t)bih->biWidth * absH > kMaxPixels) return false;

    outW = bih->biWidth;
    outH = (int)absH;
    // YUV 4:2:0 / 4:2:2 formats require even dimensions for chroma alignment.
    if ((outFmt == OUT_NV12 || outFmt == OUT_YUY2) && ((outW & 1) || (outH & 1))) {
        return false;
    }
    outTopDownRgb = ((outFmt == OUT_RGB24 || outFmt == OUT_RGB32) && bih->biHeight < 0);
    if (avg > 0) {
        outFps = (int)((10000000LL + avg / 2) / avg);
    } else {
        outFps = 30;
    }
    if (outFps < 1) outFps = 30;
    if (outFps > 60) outFps = 60;

    size_t calc = 0;
    switch (outFmt) {
        case OUT_NV12:  calc = (size_t)outW * outH * 3 / 2; break;
        case OUT_YUY2:  calc = (size_t)outW * outH * 2;     break;
        case OUT_RGB32: calc = (size_t)outW * outH * 4;     break;
        case OUT_RGB24: calc = (size_t)outW * outH * 3;     break;
        default:        calc = (size_t)outW * outH * 3;     break;
    }
    outSampleSize = (long)std::max(calc, (size_t)bih->biSizeImage);
    return true;
}

static bool isSupportedVideo(const AM_MEDIA_TYPE* pmt) {
    int w, h, fps; OutPixFmt fmt; bool td; long sz;
    return extractVideoInfo(pmt, w, h, fps, fmt, td, sz);
}

// ============================================================================
// High-Precision Color Conversions & Anti-Aliased Scalers (BT.709 HD / BT.601 SD)
// ============================================================================

struct YuvRgbCoeffs {
    int cY, cRV, cGU, cGV, cBU;
};

static inline YuvRgbCoeffs getYuvToRgbCoeffs(int w, int h) {
    // ITU-R BT.709 limited-range for HD (>= 720p), BT.601 limited-range for SD
    if (w >= 1280 || h >= 1280) {
        return { 298, 459, -55, -136, 541 };
    }
    return { 298, 409, -100, -208, 516 };
}

struct RgbYuvCoeffs {
    int yR, yG, yB;
    int uR, uG, uB;
    int vR, vG, vB;
};

static inline RgbYuvCoeffs getRgbToYuvCoeffs(int w, int h) {
    if (w >= 1280 || h >= 1280) {
        // BT.709 limited-range (zero chroma bias on gray: -26-86+112=0, 112-102-10=0)
        return { 47, 157, 16, -26, -86, 112, 112, -102, -10 };
    }
    // BT.601 limited-range
    return { 66, 129, 25, -38, -74, 112, 112, -94, -18 };
}

static void bgr24ToYuy2(const uint8_t* __restrict bgr, uint8_t* __restrict out, int w, int h) {
    const RgbYuvCoeffs c = getRgbToYuvCoeffs(w, h);
    for (int y = 0; y < h; ++y) {
        const uint8_t* s = bgr + (size_t)y * w * 3;
        uint8_t* d = out + (size_t)y * w * 2;
        for (int x = 0; x < w; x += 2) {
            int b0 = s[0], g0 = s[1], r0 = s[2];
            int b1 = b0, g1 = g0, r1 = r0;
            if (x + 1 < w) { b1 = s[3]; g1 = s[4]; r1 = s[5]; }
            int y0 = ((c.yR * r0 + c.yG * g0 + c.yB * b0 + 128) >> 8) + 16;
            int y1 = ((c.yR * r1 + c.yG * g1 + c.yB * b1 + 128) >> 8) + 16;
            int r = (r0 + r1) >> 1, g = (g0 + g1) >> 1, b = (b0 + b1) >> 1;
            int u = ((c.uR * r + c.uG * g + c.uB * b + 128) >> 8) + 128;
            int v = ((c.vR * r + c.vG * g + c.vB * b + 128) >> 8) + 128;
            d[0] = clamp8(y0); d[1] = clamp8(u); d[2] = clamp8(y1); d[3] = clamp8(v);
            s += 6; d += 4;
        }
    }
}

static void bgr24ToNv12(const uint8_t* __restrict bgr, uint8_t* __restrict out, int w, int h) {
    const RgbYuvCoeffs c = getRgbToYuvCoeffs(w, h);
    uint8_t* yPlane  = out;
    uint8_t* uvPlane = out + (size_t)w * h;
    for (int y = 0; y < h; ++y) {
        const uint8_t* s = bgr + (size_t)y * w * 3;
        uint8_t* yRow = yPlane + (size_t)y * w;
        for (int x = 0; x < w; ++x) {
            yRow[x] = clamp8(((c.yR * s[2] + c.yG * s[1] + c.yB * s[0] + 128) >> 8) + 16);
            s += 3;
        }
        if ((y & 1) == 0 && y + 1 < h) {
            const uint8_t* s1 = bgr + (size_t)y * w * 3;
            const uint8_t* s2 = s1 + (size_t)w * 3;
            uint8_t* uvRow = uvPlane + (size_t)(y >> 1) * w;
            for (int x = 0; x < w; x += 2) {
                int b = (s1[0] + s1[3] + s2[0] + s2[3] + 2) >> 2;
                int g = (s1[1] + s1[4] + s2[1] + s2[4] + 2) >> 2;
                int r = (s1[2] + s1[5] + s2[2] + s2[5] + 2) >> 2;
                uvRow[x]     = clamp8(((c.uR * r + c.uG * g + c.uB * b + 128) >> 8) + 128);
                uvRow[x + 1] = clamp8(((c.vR * r + c.vG * g + c.vB * b + 128) >> 8) + 128);
                s1 += 6; s2 += 6;
            }
        }
    }
}

static void bgr24ToRgb24(const uint8_t* __restrict bgr, uint8_t* __restrict out, int w, int h, bool bottomUp) {
    size_t rowStride = (size_t)w * 3;
    if (!bottomUp) {
        memcpy(out, bgr, rowStride * h);
        return;
    }
    for (int y = 0; y < h; ++y) {
        memcpy(out + (size_t)(h - 1 - y) * rowStride, bgr + (size_t)y * rowStride, rowStride);
    }
}

static void bgr24ToRgb32(const uint8_t* __restrict bgr, uint8_t* __restrict out, int w, int h, bool bottomUp) {
    for (int y = 0; y < h; ++y) {
        const uint8_t* s = bgr + (size_t)y * w * 3;
        uint8_t* d = out + (size_t)(bottomUp ? (h - 1 - y) : y) * w * 4;
        for (int x = 0; x < w; ++x) {
            d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = 255;
            s += 3; d += 4;
        }
    }
}

/** Smooth NV12 -> YUY2 with 3:1 vertical chroma interpolation (eliminates 2-row chroma staircasing). */
static void nv12ToYuy2(const uint8_t* __restrict nv12, uint8_t* __restrict out, int w, int h) {
    const uint8_t* yPlane  = nv12;
    const uint8_t* uvPlane = nv12 + (size_t)w * h;
    const int uvH = h >> 1;
    for (int y = 0; y < h; ++y) {
        const uint8_t* yr = yPlane + (size_t)y * w;
        const int uvRowA = y >> 1;
        const int uvRowB = (y & 1) ? std::min(uvH - 1, uvRowA + 1) : std::max(0, uvRowA - 1);
        const uint8_t* uvrA = uvPlane + (size_t)uvRowA * w;
        const uint8_t* uvrB = uvPlane + (size_t)uvRowB * w;
        uint8_t* d = out + (size_t)y * w * 2;
        if (uvRowA == uvRowB) {
            for (int x = 0; x < w; x += 2) {
                d[0] = yr[x];
                d[1] = uvrA[x];
                d[2] = yr[x + 1];
                d[3] = uvrA[x + 1];
                d += 4;
            }
        } else {
            for (int x = 0; x < w; x += 2) {
                d[0] = yr[x];
                d[1] = (uint8_t)((3 * (int)uvrA[x]     + (int)uvrB[x]     + 2) >> 2);
                d[2] = yr[x + 1];
                d[3] = (uint8_t)((3 * (int)uvrA[x + 1] + (int)uvrB[x + 1] + 2) >> 2);
                d += 4;
            }
        }
    }
}

static void nv12ToRgb24(const uint8_t* __restrict nv12, uint8_t* __restrict out, int w, int h, bool bottomUp) {
    const YuvRgbCoeffs c = getYuvToRgbCoeffs(w, h);
    const uint8_t* yPlane  = nv12;
    const uint8_t* uvPlane = nv12 + (size_t)w * h;
    const int uvH = h >> 1;
    for (int y = 0; y < h; ++y) {
        const uint8_t* yr = yPlane + (size_t)y * w;
        const int uvRowA = y >> 1;
        const int uvRowB = (y & 1) ? std::min(uvH - 1, uvRowA + 1) : std::max(0, uvRowA - 1);
        const uint8_t* uvrA = uvPlane + (size_t)uvRowA * w;
        const uint8_t* uvrB = uvPlane + (size_t)uvRowB * w;
        uint8_t* d = out + (size_t)(bottomUp ? (h - 1 - y) : y) * w * 3;
        for (int x = 0; x < w; x += 2) {
            int u0 = ((3 * (int)uvrA[x]     + (int)uvrB[x]     + 2) >> 2) - 128;
            int v0 = ((3 * (int)uvrA[x + 1] + (int)uvrB[x + 1] + 2) >> 2) - 128;
            int nx = (x + 2 < w) ? (x + 2) : x;
            int uN = ((3 * (int)uvrA[nx]     + (int)uvrB[nx]     + 2) >> 2) - 128;
            int vN = ((3 * (int)uvrA[nx + 1] + (int)uvrB[nx + 1] + 2) >> 2) - 128;
            int u1 = (u0 + uN) >> 1;
            int v1 = (v0 + vN) >> 1;

            int y0 = (c.cY * ((int)yr[x] - 16)) >> 8;
            int y1 = (c.cY * ((int)yr[x + 1] - 16)) >> 8;
            d[0] = clamp8(y0 + ((c.cBU * u0 + 128) >> 8));
            d[1] = clamp8(y0 + ((c.cGU * u0 + c.cGV * v0 + 128) >> 8));
            d[2] = clamp8(y0 + ((c.cRV * v0 + 128) >> 8));
            d[3] = clamp8(y1 + ((c.cBU * u1 + 128) >> 8));
            d[4] = clamp8(y1 + ((c.cGU * u1 + c.cGV * v1 + 128) >> 8));
            d[5] = clamp8(y1 + ((c.cRV * v1 + 128) >> 8));
            d += 6;
        }
    }
}

static void nv12ToRgb32(const uint8_t* __restrict nv12, uint8_t* __restrict out, int w, int h, bool bottomUp) {
    const YuvRgbCoeffs c = getYuvToRgbCoeffs(w, h);
    const uint8_t* yPlane  = nv12;
    const uint8_t* uvPlane = nv12 + (size_t)w * h;
    const int uvH = h >> 1;
    for (int y = 0; y < h; ++y) {
        const uint8_t* yr = yPlane + (size_t)y * w;
        const int uvRowA = y >> 1;
        const int uvRowB = (y & 1) ? std::min(uvH - 1, uvRowA + 1) : std::max(0, uvRowA - 1);
        const uint8_t* uvrA = uvPlane + (size_t)uvRowA * w;
        const uint8_t* uvrB = uvPlane + (size_t)uvRowB * w;
        uint8_t* d = out + (size_t)(bottomUp ? (h - 1 - y) : y) * w * 4;
        for (int x = 0; x < w; x += 2) {
            int u0 = ((3 * (int)uvrA[x]     + (int)uvrB[x]     + 2) >> 2) - 128;
            int v0 = ((3 * (int)uvrA[x + 1] + (int)uvrB[x + 1] + 2) >> 2) - 128;
            int nx = (x + 2 < w) ? (x + 2) : x;
            int uN = ((3 * (int)uvrA[nx]     + (int)uvrB[nx]     + 2) >> 2) - 128;
            int vN = ((3 * (int)uvrA[nx + 1] + (int)uvrB[nx + 1] + 2) >> 2) - 128;
            int u1 = (u0 + uN) >> 1;
            int v1 = (v0 + vN) >> 1;

            int y0 = (c.cY * ((int)yr[x] - 16)) >> 8;
            int y1 = (c.cY * ((int)yr[x + 1] - 16)) >> 8;
            d[0] = clamp8(y0 + ((c.cBU * u0 + 128) >> 8));
            d[1] = clamp8(y0 + ((c.cGU * u0 + c.cGV * v0 + 128) >> 8));
            d[2] = clamp8(y0 + ((c.cRV * v0 + 128) >> 8));
            d[3] = 255;
            d[4] = clamp8(y1 + ((c.cBU * u1 + 128) >> 8));
            d[5] = clamp8(y1 + ((c.cGU * u1 + c.cGV * v1 + 128) >> 8));
            d[6] = clamp8(y1 + ((c.cRV * v1 + 128) >> 8));
            d[7] = 255;
            d += 8;
        }
    }
}

struct BoxSpan {
    int      i0;
    int      i1;
    uint16_t wFirst;
    uint16_t wLast;
    uint32_t wTotal;
    uint32_t invW20; // floor((1 << 20) / wTotal + 0.5) for division-free averaging
};

static inline BoxSpan makeBoxSpan(double a, double b, int limit) {
    if (a < 0.0) a = 0.0;
    if (b > (double)limit) b = (double)limit;
    if (b <= a) b = std::min((double)limit, a + 1e-6);
    int i0 = std::max(0, std::min(limit - 1, (int)std::floor(a)));
    int i1 = std::max(i0, std::min(limit - 1, (int)std::ceil(b) - 1));
    if (i0 == i1) {
        return { i0, i0, 256, 256, 256, (1u << 20) / 256u };
    }
    int wf = (int)std::lround(((double)(i0 + 1) - a) * 256.0);
    int wl = (int)std::lround((b - (double)i1) * 256.0);
    if (wf < 1) wf = 1; else if (wf > 256) wf = 256;
    if (wl < 1) wl = 1; else if (wl > 256) wl = 256;
    uint32_t total = (uint32_t)wf + (uint32_t)wl + (uint32_t)(i1 - i0 - 1) * 256u;
    uint32_t inv = (uint32_t)(((1ull << 20) + (total >> 1)) / total);
    return { i0, i1, (uint16_t)wf, (uint16_t)wl, total, inv };
}

static inline uint32_t avgRow1C_4(const uint8_t* row, const BoxSpan& sp) {
    // Returns horizontal average scaled by 16 (4 fractional bits) with zero divisions
    if (sp.i0 == sp.i1) return (uint32_t)row[sp.i0] << 4;
    uint32_t s = (uint32_t)row[sp.i0] * sp.wFirst + (uint32_t)row[sp.i1] * sp.wLast;
    for (int i = sp.i0 + 1; i < sp.i1; ++i) s += (uint32_t)row[i] << 8;
    return (uint32_t)(((uint64_t)s * sp.invW20 + (1u << 15)) >> 16);
}

static inline void avgRowUV_4(const uint8_t* row, const BoxSpan& sp, uint32_t& outU, uint32_t& outV) {
    if (sp.i0 == sp.i1) {
        outU = (uint32_t)row[sp.i0 << 1] << 4;
        outV = (uint32_t)row[(sp.i0 << 1) + 1] << 4;
        return;
    }
    uint32_t su = (uint32_t)row[sp.i0 << 1] * sp.wFirst + (uint32_t)row[sp.i1 << 1] * sp.wLast;
    uint32_t sv = (uint32_t)row[(sp.i0 << 1) + 1] * sp.wFirst + (uint32_t)row[(sp.i1 << 1) + 1] * sp.wLast;
    for (int i = sp.i0 + 1; i < sp.i1; ++i) {
        su += (uint32_t)row[i << 1] << 8;
        sv += (uint32_t)row[(i << 1) + 1] << 8;
    }
    outU = (uint32_t)(((uint64_t)su * sp.invW20 + (1u << 15)) >> 16);
    outV = (uint32_t)(((uint64_t)sv * sp.invW20 + (1u << 15)) >> 16);
}

struct BilinTap {
    int i0;
    int i1;
    int w0; // 0..256
    int w1; // 256 - w0
};

static inline BilinTap makeBilinTap(double centerPos, int limit) {
    if (centerPos <= 0.0) return { 0, 0, 256, 0 };
    if (centerPos >= (double)(limit - 1)) return { limit - 1, limit - 1, 256, 0 };
    int i0 = (int)std::floor(centerPos);
    int i1 = std::min(limit - 1, i0 + 1);
    int w1 = (int)std::lround((centerPos - (double)i0) * 256.0);
    if (w1 < 0) w1 = 0; else if (w1 > 256) w1 = 256;
    return { i0, i1, 256 - w1, w1 };
}

/** High-clarity aspect-preserving fit scaler for NV12 (Area/Box downscale + Bilinear upscale). */
static void scaleNv12Fit(const uint8_t* src, int sw, int sh,
                         uint8_t* dst, int ow, int oh) {
    memset(dst, 16, (size_t)ow * oh);                        // Y = 16 (video black)
    memset(dst + (size_t)ow * oh, 128, (size_t)ow * oh / 2); // UV = 128 (neutral)

    double scale = std::min((double)ow / sw, (double)oh / sh);
    int dw = std::max(2, ((int)(sw * scale + 0.5)) & ~1);
    int dh = std::max(2, ((int)(sh * scale + 0.5)) & ~1);
    if (dw > ow) dw = ow & ~1;
    if (dh > oh) dh = oh & ~1;
    int x0 = ((ow - dw) / 2) & ~1;
    int y0 = ((oh - dh) / 2) & ~1;

    const uint8_t* syPlane  = src;
    const uint8_t* suvPlane = src + (size_t)sw * sh;
    uint8_t* dyPlane        = dst;
    uint8_t* duvPlane       = dst + (size_t)ow * oh;

    const bool useArea = (sw > dw * 3 / 2) || (sh > dh * 3 / 2);
    if (useArea) {
        std::vector<BoxSpan> xSpans(dw);
        for (int x = 0; x < dw; ++x) {
            xSpans[x] = makeBoxSpan((double)x * sw / dw, (double)(x + 1) * sw / dw, sw);
        }
        for (int y = 0; y < dh; ++y) {
            BoxSpan ys = makeBoxSpan((double)y * sh / dh, (double)(y + 1) * sh / dh, sh);
            uint8_t* drow = dyPlane + (size_t)(y + y0) * ow + x0;
            for (int x = 0; x < dw; ++x) {
                const BoxSpan& xs = xSpans[x];
                uint32_t acc;
                if (ys.i0 == ys.i1) {
                    acc = avgRow1C_4(syPlane + (size_t)ys.i0 * sw, xs);
                    drow[x] = (uint8_t)((acc + 8u) >> 4);
                } else {
                    acc = avgRow1C_4(syPlane + (size_t)ys.i0 * sw, xs) * ys.wFirst
                        + avgRow1C_4(syPlane + (size_t)ys.i1 * sw, xs) * ys.wLast;
                    for (int sy = ys.i0 + 1; sy < ys.i1; ++sy) {
                        acc += avgRow1C_4(syPlane + (size_t)sy * sw, xs) << 8;
                    }
                    drow[x] = (uint8_t)(((uint64_t)acc * ys.invW20 + (1u << 23)) >> 24);
                }
            }
        }
        int dh2 = dh >> 1, dw2 = dw >> 1, sh2 = sh >> 1, sw2 = sw >> 1;
        int x0_2 = x0 >> 1, y0_2 = y0 >> 1;
        std::vector<BoxSpan> uvXSpans(dw2);
        for (int x = 0; x < dw2; ++x) {
            uvXSpans[x] = makeBoxSpan((double)x * sw2 / dw2, (double)(x + 1) * sw2 / dw2, sw2);
        }
        for (int y = 0; y < dh2; ++y) {
            BoxSpan ys = makeBoxSpan((double)y * sh2 / dh2, (double)(y + 1) * sh2 / dh2, sh2);
            uint8_t* drow = duvPlane + (size_t)(y + y0_2) * ow + (x0_2 << 1);
            for (int x = 0; x < dw2; ++x) {
                const BoxSpan& xs = uvXSpans[x];
                uint32_t ru, rv;
                if (ys.i0 == ys.i1) {
                    avgRowUV_4(suvPlane + (size_t)ys.i0 * sw, xs, ru, rv);
                    drow[x << 1]       = (uint8_t)((ru + 8u) >> 4);
                    drow[(x << 1) + 1] = (uint8_t)((rv + 8u) >> 4);
                } else {
                    uint32_t accU = 0, accV = 0;
                    avgRowUV_4(suvPlane + (size_t)ys.i0 * sw, xs, ru, rv);
                    accU += ru * ys.wFirst; accV += rv * ys.wFirst;
                    avgRowUV_4(suvPlane + (size_t)ys.i1 * sw, xs, ru, rv);
                    accU += ru * ys.wLast;  accV += rv * ys.wLast;
                    for (int sy = ys.i0 + 1; sy < ys.i1; ++sy) {
                        avgRowUV_4(suvPlane + (size_t)sy * sw, xs, ru, rv);
                        accU += ru << 8; accV += rv << 8;
                    }
                    drow[x << 1]       = (uint8_t)(((uint64_t)accU * ys.invW20 + (1u << 23)) >> 24);
                    drow[(x << 1) + 1] = (uint8_t)(((uint64_t)accV * ys.invW20 + (1u << 23)) >> 24);
                }
            }
        }
        return;
    }

    // Center-aligned 8-bit fixed-point bilinear interpolation for Y and UV planes
    std::vector<BilinTap> xTaps(dw);
    const double stepX = (double)sw / dw;
    const double stepY = (double)sh / dh;
    for (int x = 0; x < dw; ++x) {
        xTaps[x] = makeBilinTap((x + 0.5) * stepX - 0.5, sw);
    }
    for (int y = 0; y < dh; ++y) {
        BilinTap yt = makeBilinTap((y + 0.5) * stepY - 0.5, sh);
        const uint8_t* r0 = syPlane + (size_t)yt.i0 * sw;
        const uint8_t* r1 = syPlane + (size_t)yt.i1 * sw;
        uint8_t* drow = dyPlane + (size_t)(y + y0) * ow + x0;
        for (int x = 0; x < dw; ++x) {
            const BilinTap& xt = xTaps[x];
            int t0 = r0[xt.i0] * xt.w0 + r0[xt.i1] * xt.w1;
            int t1 = r1[xt.i0] * xt.w0 + r1[xt.i1] * xt.w1;
            drow[x] = (uint8_t)((t0 * yt.w0 + t1 * yt.w1 + 32768) >> 16);
        }
    }

    int dh2 = dh >> 1, dw2 = dw >> 1, sh2 = sh >> 1, sw2 = sw >> 1;
    int x0_2 = x0 >> 1, y0_2 = y0 >> 1;
    std::vector<BilinTap> uvXTaps(dw2);
    const double uvStepX = (double)sw2 / dw2;
    const double uvStepY = (double)sh2 / dh2;
    for (int x = 0; x < dw2; ++x) {
        uvXTaps[x] = makeBilinTap((x + 0.5) * uvStepX - 0.5, sw2);
    }
    for (int y = 0; y < dh2; ++y) {
        BilinTap yt = makeBilinTap((y + 0.5) * uvStepY - 0.5, sh2);
        const uint8_t* r0 = suvPlane + (size_t)yt.i0 * sw;
        const uint8_t* r1 = suvPlane + (size_t)yt.i1 * sw;
        uint8_t* drow = duvPlane + (size_t)(y + y0_2) * ow + (x0_2 << 1);
        for (int x = 0; x < dw2; ++x) {
            const BilinTap& xt = uvXTaps[x];
            int i0 = xt.i0 << 1, i1 = xt.i1 << 1;
            int uTop = r0[i0] * xt.w0 + r0[i1] * xt.w1;
            int uBot = r1[i0] * xt.w0 + r1[i1] * xt.w1;
            int vTop = r0[i0 + 1] * xt.w0 + r0[i1 + 1] * xt.w1;
            int vBot = r1[i0 + 1] * xt.w0 + r1[i1 + 1] * xt.w1;
            drow[x << 1]       = (uint8_t)((uTop * yt.w0 + uBot * yt.w1 + 32768) >> 16);
            drow[(x << 1) + 1] = (uint8_t)((vTop * yt.w0 + vBot * yt.w1 + 32768) >> 16);
        }
    }
}

/** High-clarity aspect-preserving fit scaler for BGR24 (Bilinear interpolation). */
static void scaleBgr24Fit(const uint8_t* src, int sw, int sh,
                          uint8_t* dst, int ow, int oh) {
    memset(dst, 0, (size_t)ow * oh * 3);
    double scale = std::min((double)ow / sw, (double)oh / sh);
    int dw = std::max(1, std::min(ow, (int)(sw * scale + 0.5)));
    int dh = std::max(1, std::min(oh, (int)(sh * scale + 0.5)));
    int x0 = (ow - dw) / 2;
    int y0 = (oh - dh) / 2;

    std::vector<BilinTap> xTaps(dw);
    const double stepX = (double)sw / dw;
    const double stepY = (double)sh / dh;
    for (int x = 0; x < dw; ++x) {
        xTaps[x] = makeBilinTap((x + 0.5) * stepX - 0.5, sw);
    }
    for (int y = 0; y < dh; ++y) {
        BilinTap yt = makeBilinTap((y + 0.5) * stepY - 0.5, sh);
        const uint8_t* r0 = src + (size_t)yt.i0 * sw * 3;
        const uint8_t* r1 = src + (size_t)yt.i1 * sw * 3;
        uint8_t* drow = dst + ((size_t)(y + y0) * ow + x0) * 3;
        for (int x = 0; x < dw; ++x) {
            const BilinTap& xt = xTaps[x];
            const uint8_t* p00 = r0 + (size_t)xt.i0 * 3;
            const uint8_t* p01 = r0 + (size_t)xt.i1 * 3;
            const uint8_t* p10 = r1 + (size_t)xt.i0 * 3;
            const uint8_t* p11 = r1 + (size_t)xt.i1 * 3;
            for (int ch = 0; ch < 3; ++ch) {
                int top = p00[ch] * xt.w0 + p01[ch] * xt.w1;
                int bot = p10[ch] * xt.w0 + p11[ch] * xt.w1;
                drow[x * 3 + ch] = (uint8_t)((top * yt.w0 + bot * yt.w1 + 32768) >> 16);
            }
        }
    }
}

/** Generate clean dark-teal standby frame in NV12 when Desktop is not connected. */
static void fillPlaceholderNv12(std::vector<uint8_t>& buf, int w, int h) {
    buf.resize((size_t)w * h * 3 / 2);
    uint8_t* yPlane  = buf.data();
    uint8_t* uvPlane = buf.data() + (size_t)w * h;
    // Deep studio slate-teal background (Y=28, U=132, V=120)
    memset(yPlane, 28, (size_t)w * h);
    for (size_t i = 0; i < (size_t)w * h / 2; i += 2) {
        uvPlane[i]     = 132;
        uvPlane[i + 1] = 120;
    }
    // Subtle mint accent bar in center so user immediately knows CameraPhone VCam is alive!
    int barW = w / 3, barH = std::max(6, h / 90);
    int bx0 = ((w - barW) / 2) & ~1;
    int by0 = ((h - barH) / 2) & ~1;
    for (int y = by0; y < by0 + barH && y < h; ++y) {
        memset(yPlane + (size_t)y * w + bx0, 178, barW);
        if ((y & 1) == 0) {
            uint8_t* uvr = uvPlane + (size_t)(y >> 1) * w + bx0;
            for (int x = 0; x < barW; x += 2) {
                uvr[x]     = 122; // mint tint U
                uvr[x + 1] = 92;  // mint tint V
            }
        }
    }
}

// ============================================================================
// Exported C helpers for Desktop Python (high-clarity NV12 preview & transform)
// ============================================================================

static inline void sampleUvFromTaps(const uint8_t* uvPlane, int sw,
                                    const BilinTap& xt, const BilinTap& yt,
                                    int& outU, int& outV) {
    const uint8_t* r0 = uvPlane + (size_t)yt.i0 * sw;
    const uint8_t* r1 = uvPlane + (size_t)yt.i1 * sw;
    int i0 = xt.i0 << 1, i1 = xt.i1 << 1;
    int uTop = r0[i0] * xt.w0 + r0[i1] * xt.w1;
    int uBot = r1[i0] * xt.w0 + r1[i1] * xt.w1;
    int vTop = r0[i0 + 1] * xt.w0 + r0[i1 + 1] * xt.w1;
    int vBot = r1[i0 + 1] * xt.w0 + r1[i1 + 1] * xt.w1;
    outU = (uTop * yt.w0 + uBot * yt.w1 + 32768) >> 16;
    outV = (vTop * yt.w0 + vBot * yt.w1 + 32768) >> 16;
}

extern "C" __declspec(dllexport) void cp_nv12_to_rgb24_resize(
    const uint8_t* nv12, int sw, int sh,
    uint8_t* rgbOut, int dw, int dh,
    int rotDeg, int mirror)
{
    if (!nv12 || !rgbOut || sw < 2 || sh < 2 || dw < 1 || dh < 1) return;
    if (sw > 4096 || sh > 4096 || dw > 4096 || dh > 4096) return;
    if ((sw & 1) || (sh & 1)) return;
    const uint8_t* yPlane  = nv12;
    const uint8_t* uvPlane = nv12 + (size_t)sw * sh;
    const YuvRgbCoeffs c = getYuvToRgbCoeffs(sw, sh);
    const int uvW = sw >> 1;
    const int uvH = sh >> 1;

    int rot = ((rotDeg % 360) + 360) % 360;
    const bool swapped = (rot == 90 || rot == 270);
    const int rw = swapped ? sh : sw;
    const int rh = swapped ? sw : sh;
    const double stepX = (double)rw / dw;
    const double stepY = (double)rh / dh;

    // Exact fractional Area/Box downsampling (division-free inner loop, precomputed UV taps)
    if (stepX >= 1.0 && stepY >= 1.0) {
        const bool uvBox = (stepX >= 2.0 && stepY >= 2.0);
        std::vector<BoxSpan>  oxSpans(dw), oySpans(dh);
        std::vector<BoxSpan>  oxUvSpans(dw), oyUvSpans(dh);
        std::vector<BilinTap> oxUvTaps(dw), oyUvTaps(dh);

        for (int ox = 0; ox < dw; ++ox) {
            double fx0 = (double)ox * stepX;
            double fx1 = (double)(ox + 1) * stepX;
            double mx0 = mirror ? ((double)rw - fx1) : fx0;
            double mx1 = mirror ? ((double)rw - fx0) : fx1;
            double a, b;
            int lim;
            if (rot == 0)        { a = mx0; b = mx1; lim = sw; }
            else if (rot == 180) { a = (double)sw - mx1; b = (double)sw - mx0; lim = sw; }
            else if (rot == 90)  { a = (double)sh - mx1; b = (double)sh - mx0; lim = sh; }
            else                 { a = mx0; b = mx1; lim = sh; }
            oxSpans[ox]   = makeBoxSpan(a, b, lim);
            oxUvSpans[ox] = makeBoxSpan(a * 0.5, b * 0.5, lim >> 1);
            oxUvTaps[ox]  = makeBilinTap(0.25 * (a + b) - 0.5, lim >> 1);
        }
        for (int oy = 0; oy < dh; ++oy) {
            double fy0 = (double)oy * stepY;
            double fy1 = (double)(oy + 1) * stepY;
            double a, b;
            int lim;
            if (rot == 0)        { a = fy0; b = fy1; lim = sh; }
            else if (rot == 180) { a = (double)sh - fy1; b = (double)sh - fy0; lim = sh; }
            else if (rot == 90)  { a = fy0; b = fy1; lim = sw; }
            else                 { a = (double)sw - fy1; b = (double)sw - fy0; lim = sw; }
            oySpans[oy]   = makeBoxSpan(a, b, lim);
            oyUvSpans[oy] = makeBoxSpan(a * 0.5, b * 0.5, lim >> 1);
            oyUvTaps[oy]  = makeBilinTap(0.25 * (a + b) - 0.5, lim >> 1);
        }

        for (int oy = 0; oy < dh; ++oy) {
            uint8_t* d = rgbOut + (size_t)oy * dw * 3;
            for (int ox = 0; ox < dw; ++ox) {
                const BoxSpan& sxSp = swapped ? oySpans[oy] : oxSpans[ox];
                const BoxSpan& sySp = swapped ? oxSpans[ox] : oySpans[oy];

                int ySample;
                if (sySp.i0 == sySp.i1) {
                    ySample = (int)((avgRow1C_4(yPlane + (size_t)sySp.i0 * sw, sxSp) + 8u) >> 4);
                } else {
                    uint32_t accY = avgRow1C_4(yPlane + (size_t)sySp.i0 * sw, sxSp) * sySp.wFirst
                                  + avgRow1C_4(yPlane + (size_t)sySp.i1 * sw, sxSp) * sySp.wLast;
                    for (int sy = sySp.i0 + 1; sy < sySp.i1; ++sy) {
                        accY += avgRow1C_4(yPlane + (size_t)sy * sw, sxSp) << 8;
                    }
                    ySample = (int)(((uint64_t)accY * sySp.invW20 + (1u << 23)) >> 24);
                }

                int uSample, vSample;
                if (uvBox) {
                    const BoxSpan& uxSp = swapped ? oyUvSpans[oy] : oxUvSpans[ox];
                    const BoxSpan& uySp = swapped ? oxUvSpans[ox] : oyUvSpans[oy];
                    uint32_t ru, rv;
                    if (uySp.i0 == uySp.i1) {
                        avgRowUV_4(uvPlane + (size_t)uySp.i0 * sw, uxSp, ru, rv);
                        uSample = (int)((ru + 8u) >> 4);
                        vSample = (int)((rv + 8u) >> 4);
                    } else {
                        uint32_t accU = 0, accV = 0;
                        avgRowUV_4(uvPlane + (size_t)uySp.i0 * sw, uxSp, ru, rv);
                        accU += ru * uySp.wFirst; accV += rv * uySp.wFirst;
                        avgRowUV_4(uvPlane + (size_t)uySp.i1 * sw, uxSp, ru, rv);
                        accU += ru * uySp.wLast;  accV += rv * uySp.wLast;
                        for (int uy = uySp.i0 + 1; uy < uySp.i1; ++uy) {
                            avgRowUV_4(uvPlane + (size_t)uy * sw, uxSp, ru, rv);
                            accU += ru << 8; accV += rv << 8;
                        }
                        uSample = (int)(((uint64_t)accU * uySp.invW20 + (1u << 23)) >> 24);
                        vSample = (int)(((uint64_t)accV * uySp.invW20 + (1u << 23)) >> 24);
                    }
                } else {
                    const BilinTap& uxt = swapped ? oyUvTaps[oy] : oxUvTaps[ox];
                    const BilinTap& uyt = swapped ? oxUvTaps[ox] : oyUvTaps[oy];
                    sampleUvFromTaps(uvPlane, sw, uxt, uyt, uSample, vSample);
                }

                int yv = (c.cY * (ySample - 16)) >> 8;
                int u  = uSample - 128;
                int v  = vSample - 128;
                d[0] = clamp8(yv + ((c.cRV * v + 128) >> 8));
                d[1] = clamp8(yv + ((c.cGU * u + c.cGV * v + 128) >> 8));
                d[2] = clamp8(yv + ((c.cBU * u + 128) >> 8));
                d += 3;
            }
        }
        return;
    }

    // Center-aligned bilinear interpolation for 1:1 or upscaling (precomputed taps)
    std::vector<BilinTap> oxYTaps(dw), oyYTaps(dh);
    std::vector<BilinTap> oxUvTaps(dw), oyUvTaps(dh);
    for (int ox = 0; ox < dw; ++ox) {
        double rx = (ox + 0.5) * stepX;
        double mx = mirror ? ((double)rw - rx) : rx;
        double pos;
        int lim;
        if (rot == 0)        { pos = mx; lim = sw; }
        else if (rot == 180) { pos = (double)sw - mx; lim = sw; }
        else if (rot == 90)  { pos = (double)sh - mx; lim = sh; }
        else                 { pos = mx; lim = sh; }
        oxYTaps[ox]  = makeBilinTap(pos - 0.5, lim);
        oxUvTaps[ox] = makeBilinTap(pos * 0.5 - 0.5, lim >> 1);
    }
    for (int oy = 0; oy < dh; ++oy) {
        double ry = (oy + 0.5) * stepY;
        double pos;
        int lim;
        if (rot == 0)        { pos = ry; lim = sh; }
        else if (rot == 180) { pos = (double)sh - ry; lim = sh; }
        else if (rot == 90)  { pos = ry; lim = sw; }
        else                 { pos = (double)sw - ry; lim = sw; }
        oyYTaps[oy]  = makeBilinTap(pos - 0.5, lim);
        oyUvTaps[oy] = makeBilinTap(pos * 0.5 - 0.5, lim >> 1);
    }

    for (int oy = 0; oy < dh; ++oy) {
        uint8_t* d = rgbOut + (size_t)oy * dw * 3;
        for (int ox = 0; ox < dw; ++ox) {
            const BilinTap& xt  = swapped ? oyYTaps[oy] : oxYTaps[ox];
            const BilinTap& yt  = swapped ? oxYTaps[ox] : oyYTaps[oy];
            const uint8_t* r0 = yPlane + (size_t)yt.i0 * sw;
            const uint8_t* r1 = yPlane + (size_t)yt.i1 * sw;
            int yTop = r0[xt.i0] * xt.w0 + r0[xt.i1] * xt.w1;
            int yBot = r1[xt.i0] * xt.w0 + r1[xt.i1] * xt.w1;
            int ySample = (yTop * yt.w0 + yBot * yt.w1 + 32768) >> 16;

            const BilinTap& uxt = swapped ? oyUvTaps[oy] : oxUvTaps[ox];
            const BilinTap& uyt = swapped ? oxUvTaps[ox] : oyUvTaps[oy];
            int uSample, vSample;
            sampleUvFromTaps(uvPlane, sw, uxt, uyt, uSample, vSample);

            int yv = (c.cY * (ySample - 16)) >> 8;
            int u  = uSample - 128;
            int v  = vSample - 128;
            d[0] = clamp8(yv + ((c.cRV * v + 128) >> 8));
            d[1] = clamp8(yv + ((c.cGU * u + c.cGV * v + 128) >> 8));
            d[2] = clamp8(yv + ((c.cBU * u + 128) >> 8));
            d += 3;
        }
    }
}

extern "C" __declspec(dllexport) void cp_transform_nv12(
    const uint8_t* src, int sw, int sh,
    uint8_t* dst, int rotDeg, int mirror)
{
    if (!src || !dst || sw < 2 || sh < 2 || sw > 4096 || sh > 4096) return;
    if ((sw & 1) || (sh & 1)) return;
    int rot = ((rotDeg % 360) + 360) % 360;
    if (rot == 0 && !mirror) {
        memcpy(dst, src, (size_t)sw * sh * 3 / 2);
        return;
    }
    int dw = (rot == 90 || rot == 270) ? sh : sw;
    int dh = (rot == 90 || rot == 270) ? sw : sh;
    const uint8_t* syP  = src;
    const uint8_t* suvP = src + (size_t)sw * sh;
    uint8_t* dyP        = dst;
    uint8_t* duvP       = dst + (size_t)dw * dh;

    // Y plane
    for (int dy = 0; dy < dh; ++dy) {
        uint8_t* drow = dyP + (size_t)dy * dw;
        for (int dx = 0; dx < dw; ++dx) {
            int x1 = mirror ? (dw - 1 - dx) : dx;
            int sx, sy;
            if (rot == 90)       { sx = dy; sy = sh - 1 - x1; }
            else if (rot == 180) { sx = sw - 1 - x1; sy = sh - 1 - dy; }
            else if (rot == 270) { sx = sw - 1 - dy; sy = x1; }
            else                 { sx = x1; sy = dy; }
            drow[dx] = syP[(size_t)sy * sw + sx];
        }
    }
    // UV interleaved plane (half resolution)
    int dw2 = dw >> 1, dh2 = dh >> 1, sw2 = sw >> 1, sh2 = sh >> 1;
    for (int dy = 0; dy < dh2; ++dy) {
        uint8_t* drow = duvP + (size_t)dy * dw;
        for (int dx = 0; dx < dw2; ++dx) {
            int x1 = mirror ? (dw2 - 1 - dx) : dx;
            int sx, sy;
            if (rot == 90)       { sx = dy; sy = sh2 - 1 - x1; }
            else if (rot == 180) { sx = sw2 - 1 - x1; sy = sh2 - 1 - dy; }
            else if (rot == 270) { sx = sw2 - 1 - dy; sy = x1; }
            else                 { sx = x1; sy = dy; }
            size_t si = (size_t)sy * sw + (size_t)(sx << 1);
            drow[dx << 1]       = suvP[si];
            drow[(dx << 1) + 1] = suvP[si + 1];
        }
    }
}

// ============================================================================
// Cross-Integrity Read-Only Shared Memory + Named Event Reader
// ============================================================================

class SharedFrames {
public:
    ~SharedFrames() { close(); }

    bool open() {
        close();
        const size_t total = sizeof(VCamHeader) + kMaxPayload;

        // Open existing mapping read-only; Desktop owns creation and ACLs so
        // untrusted processes can never squat on or inject video into the mapping.
        mapping_ = OpenFileMappingW(FILE_MAP_READ, FALSE, kMmfName);
        if (!mapping_) return false;
        view_ = (const uint8_t*)MapViewOfFile(mapping_, FILE_MAP_READ, 0, 0, total);
        if (!view_) {
            CloseHandle(mapping_);
            mapping_ = nullptr;
            return false;
        }
        frameEvent_ = OpenEventW(SYNCHRONIZE, FALSE, kFrameEventName);
        return true;
    }

    void close() {
        if (frameEvent_) { CloseHandle(frameEvent_); frameEvent_ = nullptr; }
        if (view_)       { UnmapViewOfFile(view_); view_ = nullptr; }
        if (mapping_)    { CloseHandle(mapping_); mapping_ = nullptr; }
    }

    bool valid() const { return view_ != nullptr; }
    HANDLE frameEvent() const { return frameEvent_; }

    /**
     * Tear-free snapshot from shared memory.
     * Enforces even seqlock parity and exact dimension/format validation.
     */
    bool read(std::vector<uint8_t>& out, uint32_t& w, uint32_t& h,
              uint32_t& fmt, uint32_t& fps, uint64_t& seq) {
        if (!view_) return false;

        for (int attempt = 0; attempt < 4; ++attempt) {
            const volatile VCamHeader* hdr = (const volatile VCamHeader*)view_;
            uint64_t seq1 = hdr->seq;
            MemoryBarrier();
            if (seq1 & 1ull) {
                // Writer is currently in the middle of publishing a frame; spin briefly.
                YieldProcessor();
                continue;
            }
            uint32_t magic = hdr->magic;
            uint32_t hw = hdr->width;
            uint32_t hh = hdr->height;
            uint32_t hf = hdr->format;
            uint32_t hfps = hdr->fps;
            uint32_t fsz = hdr->frame_size;

            if (magic != kMagic || hw < 16 || hh < 16 || hw > 4096 || hh > 4096 ||
                (uint64_t)hw * (uint64_t)hh > kMaxPixels || fsz == 0) {
                return false;
            }
            if (hf != kFmtBgr24 && hf != kFmtNv12) return false;
            if (hf == kFmtNv12 && ((hw & 1u) || (hh & 1u))) return false;

            uint64_t need64 = (hf == kFmtNv12)
                ? ((uint64_t)hw * (uint64_t)hh * 3ull / 2ull)
                : ((uint64_t)hw * (uint64_t)hh * 3ull);
            if (need64 == 0 || need64 > kMaxPayload || (uint64_t)fsz < need64) return false;
            size_t need = (size_t)need64;

            out.resize(need);
            memcpy(out.data(), view_ + sizeof(VCamHeader), need);
            MemoryBarrier();
            uint64_t seq2 = hdr->seq;
            if (seq1 == seq2 && (seq2 & 1ull) == 0) {
                w = hw; h = hh; fmt = hf;
                fps = (hfps >= 1 && hfps <= 60) ? hfps : 30;
                seq = seq2;
                return true;
            }
        }
        return false;
    }

private:
    HANDLE         mapping_    = nullptr;
    HANDLE         frameEvent_ = nullptr;
    const uint8_t* view_       = nullptr;
};

// ============================================================================
// DirectShow Filter & Output Pin
// ============================================================================

class VCamFilter;

class VCamPin : public IPin,
                public IAMStreamConfig,
                public IKsPropertySet,
                public IAMDroppedFrames,
                public IQualityControl {
public:
    explicit VCamPin(VCamFilter* f);
    virtual ~VCamPin();

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override;
    STDMETHODIMP_(ULONG) AddRef() override;
    STDMETHODIMP_(ULONG) Release() override;

    // IPin
    STDMETHODIMP Connect(IPin* pReceivePin, const AM_MEDIA_TYPE* pmt) override;
    STDMETHODIMP ReceiveConnection(IPin* pConnector, const AM_MEDIA_TYPE* pmt) override;
    STDMETHODIMP Disconnect() override;
    STDMETHODIMP ConnectedTo(IPin** pPin) override;
    STDMETHODIMP ConnectionMediaType(AM_MEDIA_TYPE* pmt) override;
    STDMETHODIMP QueryPinInfo(PIN_INFO* pInfo) override;
    STDMETHODIMP QueryDirection(PIN_DIRECTION* pPinDir) override;
    STDMETHODIMP QueryId(LPWSTR* Id) override;
    STDMETHODIMP QueryAccept(const AM_MEDIA_TYPE* pmt) override;
    STDMETHODIMP EnumMediaTypes(IEnumMediaTypes** ppEnum) override;
    STDMETHODIMP QueryInternalConnections(IPin** apPin, ULONG* nPin) override;
    STDMETHODIMP EndOfStream() override;
    STDMETHODIMP BeginFlush() override;
    STDMETHODIMP EndFlush() override;
    STDMETHODIMP NewSegment(REFERENCE_TIME tStart, REFERENCE_TIME tStop, double dRate) override;

    // IAMStreamConfig
    STDMETHODIMP SetFormat(AM_MEDIA_TYPE* pmt) override;
    STDMETHODIMP GetFormat(AM_MEDIA_TYPE** ppmt) override;
    STDMETHODIMP GetNumberOfCapabilities(int* piCount, int* piSize) override;
    STDMETHODIMP GetStreamCaps(int iIndex, AM_MEDIA_TYPE** ppmt, BYTE* pSCC) override;

    // IKsPropertySet
    STDMETHODIMP Set(REFGUID, DWORD, LPVOID, DWORD, LPVOID, DWORD) override;
    STDMETHODIMP Get(REFGUID guidPropSet, DWORD dwPropID, LPVOID, DWORD, LPVOID pPropData, DWORD cbPropData, DWORD* pcbReturned) override;
    STDMETHODIMP QuerySupported(REFGUID guidPropSet, DWORD dwPropID, DWORD* pTypeSupport) override;

    // IAMDroppedFrames
    STDMETHODIMP GetNumDropped(long* plDropped) override;
    STDMETHODIMP GetNumNotDropped(long* plNotDropped) override;
    STDMETHODIMP GetDroppedInfo(long lSize, long* plArray, long* plNumCopied) override;
    STDMETHODIMP GetAverageFrameSize(long* plAverageSize) override;

    // IQualityControl
    STDMETHODIMP Notify(IBaseFilter*, Quality) override { return S_OK; }
    STDMETHODIMP SetSink(IQualityControl*) override { return S_OK; }

    HRESULT buildType(AM_MEDIA_TYPE* pmt, int w, int h, int fps, OutPixFmt fmt) const;
    bool copyPreferredType(AM_MEDIA_TYPE* pmt) const;
    void setRunning(bool r, REFERENCE_TIME tStart = 0);
    void updateStartTime(REFERENCE_TIME tStart);
    void detachFilter();
    void startStreaming();
    void stopStreaming();

private:
    static unsigned __stdcall threadProc(void* self);
    void loop();
    HRESULT negotiate(IPin* receive, const AM_MEDIA_TYPE* pmt, AM_MEDIA_TYPE* outMt);

    LONG            ref_        = 1;
    VCamFilter*     filter_     = nullptr;
    IPin*           connected_  = nullptr;
    IMemInputPin*   memIn_      = nullptr;
    IMemAllocator*  alloc_      = nullptr;
    AM_MEDIA_TYPE   mt_{};
    bool            haveMt_     = false;
    bool            running_    = false;
    REFERENCE_TIME  tStart_     = 0;
    HANDLE          stopEvent_  = nullptr;
    HANDLE          thread_     = nullptr;
    SharedFrames    frames_;
    int             width_      = 1280;
    int             height_     = 720;
    int             fps_        = 60;
    OutPixFmt       outFmt_     = OUT_NV12;
    bool            topDownRgb_ = false;
    long            frameCount_ = 0;
    CRITICAL_SECTION lock_{};
};

class VCamFilter : public IBaseFilter, public IAMFilterMiscFlags {
public:
    VCamFilter();
    ~VCamFilter();
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override;
    STDMETHODIMP_(ULONG) AddRef() override;
    STDMETHODIMP_(ULONG) Release() override;
    STDMETHODIMP GetClassID(CLSID* pClassID) override;
    STDMETHODIMP Stop() override;
    STDMETHODIMP Pause() override;
    STDMETHODIMP Run(REFERENCE_TIME tStart) override;
    STDMETHODIMP GetState(DWORD dwMilliSecsTimeout, FILTER_STATE* State) override;
    STDMETHODIMP SetSyncSource(IReferenceClock* pClock) override;
    STDMETHODIMP GetSyncSource(IReferenceClock** pClock) override;
    STDMETHODIMP EnumPins(IEnumPins** ppEnum) override;
    STDMETHODIMP FindPin(LPCWSTR Id, IPin** ppPin) override;
    STDMETHODIMP QueryFilterInfo(FILTER_INFO* pInfo) override;
    STDMETHODIMP JoinFilterGraph(IFilterGraph* pGraph, LPCWSTR pName) override;
    STDMETHODIMP QueryVendorInfo(LPWSTR* pVendorInfo) override;

    ULONG STDMETHODCALLTYPE GetMiscFlags() override {
        return AM_FILTER_MISC_FLAGS_IS_SOURCE;
    }

    VCamPin* pin() { return pin_; }
    IReferenceClock* getClockRef() {
        EnterCriticalSection(&lock_);
        IReferenceClock* c = clock_;
        if (c) c->AddRef();
        LeaveCriticalSection(&lock_);
        return c;
    }

private:
    LONG             ref_   = 1;
    FILTER_STATE     state_ = State_Stopped;
    IReferenceClock* clock_ = nullptr;
    IFilterGraph*    graph_ = nullptr;
    std::wstring     name_  = kFriendlyName;
    VCamPin*         pin_   = nullptr;
    CRITICAL_SECTION lock_{};
};

// Supported resolution presets (landscape + portrait, each supports 1..60 fps)
static const struct ResolutionPreset {
    int w, h, fps;
} kPresets[] = {
    {1920, 1080, 60},
    {1600, 1200, 60},
    {1280, 720,  60},
    {640,  480,  60},
    {1080, 1920, 60},
    {720,  1280, 60},
};
static const int kNumPresets = (int)(sizeof(kPresets) / sizeof(kPresets[0]));
static const int kTotalTypes = kNumPresets * (int)OUT_COUNT;

class TypeEnum : public IEnumMediaTypes {
public:
    TypeEnum(VCamPin* pin, int pos = 0) : pin_(pin), pos_(pos) { pin_->AddRef(); LockModule(); }
    ~TypeEnum() { pin_->Release(); UnlockModule(); }
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_IEnumMediaTypes) { *ppv = this; AddRef(); return S_OK; }
        *ppv = nullptr; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return (ULONG)InterlockedIncrement(&ref_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&ref_);
        if (r == 0) delete this;
        return (ULONG)r;
    }
    STDMETHODIMP Next(ULONG c, AM_MEDIA_TYPE** pp, ULONG* fetched) override {
        if (!pp) return E_POINTER;
        ULONG n = 0;
        const int total = kTotalTypes + 1;
        while (n < c && pos_ < total) {
            pp[n] = (AM_MEDIA_TYPE*)CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE));
            if (!pp[n]) break;
            if (pos_ == 0 && pin_->copyPreferredType(pp[n])) {
                pos_++; n++;
                continue;
            }
            int idx = (pos_ == 0) ? 0 : (pos_ - 1);
            if (idx >= kTotalTypes) {
                CoTaskMemFree(pp[n]);
                pp[n] = nullptr;
                break;
            }
            int presetIdx = idx / (int)OUT_COUNT;
            OutPixFmt fmt = (OutPixFmt)(idx % (int)OUT_COUNT);
            if (FAILED(pin_->buildType(pp[n], kPresets[presetIdx].w, kPresets[presetIdx].h, kPresets[presetIdx].fps, fmt))) {
                CoTaskMemFree(pp[n]);
                pp[n] = nullptr;
                break;
            }
            pos_++; n++;
        }
        if (fetched) *fetched = n;
        return n == c ? S_OK : S_FALSE;
    }
    STDMETHODIMP Skip(ULONG n) override { pos_ += (int)n; return S_OK; }
    STDMETHODIMP Reset() override { pos_ = 0; return S_OK; }
    STDMETHODIMP Clone(IEnumMediaTypes** pp) override {
        if (!pp) return E_POINTER;
        *pp = new TypeEnum(pin_, pos_);
        return S_OK;
    }
private:
    LONG     ref_ = 1;
    VCamPin* pin_;
    int      pos_;
};

class PinEnum : public IEnumPins {
public:
    explicit PinEnum(VCamPin* pin) : pin_(pin) { pin_->AddRef(); LockModule(); }
    ~PinEnum() { pin_->Release(); UnlockModule(); }
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_IEnumPins) { *ppv = this; AddRef(); return S_OK; }
        *ppv = nullptr; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return (ULONG)InterlockedIncrement(&ref_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&ref_);
        if (r == 0) delete this;
        return (ULONG)r;
    }
    STDMETHODIMP Next(ULONG c, IPin** pp, ULONG* fetched) override {
        if (!pp) return E_POINTER;
        if (pos_ == 0 && c > 0) {
            pp[0] = pin_; pin_->AddRef(); pos_ = 1;
            if (fetched) *fetched = 1;
            return c == 1 ? S_OK : S_FALSE;
        }
        if (fetched) *fetched = 0;
        return S_FALSE;
    }
    STDMETHODIMP Skip(ULONG n) override { pos_ += (int)n; return S_OK; }
    STDMETHODIMP Reset() override { pos_ = 0; return S_OK; }
    STDMETHODIMP Clone(IEnumPins** pp) override {
        if (!pp) return E_POINTER; *pp = new PinEnum(pin_); return S_OK;
    }
private:
    LONG     ref_ = 1;
    VCamPin* pin_;
    int      pos_ = 0;
};

VCamPin::VCamPin(VCamFilter* filter) : filter_(filter) {
    LockModule();
    InitializeCriticalSection(&lock_);
    stopEvent_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    // Do NOT open/create shared memory here (runs during device enumeration!)
    // Default to 1920x1080@60 NV12 so OBS "Device Default" gets 1080p60 NV12 out of the box!
    width_ = 1920; height_ = 1080; fps_ = 60; outFmt_ = OUT_NV12;
    buildType(&mt_, width_, height_, fps_, outFmt_);
    haveMt_ = true;
}

VCamPin::~VCamPin() {
    stopStreaming();
    Disconnect();
    if (haveMt_) freeMedia(&mt_);
    if (stopEvent_) CloseHandle(stopEvent_);
    frames_.close();
    DeleteCriticalSection(&lock_);
    UnlockModule();
}

STDMETHODIMP VCamPin::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_POINTER;
    if (riid == IID_IUnknown || riid == IID_IPin)             *ppv = static_cast<IPin*>(this);
    else if (riid == IID_IAMStreamConfig)                     *ppv = static_cast<IAMStreamConfig*>(this);
    else if (riid == IID_IKsPropertySet)                      *ppv = static_cast<IKsPropertySet*>(this);
    else if (riid == IID_IAMDroppedFrames_Local)              *ppv = static_cast<IAMDroppedFrames*>(this);
    else if (riid == IID_IQualityControl_Local)               *ppv = static_cast<IQualityControl*>(this);
    else { *ppv = nullptr; return E_NOINTERFACE; }
    AddRef();
    return S_OK;
}
STDMETHODIMP_(ULONG) VCamPin::AddRef() { return (ULONG)InterlockedIncrement(&ref_); }
STDMETHODIMP_(ULONG) VCamPin::Release() {
    LONG r = InterlockedDecrement(&ref_);
    if (r == 0) delete this;
    return (ULONG)r;
}

HRESULT VCamPin::buildType(AM_MEDIA_TYPE* pmt, int w, int h, int fps, OutPixFmt fmt) const {
    memset(pmt, 0, sizeof(*pmt));
    pmt->majortype         = MEDIATYPE_Video;
    pmt->bFixedSizeSamples = TRUE;
    pmt->bTemporalCompression = FALSE;
    pmt->formattype        = FORMAT_VideoInfo;

    VIDEOINFOHEADER* vih = (VIDEOINFOHEADER*)CoTaskMemAlloc(sizeof(VIDEOINFOHEADER));
    if (!vih) return E_OUTOFMEMORY;
    memset(vih, 0, sizeof(*vih));
    vih->rcSource.right  = w;
    vih->rcSource.bottom = h;
    vih->rcTarget.right  = w;
    vih->rcTarget.bottom = h;
    vih->AvgTimePerFrame = fps > 0 ? (10000000LL / fps) : 166666;
    vih->bmiHeader.biSize   = sizeof(BITMAPINFOHEADER);
    vih->bmiHeader.biWidth  = w;
    vih->bmiHeader.biHeight = h;  // Positive for YUV (top-down) and standard DIB RGB (bottom-up)
    vih->bmiHeader.biPlanes = 1;

    size_t imgSize = 0;
    switch (fmt) {
        case OUT_NV12:
            pmt->subtype = MEDIASUBTYPE_NV12;
            imgSize = (size_t)w * h * 3 / 2;
            vih->bmiHeader.biBitCount    = 12;
            vih->bmiHeader.biCompression = MAKEFOURCC('N', 'V', '1', '2');
            break;
        case OUT_YUY2:
            pmt->subtype = MEDIASUBTYPE_YUY2;
            imgSize = (size_t)w * h * 2;
            vih->bmiHeader.biBitCount    = 16;
            vih->bmiHeader.biCompression = MAKEFOURCC('Y', 'U', 'Y', '2');
            break;
        case OUT_RGB32:
            pmt->subtype = MEDIASUBTYPE_RGB32;
            imgSize = (size_t)w * h * 4;
            vih->bmiHeader.biBitCount    = 32;
            vih->bmiHeader.biCompression = BI_RGB;
            break;
        default: // OUT_RGB24
            pmt->subtype = MEDIASUBTYPE_RGB24;
            imgSize = (size_t)w * h * 3;
            vih->bmiHeader.biBitCount    = 24;
            vih->bmiHeader.biCompression = BI_RGB;
            break;
    }
    vih->bmiHeader.biSizeImage = (DWORD)imgSize;
    vih->dwBitRate = (DWORD)std::min<uint64_t>((uint64_t)imgSize * 8ull * (uint64_t)(fps > 0 ? fps : 30), 0xFFFFFFFFull);
    pmt->lSampleSize = (long)imgSize;
    pmt->pbFormat    = (BYTE*)vih;
    pmt->cbFormat    = sizeof(VIDEOINFOHEADER);
    return S_OK;
}

HRESULT VCamPin::negotiate(IPin* receive, const AM_MEDIA_TYPE* pmt, AM_MEDIA_TYPE* outMt) {
    if (pmt && isSupportedVideo(pmt)) {
        if (receive->QueryAccept(pmt) == S_OK) {
            return copyMedia(outMt, pmt) ? S_OK : E_OUTOFMEMORY;
        }
    }
    // 1. Try current configured format first (honors IAMStreamConfig::SetFormat!)
    if (haveMt_ && isSupportedVideo(&mt_) && receive->QueryAccept(&mt_) == S_OK) {
        return copyMedia(outMt, &mt_) ? S_OK : E_OUTOFMEMORY;
    }
    // 2. Try current resolution across all supported pixel formats
    for (int f = 0; f < (int)OUT_COUNT; ++f) {
        AM_MEDIA_TYPE tmp{};
        if (SUCCEEDED(buildType(&tmp, width_, height_, fps_, (OutPixFmt)f))) {
            if (receive->QueryAccept(&tmp) == S_OK) {
                *outMt = tmp;
                return S_OK;
            }
            freeMedia(&tmp);
        }
    }
    // 3. Try all presets
    for (int i = 0; i < kTotalTypes; ++i) {
        AM_MEDIA_TYPE cand{};
        int pIdx = i / (int)OUT_COUNT;
        OutPixFmt fIdx = (OutPixFmt)(i % (int)OUT_COUNT);
        if (SUCCEEDED(buildType(&cand, kPresets[pIdx].w, kPresets[pIdx].h, kPresets[pIdx].fps, fIdx))) {
            if (receive->QueryAccept(&cand) == S_OK) {
                *outMt = cand;
                return S_OK;
            }
            freeMedia(&cand);
        }
    }
    // 4. Ask downstream pin for its preferred media types
    IEnumMediaTypes* en = nullptr;
    if (SUCCEEDED(receive->EnumMediaTypes(&en)) && en) {
        AM_MEDIA_TYPE* p = nullptr;
        ULONG fetched = 0;
        en->Reset();
        while (en->Next(1, &p, &fetched) == S_OK && p) {
            if (isSupportedVideo(p) && receive->QueryAccept(p) == S_OK) {
                *outMt = *p;
                CoTaskMemFree(p);
                en->Release();
                return S_OK;
            }
            freeMedia(p);
            CoTaskMemFree(p);
        }
        en->Release();
    }
    return VFW_E_NO_ACCEPTABLE_TYPES;
}

STDMETHODIMP VCamPin::Connect(IPin* pReceivePin, const AM_MEDIA_TYPE* pmt) {
    if (!pReceivePin) return E_POINTER;
    EnterCriticalSection(&lock_);
    if (connected_) {
        LeaveCriticalSection(&lock_);
        return VFW_E_ALREADY_CONNECTED;
    }

    AM_MEDIA_TYPE chosen{};
    HRESULT hr = negotiate(pReceivePin, pmt, &chosen);
    if (FAILED(hr)) {
        LeaveCriticalSection(&lock_);
        return hr;
    }

    // Parse chosen dimensions & format BEFORE sizing the allocator!
    int newW = width_, newH = height_, newFps = fps_;
    OutPixFmt newFmt = outFmt_;
    bool newTopRgb = false;
    long sampleBytes = 0;
    if (!extractVideoInfo(&chosen, newW, newH, newFps, newFmt, newTopRgb, sampleBytes)) {
        freeMedia(&chosen);
        LeaveCriticalSection(&lock_);
        return VFW_E_TYPE_NOT_ACCEPTED;
    }

    hr = pReceivePin->ReceiveConnection(this, &chosen);
    if (FAILED(hr)) {
        freeMedia(&chosen);
        LeaveCriticalSection(&lock_);
        return hr;
    }

    IMemInputPin* mem = nullptr;
    hr = pReceivePin->QueryInterface(IID_IMemInputPin, (void**)&mem);
    if (FAILED(hr) || !mem) {
        pReceivePin->Disconnect();
        freeMedia(&chosen);
        LeaveCriticalSection(&lock_);
        return hr;
    }

    IMemAllocator* alloc = nullptr;
    hr = mem->GetAllocator(&alloc);
    if (FAILED(hr) || !alloc) {
        hr = CoCreateInstance(CLSID_MemoryAllocator, nullptr, CLSCTX_INPROC_SERVER,
                              IID_IMemAllocator, (void**)&alloc);
    }
    if (!alloc) {
        mem->Release();
        pReceivePin->Disconnect();
        freeMedia(&chosen);
        LeaveCriticalSection(&lock_);
        return E_OUTOFMEMORY;
    }

    ALLOCATOR_PROPERTIES req{}, act{};
    mem->GetAllocatorRequirements(&req);
    if (req.cBuffers < 2) req.cBuffers = 3;
    long needBuf = std::max<long>(sampleBytes, (long)((size_t)newW * newH * 4)) + 4096;
    if (req.cbBuffer < needBuf) req.cbBuffer = needBuf;
    if (req.cbAlign < 1) req.cbAlign = 1;
    alloc->SetProperties(&req, &act);
    hr = mem->NotifyAllocator(alloc, FALSE);
    if (FAILED(hr)) {
        alloc->Release();
        mem->Release();
        pReceivePin->Disconnect();
        freeMedia(&chosen);
        LeaveCriticalSection(&lock_);
        return hr;
    }
    alloc->Commit();

    freeMedia(&mt_);
    mt_         = chosen;
    haveMt_     = true;
    width_      = newW;
    height_     = newH;
    fps_        = newFps;
    outFmt_     = newFmt;
    topDownRgb_ = newTopRgb;

    memIn_      = mem;
    alloc_      = alloc;
    connected_  = pReceivePin;
    connected_->AddRef();
    frameCount_ = 0;
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::ReceiveConnection(IPin*, const AM_MEDIA_TYPE*) {
    return E_UNEXPECTED;
}

STDMETHODIMP VCamPin::Disconnect() {
    EnterCriticalSection(&lock_);
    stopStreaming();
    if (alloc_)     { alloc_->Decommit(); alloc_->Release(); alloc_ = nullptr; }
    if (memIn_)     { memIn_->Release(); memIn_ = nullptr; }
    if (connected_) { connected_->Release(); connected_ = nullptr; }
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::ConnectedTo(IPin** pPin) {
    if (!pPin) return E_POINTER;
    EnterCriticalSection(&lock_);
    if (!connected_) { *pPin = nullptr; LeaveCriticalSection(&lock_); return VFW_E_NOT_CONNECTED; }
    connected_->AddRef();
    *pPin = connected_;
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::ConnectionMediaType(AM_MEDIA_TYPE* pmt) {
    if (!pmt) return E_POINTER;
    EnterCriticalSection(&lock_);
    if (!connected_ || !haveMt_) {
        LeaveCriticalSection(&lock_);
        return VFW_E_NOT_CONNECTED;
    }
    bool ok = copyMedia(pmt, &mt_);
    LeaveCriticalSection(&lock_);
    return ok ? S_OK : E_OUTOFMEMORY;
}

STDMETHODIMP VCamPin::QueryPinInfo(PIN_INFO* pInfo) {
    if (!pInfo) return E_POINTER;
    EnterCriticalSection(&lock_);
    VCamFilter* f = filter_;
    if (f) f->AddRef();
    LeaveCriticalSection(&lock_);
    pInfo->pFilter = f;
    pInfo->dir = PINDIR_OUTPUT;
    lstrcpynW(pInfo->achName, kPinName, 32);
    return S_OK;
}
STDMETHODIMP VCamPin::QueryDirection(PIN_DIRECTION* d) { if (!d) return E_POINTER; *d = PINDIR_OUTPUT; return S_OK; }
STDMETHODIMP VCamPin::QueryId(LPWSTR* Id) {
    if (!Id) return E_POINTER;
    *Id = (LPWSTR)CoTaskMemAlloc(16 * sizeof(WCHAR));
    if (!*Id) return E_OUTOFMEMORY;
    wcscpy(*Id, L"Capture");
    return S_OK;
}
STDMETHODIMP VCamPin::QueryAccept(const AM_MEDIA_TYPE* pmt) { return isSupportedVideo(pmt) ? S_OK : S_FALSE; }
STDMETHODIMP VCamPin::EnumMediaTypes(IEnumMediaTypes** ppEnum) {
    if (!ppEnum) return E_POINTER; *ppEnum = new TypeEnum(this); return S_OK;
}
STDMETHODIMP VCamPin::QueryInternalConnections(IPin**, ULONG*) { return E_NOTIMPL; }
STDMETHODIMP VCamPin::EndOfStream() { return S_OK; }
STDMETHODIMP VCamPin::BeginFlush()  { return S_OK; }
STDMETHODIMP VCamPin::EndFlush()    { return S_OK; }
STDMETHODIMP VCamPin::NewSegment(REFERENCE_TIME, REFERENCE_TIME, double) { return S_OK; }

STDMETHODIMP VCamPin::SetFormat(AM_MEDIA_TYPE* pmt) {
    if (!pmt) return E_POINTER;
    int newW, newH, newFps; OutPixFmt newFmt; bool newTopRgb; long sz;
    if (!extractVideoInfo(pmt, newW, newH, newFps, newFmt, newTopRgb, sz)) {
        return VFW_E_INVALIDMEDIATYPE;
    }
    EnterCriticalSection(&lock_);
    if (connected_) {
        // DirectShow spec: SetFormat fails while connected if changing format
        LeaveCriticalSection(&lock_);
        return VFW_E_ALREADY_CONNECTED;
    }
    freeMedia(&mt_);
    if (!copyMedia(&mt_, pmt)) {
        haveMt_ = false;
        LeaveCriticalSection(&lock_);
        return E_OUTOFMEMORY;
    }
    haveMt_     = true;
    width_      = newW;
    height_     = newH;
    fps_        = newFps;
    outFmt_     = newFmt;
    topDownRgb_ = newTopRgb;
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::GetFormat(AM_MEDIA_TYPE** ppmt) {
    if (!ppmt) return E_POINTER;
    *ppmt = (AM_MEDIA_TYPE*)CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE));
    if (!*ppmt) return E_OUTOFMEMORY;
    EnterCriticalSection(&lock_);
    HRESULT hr = haveMt_ ? (copyMedia(*ppmt, &mt_) ? S_OK : E_OUTOFMEMORY)
                         : buildType(*ppmt, width_, height_, fps_, outFmt_);
    LeaveCriticalSection(&lock_);
    if (FAILED(hr)) { CoTaskMemFree(*ppmt); *ppmt = nullptr; }
    return hr;
}

STDMETHODIMP VCamPin::GetNumberOfCapabilities(int* piCount, int* piSize) {
    if (!piCount || !piSize) return E_POINTER;
    *piCount = kTotalTypes;
    *piSize  = sizeof(VIDEO_STREAM_CONFIG_CAPS);
    return S_OK;
}

STDMETHODIMP VCamPin::GetStreamCaps(int iIndex, AM_MEDIA_TYPE** ppmt, BYTE* pSCC) {
    if (!ppmt || !pSCC) return E_POINTER;
    if (iIndex < 0 || iIndex >= kTotalTypes) return S_FALSE;
    int pIdx = iIndex / (int)OUT_COUNT;
    OutPixFmt fIdx = (OutPixFmt)(iIndex % (int)OUT_COUNT);
    *ppmt = (AM_MEDIA_TYPE*)CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE));
    if (!*ppmt) return E_OUTOFMEMORY;
    HRESULT hr = buildType(*ppmt, kPresets[pIdx].w, kPresets[pIdx].h, kPresets[pIdx].fps, fIdx);
    if (FAILED(hr)) { CoTaskMemFree(*ppmt); *ppmt = nullptr; return hr; }

    VIDEO_STREAM_CONFIG_CAPS* caps = (VIDEO_STREAM_CONFIG_CAPS*)pSCC;
    memset(caps, 0, sizeof(*caps));
    caps->guid                = FORMAT_VideoInfo;
    caps->VideoStandard       = AnalogVideo_None;
    caps->InputSize.cx        = kPresets[pIdx].w;
    caps->InputSize.cy        = kPresets[pIdx].h;
    caps->MinCroppingSize     = caps->InputSize;
    caps->MaxCroppingSize     = caps->InputSize;
    caps->CropGranularityX    = 1;
    caps->CropGranularityY    = 1;
    caps->CropAlignX          = 1;
    caps->CropAlignY          = 1;
    caps->MinOutputSize       = caps->InputSize;
    caps->MaxOutputSize       = caps->InputSize;
    caps->OutputGranularityX  = 1;
    caps->OutputGranularityY  = 1;
    caps->StretchTapsX        = 0;
    caps->StretchTapsY        = 0;
    caps->ShrinkTapsX         = 0;
    caps->ShrinkTapsY         = 0;
    caps->MinFrameInterval    = 166666;    // 60 fps
    caps->MaxFrameInterval    = 10000000;  // 1 fps
    long sampleBytes = (*ppmt)->lSampleSize;
    caps->MinBitsPerSecond    = sampleBytes * 8;
    caps->MaxBitsPerSecond    = (LONG)std::min<uint64_t>((uint64_t)sampleBytes * 8ull * 60ull, 0x7FFFFFFFull);
    return S_OK;
}

STDMETHODIMP VCamPin::Set(REFGUID, DWORD, LPVOID, DWORD, LPVOID, DWORD) { return E_NOTIMPL; }
STDMETHODIMP VCamPin::Get(REFGUID guidPropSet, DWORD id, LPVOID, DWORD, LPVOID pOut, DWORD cb, DWORD* pcb) {
    if (guidPropSet == AMPROPSETID_Pin && id == AMPROPERTY_PIN_CATEGORY) {
        if (pcb) *pcb = sizeof(GUID);
        if (!pOut || cb < sizeof(GUID)) return HRESULT_FROM_WIN32(ERROR_INSUFFICIENT_BUFFER);
        *(GUID*)pOut = PIN_CATEGORY_CAPTURE;
        return S_OK;
    }
    return E_PROP_SET_UNSUPPORTED;
}
STDMETHODIMP VCamPin::QuerySupported(REFGUID guidPropSet, DWORD id, DWORD* support) {
    if (guidPropSet == AMPROPSETID_Pin && id == AMPROPERTY_PIN_CATEGORY) {
        if (support) *support = KSPROPERTY_SUPPORT_GET;
        return S_OK;
    }
    return E_PROP_SET_UNSUPPORTED;
}

STDMETHODIMP VCamPin::GetNumDropped(long* plDropped) {
    if (!plDropped) return E_POINTER; *plDropped = 0; return S_OK;
}
STDMETHODIMP VCamPin::GetNumNotDropped(long* plNotDropped) {
    if (!plNotDropped) return E_POINTER; *plNotDropped = frameCount_; return S_OK;
}
STDMETHODIMP VCamPin::GetDroppedInfo(long, long*, long* plNumCopied) {
    if (plNumCopied) *plNumCopied = 0; return S_OK;
}
STDMETHODIMP VCamPin::GetAverageFrameSize(long* plAverageSize) {
    if (!plAverageSize) return E_POINTER;
    EnterCriticalSection(&lock_);
    size_t sz = (outFmt_ == OUT_NV12) ? ((size_t)width_ * height_ * 3 / 2)
              : (outFmt_ == OUT_YUY2) ? ((size_t)width_ * height_ * 2)
              : (outFmt_ == OUT_RGB32)? ((size_t)width_ * height_ * 4)
                                      : ((size_t)width_ * height_ * 3);
    LeaveCriticalSection(&lock_);
    *plAverageSize = (long)sz;
    return S_OK;
}

bool VCamPin::copyPreferredType(AM_MEDIA_TYPE* pmt) const {
    EnterCriticalSection(const_cast<CRITICAL_SECTION*>(&lock_));
    bool ok = haveMt_ && copyMedia(pmt, &mt_);
    LeaveCriticalSection(const_cast<CRITICAL_SECTION*>(&lock_));
    return ok;
}

void VCamPin::updateStartTime(REFERENCE_TIME tStart) {
    EnterCriticalSection(&lock_);
    tStart_ = tStart;
    LeaveCriticalSection(&lock_);
}

void VCamPin::detachFilter() {
    EnterCriticalSection(&lock_);
    filter_ = nullptr;
    LeaveCriticalSection(&lock_);
}

void VCamPin::setRunning(bool r, REFERENCE_TIME tStart) {
    if (r) {
        EnterCriticalSection(&lock_);
        tStart_ = tStart;
        if (alloc_) alloc_->Commit();
        running_ = true;
        LeaveCriticalSection(&lock_);
        startStreaming();
    } else {
        EnterCriticalSection(&lock_);
        running_ = false;
        LeaveCriticalSection(&lock_);
        stopStreaming();
    }
}

void VCamPin::startStreaming() {
    if (thread_) return;
    ResetEvent(stopEvent_);
    thread_ = (HANDLE)_beginthreadex(nullptr, 0, threadProc, this, 0, nullptr);
}

void VCamPin::stopStreaming() {
    if (!thread_) return;
    SetEvent(stopEvent_);
    WaitForSingleObject(thread_, 2500);
    CloseHandle(thread_);
    thread_ = nullptr;
}

unsigned __stdcall VCamPin::threadProc(void* self) {
    ((VCamPin*)self)->loop();
    return 0;
}

void VCamPin::loop() {
    // 1ms Windows multimedia timer resolution so 60fps pacing is rock-solid (not 15.6ms quantized!)
    timeBeginPeriod(1);

    if (!frames_.valid()) frames_.open();

    // Reusable buffers — zero per-frame heap allocations!
    std::vector<uint8_t> rawBuf;
    std::vector<uint8_t> scaledBuf;
    std::vector<uint8_t> placeholderBuf;
    int placeholderW = 0, placeholderH = 0;

    LARGE_INTEGER qpcFreq{}, qpcStart{}, qpcNext{};
    QueryPerformanceFrequency(&qpcFreq);
    QueryPerformanceCounter(&qpcStart);
    qpcNext = qpcStart;

    uint64_t lastDeliveredSeq = 0;
    REFERENCE_TIME lastTs = 0;

    while (WaitForSingleObject(stopEvent_, 0) != WAIT_OBJECT_0) {
        IPin*          peer  = nullptr;
        IMemInputPin*  mem   = nullptr;
        IMemAllocator* alloc = nullptr;
        int            ow = 1920, oh = 1080, targetFps = 60;
        OutPixFmt      ofmt = OUT_NV12;
        bool           topRgb = false;
        REFERENCE_TIME tStart = 0;

        EnterCriticalSection(&lock_);
        if (connected_) { peer = connected_; peer->AddRef(); }
        if (memIn_)     { mem = memIn_;      mem->AddRef();  }
        if (alloc_)     { alloc = alloc_;    alloc->AddRef();}
        ow = width_; oh = height_; targetFps = fps_;
        ofmt = outFmt_; topRgb = topDownRgb_; tStart = tStart_;
        LeaveCriticalSection(&lock_);

        if (!peer || !mem || !alloc) {
            if (peer)  peer->Release();
            if (mem)   mem->Release();
            if (alloc) alloc->Release();
            WaitForSingleObject(stopEvent_, 10);
            continue;
        }

        if (!frames_.valid()) frames_.open();

        uint32_t sw = 0, sh = 0, sfmt = kFmtNv12, sfps = 60;
        uint64_t seq = 0;
        bool hasLive = frames_.read(rawBuf, sw, sh, sfmt, sfps, seq);

        const uint8_t* srcPtr = nullptr;
        uint32_t srcFmt = kFmtNv12;
        if (hasLive) {
            lastDeliveredSeq = seq;
            if ((int)sw == ow && (int)sh == oh) {
                srcPtr = rawBuf.data();
                srcFmt = sfmt;
            } else if (sfmt == kFmtNv12) {
                scaledBuf.resize((size_t)ow * oh * 3 / 2);
                scaleNv12Fit(rawBuf.data(), (int)sw, (int)sh, scaledBuf.data(), ow, oh);
                srcPtr = scaledBuf.data();
                srcFmt = kFmtNv12;
            } else {
                scaledBuf.resize((size_t)ow * oh * 3);
                scaleBgr24Fit(rawBuf.data(), (int)sw, (int)sh, scaledBuf.data(), ow, oh);
                srcPtr = scaledBuf.data();
                srcFmt = kFmtBgr24;
            }
        } else {
            if (placeholderW != ow || placeholderH != oh || placeholderBuf.empty()) {
                fillPlaceholderNv12(placeholderBuf, ow, oh);
                placeholderW = ow; placeholderH = oh;
            }
            srcPtr = placeholderBuf.data();
            srcFmt = kFmtNv12;
        }

        IMediaSample* sample = nullptr;
        HRESULT hrBuf = alloc->GetBuffer(&sample, nullptr, nullptr, 0);
        if (hrBuf == VFW_E_NOT_COMMITTED) {
            alloc->Commit();
            hrBuf = alloc->GetBuffer(&sample, nullptr, nullptr, 0);
        }

        if (SUCCEEDED(hrBuf) && sample) {
            BYTE* dst = nullptr;
            if (SUCCEEDED(sample->GetPointer(&dst)) && dst) {
                long need = (ofmt == OUT_NV12)  ? (long)((size_t)ow * oh * 3 / 2)
                          : (ofmt == OUT_YUY2)  ? (long)((size_t)ow * oh * 2)
                          : (ofmt == OUT_RGB32) ? (long)((size_t)ow * oh * 4)
                                                : (long)((size_t)ow * oh * 3);
                if (sample->GetSize() >= need) {
                    if (srcFmt == kFmtNv12) {
                        if (ofmt == OUT_NV12) {
                            // ZERO-CONVERSION FAST PATH: single memcpy!
                            memcpy(dst, srcPtr, (size_t)need);
                        } else if (ofmt == OUT_YUY2) {
                            nv12ToYuy2(srcPtr, dst, ow, oh);
                        } else if (ofmt == OUT_RGB32) {
                            nv12ToRgb32(srcPtr, dst, ow, oh, !topRgb);
                        } else {
                            nv12ToRgb24(srcPtr, dst, ow, oh, !topRgb);
                        }
                    } else {
                        if (ofmt == OUT_NV12) {
                            bgr24ToNv12(srcPtr, dst, ow, oh);
                        } else if (ofmt == OUT_YUY2) {
                            bgr24ToYuy2(srcPtr, dst, ow, oh);
                        } else if (ofmt == OUT_RGB32) {
                            bgr24ToRgb32(srcPtr, dst, ow, oh, !topRgb);
                        } else {
                            bgr24ToRgb24(srcPtr, dst, ow, oh, !topRgb);
                        }
                    }
                    sample->SetActualDataLength(need);

                    // Graph-clock synchronized timestamps (prevents OBS/FFmpeg drift!)
                    REFERENCE_TIME step = 10000000LL / (targetFps > 0 ? targetFps : 60);
                    REFERENCE_TIME ts = lastTs;
                    EnterCriticalSection(&lock_);
                    VCamFilter* fRef = filter_;
                    if (fRef) fRef->AddRef();
                    LeaveCriticalSection(&lock_);
                    IReferenceClock* clk = fRef ? fRef->getClockRef() : nullptr;
                    if (fRef) fRef->Release();
                    if (clk) {
                        REFERENCE_TIME now = 0;
                        if (SUCCEEDED(clk->GetTime(&now))) {
                            REFERENCE_TIME rel = (now > tStart) ? (now - tStart) : 0;
                            ts = (rel > lastTs) ? rel : (lastTs + 1000);
                        }
                        clk->Release();
                    } else {
                        LARGE_INTEGER nowQpc{};
                        QueryPerformanceCounter(&nowQpc);
                        REFERENCE_TIME rel = (REFERENCE_TIME)(((nowQpc.QuadPart - qpcStart.QuadPart) * 10000000LL) / qpcFreq.QuadPart);
                        ts = (rel > lastTs) ? rel : (lastTs + 1000);
                    }
                    REFERENCE_TIME te = ts + step;
                    sample->SetTime(&ts, &te);
                    sample->SetSyncPoint(TRUE);
                    sample->SetDiscontinuity(frameCount_ == 0 ? TRUE : FALSE);
                    mem->Receive(sample);
                    lastTs = ts;
                    InterlockedIncrement(&frameCount_);
                }
            }
            sample->Release();
        }

        peer->Release();
        mem->Release();
        alloc->Release();

        // Ultra-low-latency hybrid wait:
        // Wake IMMEDIATELY (< 0.2ms!) when Desktop signals a brand-new frame via kFrameEventName,
        // OR wake on exact QPC frame deadline (16.67ms @ 60fps) to maintain steady cadence!
        int paceFps = (targetFps > 0 ? targetFps : 60);
        int64_t periodTicks = qpcFreq.QuadPart / paceFps;
        LARGE_INTEGER nowQpc{};
        QueryPerformanceCounter(&nowQpc);
        qpcNext.QuadPart += periodTicks;
        if (qpcNext.QuadPart < nowQpc.QuadPart) {
            qpcNext.QuadPart = nowQpc.QuadPart + periodTicks;
        }
        int64_t remMs = ((qpcNext.QuadPart - nowQpc.QuadPart) * 1000LL) / qpcFreq.QuadPart;
        DWORD waitMs = (remMs > 0) ? (DWORD)std::min<int64_t>(remMs, 50) : 1;

        HANDLE ev = frames_.frameEvent();
        if (ev) {
            HANDLE handles[2] = { stopEvent_, ev };
            DWORD wr = WaitForMultipleObjects(2, handles, FALSE, waitMs);
            if (wr == WAIT_OBJECT_0) break;
            if (wr == WAIT_OBJECT_0 + 1) {
                // Fresh frame arrived! Reset next deadline relative to now so we don't double-push
                QueryPerformanceCounter(&qpcNext);
            }
        } else {
            if (WaitForSingleObject(stopEvent_, waitMs) == WAIT_OBJECT_0) break;
        }
    }

    timeEndPeriod(1);
}

// ============================================================================
// VCamFilter Implementation
// ============================================================================

VCamFilter::VCamFilter() {
    LockModule();
    InitializeCriticalSection(&lock_);
    pin_ = new VCamPin(this);
}
VCamFilter::~VCamFilter() {
    if (pin_)   { pin_->detachFilter(); pin_->Release(); pin_ = nullptr; }
    if (clock_) { clock_->Release(); clock_ = nullptr; }
    if (graph_) { graph_->Release(); graph_ = nullptr; }
    DeleteCriticalSection(&lock_);
    UnlockModule();
}

STDMETHODIMP VCamFilter::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_POINTER;
    if (riid == IID_IUnknown || riid == IID_IPersist ||
        riid == IID_IBaseFilter || riid == IID_IMediaFilter) {
        *ppv = static_cast<IBaseFilter*>(this);
    } else if (riid == IID_IAMFilterMiscFlags_Local) {
        *ppv = static_cast<IAMFilterMiscFlags*>(this);
    } else {
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    AddRef();
    return S_OK;
}
STDMETHODIMP_(ULONG) VCamFilter::AddRef() { return (ULONG)InterlockedIncrement(&ref_); }
STDMETHODIMP_(ULONG) VCamFilter::Release() {
    LONG r = InterlockedDecrement(&ref_);
    if (r == 0) delete this;
    return (ULONG)r;
}
STDMETHODIMP VCamFilter::GetClassID(CLSID* p) {
    if (!p) return E_POINTER; *p = CLSID_CameraPhoneVCam; return S_OK;
}

STDMETHODIMP VCamFilter::Stop() {
    EnterCriticalSection(&lock_);
    state_ = State_Stopped;
    LeaveCriticalSection(&lock_);
    if (pin_) pin_->setRunning(false);
    return S_OK;
}
STDMETHODIMP VCamFilter::Pause() {
    EnterCriticalSection(&lock_);
    bool needStart = (state_ == State_Stopped);
    state_ = State_Paused;
    LeaveCriticalSection(&lock_);
    if (needStart && pin_) pin_->setRunning(true, 0);
    return S_OK;
}
STDMETHODIMP VCamFilter::Run(REFERENCE_TIME tStart) {
    EnterCriticalSection(&lock_);
    bool needStart = (state_ == State_Stopped);
    state_ = State_Running;
    LeaveCriticalSection(&lock_);
    if (pin_) {
        if (needStart) pin_->setRunning(true, tStart);
        else pin_->updateStartTime(tStart);
    }
    return S_OK;
}
STDMETHODIMP VCamFilter::GetState(DWORD, FILTER_STATE* s) {
    if (!s) return E_POINTER;
    EnterCriticalSection(&lock_);
    *s = state_;
    LeaveCriticalSection(&lock_);
    // Standard DirectShow live source: return VFW_S_CANT_CUE when paused
    return (*s == State_Paused) ? VFW_S_CANT_CUE : S_OK;
}
STDMETHODIMP VCamFilter::SetSyncSource(IReferenceClock* c) {
    EnterCriticalSection(&lock_);
    if (clock_) clock_->Release();
    clock_ = c;
    if (clock_) clock_->AddRef();
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::GetSyncSource(IReferenceClock** c) {
    if (!c) return E_POINTER;
    EnterCriticalSection(&lock_);
    *c = clock_;
    if (clock_) clock_->AddRef();
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::EnumPins(IEnumPins** pp) {
    if (!pp) return E_POINTER; *pp = new PinEnum(pin_); return S_OK;
}
STDMETHODIMP VCamFilter::FindPin(LPCWSTR Id, IPin** pp) {
    if (!Id || !pp) return E_POINTER;
    if (lstrcmpiW(Id, L"Capture") == 0) { *pp = pin_; pin_->AddRef(); return S_OK; }
    *pp = nullptr; return VFW_E_NOT_FOUND;
}
STDMETHODIMP VCamFilter::QueryFilterInfo(FILTER_INFO* info) {
    if (!info) return E_POINTER;
    EnterCriticalSection(&lock_);
    lstrcpynW(info->achName, name_.c_str(), 128);
    info->pGraph = graph_;
    if (graph_) graph_->AddRef();
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::JoinFilterGraph(IFilterGraph* g, LPCWSTR name) {
    EnterCriticalSection(&lock_);
    // Note: DirectShow spec says filters must NOT AddRef the FilterGraph (avoids circular refcount!)
    graph_ = g;
    if (name) name_ = name;
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::QueryVendorInfo(LPWSTR* p) {
    if (!p) return E_POINTER;
    *p = (LPWSTR)CoTaskMemAlloc(32 * sizeof(WCHAR));
    if (!*p) return E_OUTOFMEMORY;
    wcscpy(*p, L"CameraPhone");
    return S_OK;
}

// ============================================================================
// COM Class Factory & Registration (OBS Virtual Camera standard)
// ============================================================================

class VCamFactory : public IClassFactory {
public:
    VCamFactory()  { LockModule(); }
    ~VCamFactory() { UnlockModule(); }
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_IClassFactory) { *ppv = this; AddRef(); return S_OK; }
        *ppv = nullptr; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return (ULONG)InterlockedIncrement(&ref_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&ref_);
        if (r == 0) delete this;
        return (ULONG)r;
    }
    STDMETHODIMP CreateInstance(IUnknown* outer, REFIID riid, void** ppv) override {
        if (outer) return CLASS_E_NOAGGREGATION;
        if (!ppv) return E_POINTER;
        *ppv = nullptr;
        VCamFilter* f = new VCamFilter();
        HRESULT hr = f->QueryInterface(riid, ppv);
        f->Release();
        return hr;
    }
    STDMETHODIMP LockServer(BOOL lock) override {
        if (lock) InterlockedIncrement(&g_serverLocks);
        else InterlockedDecrement(&g_serverLocks);
        return S_OK;
    }
private:
    LONG ref_ = 1;
};

static std::wstring guidStr(const GUID& g) {
    wchar_t b[64];
    swprintf(b, 64, L"{%08lX-%04X-%04X-%02X%02X-%02X%02X%02X%02X%02X%02X}",
             (unsigned long)g.Data1, g.Data2, g.Data3,
             g.Data4[0], g.Data4[1], g.Data4[2], g.Data4[3],
             g.Data4[4], g.Data4[5], g.Data4[6], g.Data4[7]);
    return b;
}

static std::wstring modulePath() {
    wchar_t path[MAX_PATH];
    GetModuleFileNameW(g_hInst, path, MAX_PATH);
    return path;
}

static LONG setSz(HKEY root, const wchar_t* path, const wchar_t* name, const wchar_t* value) {
    HKEY k = nullptr;
    LONG rc = RegCreateKeyExW(root, path, 0, nullptr, 0, KEY_WRITE, nullptr, &k, nullptr);
    if (rc != ERROR_SUCCESS) return rc;
    rc = RegSetValueExW(k, name, 0, REG_SZ, (const BYTE*)value, (DWORD)((wcslen(value) + 1) * sizeof(wchar_t)));
    RegCloseKey(k);
    return rc;
}

static void deleteVal(HKEY root, const wchar_t* path, const wchar_t* name) {
    HKEY k = nullptr;
    if (RegOpenKeyExW(root, path, 0, KEY_SET_VALUE, &k) == ERROR_SUCCESS) {
        RegDeleteValueW(k, name);
        RegCloseKey(k);
    }
}

static bool regBranch(HKEY root, const std::wstring& prefix, bool on) {
    std::wstring clsid = guidStr(CLSID_CameraPhoneVCam);
    std::wstring path  = prefix + L"CLSID\\" + clsid;
    std::wstring inst  = prefix + L"CLSID\\{860BB310-5D01-11d0-BD3B-00A0C911CE86}\\Instance\\" + clsid;
    std::wstring oldDs = prefix + L"CLSID\\{083863F1-70DE-11D0-BD40-00A0C911CE86}\\Instance\\" + clsid;

    // Always clean up legacy filter category entry (OBS standard: VideoInputDeviceCategory only!)
    RegDeleteKeyW(root, oldDs.c_str());

    if (!on) {
        RegDeleteKeyW(root, (path + L"\\InprocServer32").c_str());
        RegDeleteKeyW(root, path.c_str());
        RegDeleteKeyW(root, inst.c_str());
        return true;
    }

    LONG rc = setSz(root, path.c_str(), nullptr, kFriendlyName);
    if (rc != ERROR_SUCCESS) return false;
    std::wstring inproc = path + L"\\InprocServer32";
    rc = setSz(root, inproc.c_str(), nullptr, modulePath().c_str());
    if (rc != ERROR_SUCCESS) return false;
    setSz(root, inproc.c_str(), L"ThreadingModel", L"Both");

    setSz(root, inst.c_str(), L"CLSID", clsid.c_str());
    setSz(root, inst.c_str(), L"FriendlyName", kFriendlyName);
    // Clean up any stale fake DevicePath so we match OBS Virtual Camera exactly
    deleteVal(root, inst.c_str(), L"DevicePath");
    return true;
}

/**
 * Register via IFilterMapper2 (matching OBS Virtual Camera: MERIT_DO_NOT_USE,
 * CLSID_VideoInputDeviceCategory, NV12/YUY2/RGB32/RGB24) and sync FilterData
 * across both HKCU and HKLM (native bitness only).
 */
static void registerViaFilterMapper() {
    IFilterMapper2* fm = nullptr;
    HRESULT hr = CoCreateInstance(
        CLSID_FilterMapper2, nullptr, CLSCTX_INPROC_SERVER,
        IID_IFilterMapper2, (void**)&fm);
    if (FAILED(hr) || !fm) return;

    static const REGPINTYPES pinTypes[] = {
        { &MEDIATYPE_Video, &MEDIASUBTYPE_NV12  },
        { &MEDIATYPE_Video, &MEDIASUBTYPE_YUY2  },
        { &MEDIATYPE_Video, &MEDIASUBTYPE_RGB32 },
        { &MEDIATYPE_Video, &MEDIASUBTYPE_RGB24 },
    };
    static const REGFILTERPINS2 pins[] = {
        {
            REG_PINFLAG_B_OUTPUT,
            1,
            4,
            pinTypes,
            0,
            nullptr,
            &PIN_CATEGORY_CAPTURE,
        },
    };
    REGFILTER2 rf2{};
    rf2.dwVersion = 2;
    rf2.dwMerit   = MERIT_DO_NOT_USE;
    rf2.cPins2    = 1;
    rf2.rgPins2   = pins;

    IMoniker* moniker = nullptr;
    HRESULT reg = fm->RegisterFilter(
        CLSID_CameraPhoneVCam,
        kFriendlyName,
        &moniker,
        &CLSID_VideoInputDeviceCategory,
        nullptr,
        &rf2);
    if (moniker) moniker->Release();
    fm->Release();
    if (FAILED(reg)) return;

    // Copy FilterData across HKCU and HKLM so both normal & elevated apps see identical metadata
    const wchar_t* instSub = L"CLSID\\{860BB310-5D01-11d0-BD3B-00A0C911CE86}\\Instance\\";
    std::wstring clsid = guidStr(CLSID_CameraPhoneVCam);
    std::wstring hkcuPath = L"Software\\Classes\\" + std::wstring(instSub) + clsid;
    std::wstring hklmPath = L"SOFTWARE\\Classes\\" + std::wstring(instSub) + clsid;

    std::vector<BYTE> blob;
    HKEY src = nullptr;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, hklmPath.c_str(), 0, KEY_QUERY_VALUE, &src) == ERROR_SUCCESS ||
        RegOpenKeyExW(HKEY_CURRENT_USER,  hkcuPath.c_str(), 0, KEY_QUERY_VALUE, &src) == ERROR_SUCCESS) {
        DWORD type = 0, cb = 0;
        if (RegQueryValueExW(src, L"FilterData", nullptr, &type, nullptr, &cb) == ERROR_SUCCESS &&
            type == REG_BINARY && cb > 0) {
            blob.resize(cb);
            RegQueryValueExW(src, L"FilterData", nullptr, &type, blob.data(), &cb);
        }
        RegCloseKey(src);
    }

    if (!blob.empty()) {
        auto writeBlob = [&](HKEY r, const std::wstring& p) {
            HKEY k = nullptr;
            if (RegCreateKeyExW(r, p.c_str(), 0, nullptr, 0, KEY_SET_VALUE, nullptr, &k, nullptr) == ERROR_SUCCESS) {
                RegSetValueExW(k, L"FilterData", 0, REG_BINARY, blob.data(), (DWORD)blob.size());
                RegDeleteValueW(k, L"DevicePath");
                RegCloseKey(k);
            }
        };
        writeBlob(HKEY_CURRENT_USER, hkcuPath);
        writeBlob(HKEY_LOCAL_MACHINE, hklmPath);
    }
}

extern "C" BOOL WINAPI DllMain(HINSTANCE h, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_hInst = h;
        DisableThreadLibraryCalls(h);
    }
    return TRUE;
}

extern "C" STDAPI DllGetClassObject(REFCLSID clsid, REFIID riid, void** ppv) {
    if (clsid != CLSID_CameraPhoneVCam) return CLASS_E_CLASSNOTAVAILABLE;
    if (!ppv) return E_POINTER;
    *ppv = nullptr;
    VCamFactory* f = new VCamFactory();
    HRESULT hr = f->QueryInterface(riid, ppv);
    f->Release();
    return hr;
}

extern "C" STDAPI DllCanUnloadNow() {
    return (g_objects == 0 && g_serverLocks == 0) ? S_OK : S_FALSE;
}

extern "C" STDAPI DllRegisterServer() {
    HRESULT co = CoInitialize(nullptr);
    bool hkcuOk = regBranch(HKEY_CURRENT_USER, L"Software\\Classes\\", true);
    bool hklmOk = regBranch(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Classes\\", true);
    // Clean up stale 64-bit pointer in 32-bit WOW6432Node (64-bit DLL cannot load in 32-bit processes!)
#ifdef _WIN64
    regBranch(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Classes\\WOW6432Node\\", false);
    regBranch(HKEY_CURRENT_USER,  L"Software\\Classes\\WOW6432Node\\", false);
#endif
    registerViaFilterMapper();
    if (SUCCEEDED(co)) CoUninitialize();
    return (hklmOk || hkcuOk) ? S_OK : E_ACCESSDENIED;
}

extern "C" STDAPI DllUnregisterServer() {
    HRESULT co = CoInitialize(nullptr);
    IFilterMapper2* fm = nullptr;
    if (SUCCEEDED(CoCreateInstance(
            CLSID_FilterMapper2, nullptr, CLSCTX_INPROC_SERVER,
            IID_IFilterMapper2, (void**)&fm)) && fm) {
        fm->UnregisterFilter(
            &CLSID_VideoInputDeviceCategory, nullptr, CLSID_CameraPhoneVCam);
        fm->Release();
    }
    regBranch(HKEY_CURRENT_USER, L"Software\\Classes\\", false);
    regBranch(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Classes\\", false);
#ifdef _WIN64
    regBranch(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Classes\\WOW6432Node\\", false);
    regBranch(HKEY_CURRENT_USER,  L"Software\\Classes\\WOW6432Node\\", false);
#endif
    if (SUCCEEDED(co)) CoUninitialize();
    return S_OK;
}
