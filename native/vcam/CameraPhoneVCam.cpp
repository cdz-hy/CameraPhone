// CameraPhone Virtual Camera - DirectShow source (no OBS).
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <securitybaseapi.h>
#include <objbase.h>
#include <initguid.h>
#include <dshow.h>
#include <dvdmedia.h>
#include <strmif.h>
#include <ks.h>
#include <ksproxy.h>
#include <process.h>
#include <algorithm>
#include <cstring>
#include <cstdlib>
#include <string>
#include <vector>

static const GUID CLSID_CameraPhoneVCam =
{ 0xc8e5a1b2, 0x4d3f, 0x4a9e, { 0x9c, 0x21, 0x7f, 0x0b, 0x6d, 0x5e, 0x4a, 0x11 } };

static const wchar_t* kFriendlyName = L"CameraPhone Virtual Camera";
static const wchar_t* kMmfName = L"Local\\CameraPhoneVCam";
static const wchar_t* kPinName = L"Capture";

#pragma pack(push, 1)
struct VCamHeader {
    uint32_t magic;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t format;
    uint32_t fps;
    uint64_t seq;
    uint64_t pts_ms;
    uint32_t frame_size;
    uint32_t reserved;
};
#pragma pack(pop)

static const uint32_t kMagic = 0x50435643u; /* CVCP */
static const uint64_t kMaxPixels = 1920ull * 1080ull; /* must match MAX_PIXELS */

static HINSTANCE g_hInst = nullptr;
static LONG g_serverLocks = 0;
static LONG g_objects = 0;
static void LockModule() { InterlockedIncrement(&g_objects); }
static void UnlockModule() { InterlockedDecrement(&g_objects); }

static void freeMedia(AM_MEDIA_TYPE* pmt) {
    if (!pmt) return;
    if (pmt->cbFormat) {
        CoTaskMemFree(pmt->pbFormat);
        pmt->cbFormat = 0;
        pmt->pbFormat = nullptr;
    }
    if (pmt->pUnk) {
        pmt->pUnk->Release();
        pmt->pUnk = nullptr;
    }
}

static bool isSupportedVideo(const AM_MEDIA_TYPE* pmt) {
    if (!pmt || pmt->majortype != MEDIATYPE_Video) return false;
    if (pmt->subtype != MEDIASUBTYPE_RGB24 && pmt->subtype != MEDIASUBTYPE_YUY2) return false;
    if (pmt->formattype != FORMAT_VideoInfo) return false;
    if (!pmt->pbFormat || pmt->cbFormat < sizeof(VIDEOINFOHEADER)) return false;
    return true;
}

static bool isYuy2Type(const AM_MEDIA_TYPE* pmt) {
    return pmt && pmt->majortype == MEDIATYPE_Video && pmt->subtype == MEDIASUBTYPE_YUY2;
}

/** BGR24 top-down -> packed YUY2 (Y0 U Y1 V). */
static void bgr24ToYuy2(const uint8_t* bgr, uint8_t* out, int w, int h) {
    for (int y = 0; y < h; ++y) {
        const uint8_t* srow = bgr + (size_t)y * w * 3;
        uint8_t* drow = out + (size_t)y * w * 2;
        for (int x = 0; x < w; x += 2) {
            int b0 = srow[x * 3 + 0], g0 = srow[x * 3 + 1], r0 = srow[x * 3 + 2];
            int b1 = b0, g1 = g0, r1 = r0;
            if (x + 1 < w) {
                b1 = srow[(x + 1) * 3 + 0];
                g1 = srow[(x + 1) * 3 + 1];
                r1 = srow[(x + 1) * 3 + 2];
            }
            int y0 = ((66 * r0 + 129 * g0 + 25 * b0 + 128) >> 8) + 16;
            int y1 = ((66 * r1 + 129 * g1 + 25 * b1 + 128) >> 8) + 16;
            int r = (r0 + r1) / 2, g = (g0 + g1) / 2, b = (b0 + b1) / 2;
            int u = ((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128;
            int v = ((112 * r - 94 * g - 18 * b + 128) >> 8) + 128;
            auto clampu = [](int v) { return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v)); };
            drow[x * 2 + 0] = clampu(y0);
            drow[x * 2 + 1] = clampu(u);
            drow[x * 2 + 2] = clampu(y1);
            drow[x * 2 + 3] = clampu(v);
        }
    }
}

class SharedFrames {
public:
    bool open() {
        close();
        size_t total = sizeof(VCamHeader) + (size_t)1920 * 1080 * 3;
        // NULL DACL so elevated apps (OBS/会议) can open the same mapping.
        SECURITY_ATTRIBUTES sa{};
        SECURITY_DESCRIPTOR sd{};
        if (InitializeSecurityDescriptor(&sd, SECURITY_DESCRIPTOR_REVISION)) {
            SetSecurityDescriptorDacl(&sd, TRUE, nullptr, FALSE);
            sa.nLength = sizeof(sa);
            sa.lpSecurityDescriptor = &sd;
            sa.bInheritHandle = FALSE;
        }
        mapping_ = CreateFileMappingW(
            INVALID_HANDLE_VALUE, sa.nLength ? &sa : nullptr, PAGE_READWRITE,
            0, (DWORD)total, kMmfName);
        if (!mapping_) return false;
        view_ = (uint8_t*)MapViewOfFile(mapping_, FILE_MAP_ALL_ACCESS, 0, 0, total);
        if (!view_) {
            CloseHandle(mapping_);
            mapping_ = nullptr;
            return false;
        }
        return true;
    }
    void close() {
        if (view_) { UnmapViewOfFile(view_); view_ = nullptr; }
        if (mapping_) { CloseHandle(mapping_); mapping_ = nullptr; }
    }
    bool valid() const { return view_ != nullptr; }
    bool read(std::vector<uint8_t>& out, uint32_t& w, uint32_t& h, uint32_t& fps) {
        // Always deliver a frame so OBS/meeting apps never show a dead black pin.
        if (!view_) {
            w = 1280; h = 720; fps = 30;
            out.assign((size_t)w * h * 3, 28);
            return true;
        }
        VCamHeader* hdr = (VCamHeader*)view_;
        if (hdr->magic != kMagic || hdr->width == 0 || hdr->height == 0 ||
            (uint64_t)hdr->width * hdr->height > kMaxPixels || hdr->frame_size == 0) {
            w = 1280; h = 720; fps = 30;
            out.assign((size_t)w * h * 3, 28);
            return true;
        }
        w = hdr->width;
        h = hdr->height;
        fps = hdr->fps ? hdr->fps : 30;
        uint32_t need = w * h * 3;
        if (hdr->frame_size < need) {
            out.assign(need, 28);
            return true;
        }
        out.resize(need);
        memcpy(out.data(), view_ + sizeof(VCamHeader), need);
        return true;
    }
private:
    HANDLE mapping_ = nullptr;
    uint8_t* view_ = nullptr;
};

class VCamFilter;

class VCamPin : public IPin, public IAMStreamConfig, public IKsPropertySet {
public:
    explicit VCamPin(VCamFilter* f);
    virtual ~VCamPin();

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override;
    STDMETHODIMP_(ULONG) AddRef() override;
    STDMETHODIMP_(ULONG) Release() override;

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

    STDMETHODIMP SetFormat(AM_MEDIA_TYPE* pmt) override;
    STDMETHODIMP GetFormat(AM_MEDIA_TYPE** ppmt) override;
    STDMETHODIMP GetNumberOfCapabilities(int* piCount, int* piSize) override;
    STDMETHODIMP GetStreamCaps(int iIndex, AM_MEDIA_TYPE** ppmt, BYTE* pSCC) override;

    STDMETHODIMP Set(REFGUID, DWORD, LPVOID, DWORD, LPVOID, DWORD) override;
    STDMETHODIMP Get(REFGUID guidPropSet, DWORD dwPropID, LPVOID, DWORD, LPVOID pPropData, DWORD cbPropData, DWORD* pcbReturned) override;
    STDMETHODIMP QuerySupported(REFGUID guidPropSet, DWORD dwPropID, DWORD* pTypeSupport) override;

    HRESULT buildType(AM_MEDIA_TYPE* pmt, int w, int h, int fps, bool yuy2 = false) const;
    void setRunning(bool r);
    void startStreaming();
    void stopStreaming();

private:
    static unsigned __stdcall threadProc(void* self);
    void loop();
    HRESULT negotiate(IPin* receive, const AM_MEDIA_TYPE* pmt, AM_MEDIA_TYPE* outMt);

    LONG ref_ = 1;
    VCamFilter* filter_ = nullptr;
    IPin* connected_ = nullptr;
    IMemInputPin* memIn_ = nullptr;
    IMemAllocator* alloc_ = nullptr;
    AM_MEDIA_TYPE mt_{};
    bool haveMt_ = false;
    bool running_ = false;
    HANDLE stopEvent_ = nullptr;
    HANDLE thread_ = nullptr;
    SharedFrames frames_;
    int width_ = 1280;
    int height_ = 720;
    int fps_ = 30;
    bool yuy2_ = false;
    CRITICAL_SECTION lock_{};
};

class VCamFilter : public IBaseFilter {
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
    VCamPin* pin() { return pin_; }

private:
    LONG ref_ = 1;
    FILTER_STATE state_ = State_Stopped;
    IReferenceClock* clock_ = nullptr;
    IFilterGraph* graph_ = nullptr;
    std::wstring name_ = kFriendlyName;
    VCamPin* pin_ = nullptr;
    CRITICAL_SECTION lock_{};
};

class TypeEnum : public IEnumMediaTypes {
public:
    TypeEnum(VCamPin* pin, int pos = 0) : pin_(pin), pos_(pos) { pin_->AddRef(); LockModule(); }
    ~TypeEnum() { pin_->Release(); UnlockModule(); }
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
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
        // YUY2 first: that is what OBS and most MF/DShow bridges ask for.
        static const int sz[][3] = {
            {1280, 720, 1}, {1920, 1080, 1}, {640, 480, 1},
            {1280, 720, 0}, {1920, 1080, 0}, {640, 480, 0},
        };
        ULONG n = 0;
        while (n < c && pos_ < 6) {
            pp[n] = (AM_MEDIA_TYPE*)CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE));
            if (!pp[n]) break;
            pin_->buildType(pp[n], sz[pos_][0], sz[pos_][1], 30, sz[pos_][2] != 0);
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
    LONG ref_ = 1;
    VCamPin* pin_;
    int pos_;
};

class PinEnum : public IEnumPins {
public:
    explicit PinEnum(VCamPin* pin) : pin_(pin) { pin_->AddRef(); LockModule(); }
    ~PinEnum() { pin_->Release(); UnlockModule(); }
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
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
    LONG ref_ = 1;
    VCamPin* pin_;
    int pos_ = 0;
};

VCamPin::VCamPin(VCamFilter* filter) : filter_(filter) {
    InitializeCriticalSection(&lock_);
    stopEvent_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    frames_.open();
    buildType(&mt_, width_, height_, fps_);
    haveMt_ = true;
}

VCamPin::~VCamPin() {
    stopStreaming();
    Disconnect();
    if (haveMt_) freeMedia(&mt_);
    if (stopEvent_) CloseHandle(stopEvent_);
    frames_.close();
    DeleteCriticalSection(&lock_);
}

STDMETHODIMP VCamPin::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_POINTER;
    if (riid == IID_IUnknown || riid == IID_IPin) *ppv = static_cast<IPin*>(this);
    else if (riid == IID_IAMStreamConfig) *ppv = static_cast<IAMStreamConfig*>(this);
    else if (riid == IID_IKsPropertySet) *ppv = static_cast<IKsPropertySet*>(this);
    else { *ppv = nullptr; return E_NOINTERFACE; }
    AddRef();
    return S_OK;
}
STDMETHODIMP_(ULONG) VCamPin::AddRef() { LockModule(); return (ULONG)InterlockedIncrement(&ref_); }
STDMETHODIMP_(ULONG) VCamPin::Release() {
    LONG r = InterlockedDecrement(&ref_);
    UnlockModule();
    if (r == 0) delete this;
    return (ULONG)r;
}

HRESULT VCamPin::buildType(AM_MEDIA_TYPE* pmt, int w, int h, int fps, bool yuy2) const {
    memset(pmt, 0, sizeof(*pmt));
    pmt->majortype = MEDIATYPE_Video;
    pmt->subtype = yuy2 ? MEDIASUBTYPE_YUY2 : MEDIASUBTYPE_RGB24;
    pmt->bFixedSizeSamples = TRUE;
    pmt->lSampleSize = yuy2 ? (w * h * 2) : (w * h * 3);
    pmt->formattype = FORMAT_VideoInfo;
    VIDEOINFOHEADER* vih = (VIDEOINFOHEADER*)CoTaskMemAlloc(sizeof(VIDEOINFOHEADER));
    if (!vih) return E_OUTOFMEMORY;
    memset(vih, 0, sizeof(*vih));
    vih->AvgTimePerFrame = fps > 0 ? (10000000LL / fps) : 333333;
    vih->bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    vih->bmiHeader.biWidth = w;
    vih->bmiHeader.biHeight = -h; /* top-down */
    vih->bmiHeader.biPlanes = 1;
    vih->bmiHeader.biBitCount = yuy2 ? 16 : 24;
    vih->bmiHeader.biCompression = yuy2 ? MAKEFOURCC('Y', 'U', 'Y', '2') : BI_RGB;
    vih->bmiHeader.biSizeImage = yuy2 ? (DWORD)(w * h * 2) : (DWORD)(w * h * 3);
    pmt->pbFormat = (BYTE*)vih;
    pmt->cbFormat = sizeof(VIDEOINFOHEADER);
    return S_OK;
}

HRESULT VCamPin::negotiate(IPin* receive, const AM_MEDIA_TYPE* pmt, AM_MEDIA_TYPE* outMt) {
    if (pmt && isSupportedVideo(pmt)) {
        HRESULT hr = receive->QueryAccept(pmt);
        if (hr == S_OK) {
            memcpy(outMt, pmt, sizeof(*outMt));
            outMt->pbFormat = (BYTE*)CoTaskMemAlloc(pmt->cbFormat);
            if (!outMt->pbFormat) return E_OUTOFMEMORY;
            memcpy(outMt->pbFormat, pmt->pbFormat, pmt->cbFormat);
            return S_OK;
        }
    }
    /* propose current size — YUY2 first for OBS */
    AM_MEDIA_TYPE tmp{};
    buildType(&tmp, width_, height_, fps_, true);
    HRESULT hr = receive->QueryAccept(&tmp);
    if (hr == S_OK) {
        *outMt = tmp;
        return S_OK;
    }
    freeMedia(&tmp);
    buildType(&tmp, width_, height_, fps_, false);
    hr = receive->QueryAccept(&tmp);
    if (hr == S_OK) {
        *outMt = tmp;
        return S_OK;
    }
    /* try enumerator of our types */
    for (int i = 0; i < 3; i++) {
        static const int sz[][2] = { {1280,720},{1920,1080},{640,480} };
        AM_MEDIA_TYPE cand{};
        buildType(&cand, sz[i][0], sz[i][1], 30);
        if (receive->QueryAccept(&cand) == S_OK) {
            *outMt = cand;
            return S_OK;
        }
        freeMedia(&cand);
    }
    /* last resort: ask receiver's preferred types */
    IEnumMediaTypes* en = nullptr;
    if (SUCCEEDED(receive->EnumMediaTypes(&en)) && en) {
        AM_MEDIA_TYPE* p = nullptr;
        ULONG fetched = 0;
        en->Reset();
        while (en->Next(1, &p, &fetched) == S_OK && p) {
            if (isSupportedVideo(p)) {
                if (receive->QueryAccept(p) == S_OK) {
                    *outMt = *p;
                    /* ownership of format transferred */
                    CoTaskMemFree(p);
                    en->Release();
                    return S_OK;
                }
            }
            freeMedia(p);
            CoTaskMemFree(p);
        }
        en->Release();
    }
    freeMedia(&tmp);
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
    mem->GetAllocator(&alloc);
    if (alloc) {
        ALLOCATOR_PROPERTIES req{}, act{};
        req.cBuffers = 4;
        const int bpp = isYuy2Type(&chosen) ? 2 : 3;
        req.cbBuffer = (long)(width_ * height_ * bpp + 4096);
        req.cbAlign = 1;
        alloc->SetProperties(&req, &act);
        alloc->Commit();
    }

    freeMedia(&mt_);
    mt_ = chosen;
    haveMt_ = true;
    yuy2_ = isYuy2Type(&mt_);
    if (mt_.pbFormat) {
        VIDEOINFOHEADER* vih = (VIDEOINFOHEADER*)mt_.pbFormat;
        width_ = vih->bmiHeader.biWidth;
        height_ = abs(vih->bmiHeader.biHeight);
        if (vih->AvgTimePerFrame > 0) fps_ = (int)(10000000LL / vih->AvgTimePerFrame);
        if (fps_ <= 0 || fps_ > 60) fps_ = 30;
    }

    memIn_ = mem;
    alloc_ = alloc;
    connected_ = pReceivePin;
    connected_->AddRef();
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::ReceiveConnection(IPin*, const AM_MEDIA_TYPE*) {
    return E_UNEXPECTED;
}

STDMETHODIMP VCamPin::Disconnect() {
    EnterCriticalSection(&lock_);
    stopStreaming();
    if (alloc_) { alloc_->Decommit(); alloc_->Release(); alloc_ = nullptr; }
    if (memIn_) { memIn_->Release(); memIn_ = nullptr; }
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
    memset(pmt, 0, sizeof(*pmt));
    *pmt = mt_;
    if (mt_.cbFormat) {
        pmt->pbFormat = (BYTE*)CoTaskMemAlloc(mt_.cbFormat);
        if (pmt->pbFormat) memcpy(pmt->pbFormat, mt_.pbFormat, mt_.cbFormat);
    }
    if (pmt->pUnk) pmt->pUnk->AddRef();
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::QueryPinInfo(PIN_INFO* pInfo) {
    if (!pInfo) return E_POINTER;
    pInfo->pFilter = filter_;
    filter_->AddRef();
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
STDMETHODIMP VCamPin::BeginFlush() { return S_OK; }
STDMETHODIMP VCamPin::EndFlush() { return S_OK; }
STDMETHODIMP VCamPin::NewSegment(REFERENCE_TIME, REFERENCE_TIME, double) { return S_OK; }

STDMETHODIMP VCamPin::SetFormat(AM_MEDIA_TYPE* pmt) {
    if (!isSupportedVideo(pmt)) return E_INVALIDARG;
    EnterCriticalSection(&lock_);
    VIDEOINFOHEADER* vih = (VIDEOINFOHEADER*)pmt->pbFormat;
    width_ = vih->bmiHeader.biWidth;
    height_ = abs(vih->bmiHeader.biHeight);
    if (vih->AvgTimePerFrame > 0) fps_ = (int)(10000000LL / vih->AvgTimePerFrame);
    if (fps_ <= 0 || fps_ > 60) fps_ = 30;
    freeMedia(&mt_);
    buildType(&mt_, width_, height_, fps_, isYuy2Type(pmt));
    haveMt_ = true;
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::GetFormat(AM_MEDIA_TYPE** ppmt) {
    if (!ppmt) return E_POINTER;
    *ppmt = (AM_MEDIA_TYPE*)CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE));
    if (!*ppmt) return E_OUTOFMEMORY;
    EnterCriticalSection(&lock_);
    buildType(*ppmt, width_, height_, fps_);
    LeaveCriticalSection(&lock_);
    return S_OK;
}

STDMETHODIMP VCamPin::GetNumberOfCapabilities(int* piCount, int* piSize) {
    if (!piCount || !piSize) return E_POINTER;
    // 3 sizes x RGB24/YUY2 — OBS often requests YUY2 first.
    *piCount = 6;
    *piSize = sizeof(VIDEO_STREAM_CONFIG_CAPS);
    return S_OK;
}

STDMETHODIMP VCamPin::GetStreamCaps(int iIndex, AM_MEDIA_TYPE** ppmt, BYTE* pSCC) {
    if (!ppmt || !pSCC) return E_POINTER;
    if (iIndex < 0 || iIndex > 5) return S_FALSE;
    static const int sz[][2] = { {1280, 720}, {1920, 1080}, {640, 480} };
    const int si = iIndex % 3;
    const bool yuy2 = iIndex >= 3;
    *ppmt = (AM_MEDIA_TYPE*)CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE));
    if (!*ppmt) return E_OUTOFMEMORY;
    buildType(*ppmt, sz[si][0], sz[si][1], 30, yuy2);
    VIDEO_STREAM_CONFIG_CAPS* caps = (VIDEO_STREAM_CONFIG_CAPS*)pSCC;
    memset(caps, 0, sizeof(*caps));
    caps->guid = FORMAT_VideoInfo;
    caps->VideoStandard = AnalogVideo_None;
    caps->InputSize.cx = sz[si][0];
    caps->InputSize.cy = sz[si][1];
    caps->MinCroppingSize = caps->InputSize;
    caps->MaxCroppingSize = caps->InputSize;
    caps->MinOutputSize = caps->InputSize;
    caps->MaxOutputSize = caps->InputSize;
    caps->MinFrameInterval = 333333;
    caps->MaxFrameInterval = 10000000LL;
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

void VCamPin::setRunning(bool r) {
    running_ = r;
    if (r) {
        if (!frames_.valid()) frames_.open();
        startStreaming();
    } else {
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
    if (!frames_.valid()) frames_.open();
    std::vector<uint8_t> last;
    uint32_t lw = 0, lh = 0, lfps = 30;
    REFERENCE_TIME ts = 0;

    while (WaitForSingleObject(stopEvent_, 0) != WAIT_OBJECT_0) {
        IPin* peer = nullptr;
        IMemInputPin* mem = nullptr;
        IMemAllocator* alloc = nullptr;
        EnterCriticalSection(&lock_);
        if (connected_) { peer = connected_; peer->AddRef(); }
        if (memIn_) { mem = memIn_; mem->AddRef(); }
        if (alloc_) { alloc = alloc_; alloc->AddRef(); }
        LeaveCriticalSection(&lock_);

        if (!peer || !mem) {
            if (peer) peer->Release();
            if (mem) mem->Release();
            if (alloc) alloc->Release();
            Sleep(10);
            continue;
        }

        std::vector<uint8_t> pix;
        uint32_t w = 0, h = 0, fps = 30;
        frames_.read(pix, w, h, fps);
        if (pix.empty()) {
            w = 1280; h = 720; fps = 30;
            pix.assign((size_t)w * h * 3, 28);
        }

        // The downstream filter sized its allocator for the format we
        // negotiated, not for whatever the shared memory happens to hold. Send
        // anything else and it reads our rows at the wrong stride, which shows
        // up as a sheared or squeezed picture. Fit the frame into the
        // negotiated size, preserving its aspect ratio.
        EnterCriticalSection(&lock_);
        uint32_t ow = width_ > 0 ? (uint32_t)width_ : w;
        uint32_t oh = height_ > 0 ? (uint32_t)height_ : h;
        bool own = haveMt_;
        LeaveCriticalSection(&lock_);
        if (!own) { ow = w; oh = h; }

        if (ow != w || oh != h) {
            std::vector<uint8_t> fitted((size_t)ow * oh * 3, 0);
            uint32_t dw = (uint32_t)((double)w * std::min((double)ow / w, (double)oh / h) + 0.5);
            uint32_t dh = (uint32_t)((double)h * std::min((double)ow / w, (double)oh / h) + 0.5);
            if (dw < 1) dw = 1;
            if (dh < 1) dh = 1;
            if (dw > ow) dw = ow;
            if (dh > oh) dh = oh;
            uint32_t x0 = (ow - dw) / 2, y0 = (oh - dh) / 2;
            for (uint32_t y = 0; y < dh; ++y) {
                const uint8_t* srow = pix.data() + (size_t)((uint64_t)y * h / dh) * w * 3;
                uint8_t* drow = fitted.data() + ((size_t)(y + y0) * ow + x0) * 3;
                for (uint32_t x = 0; x < dw; ++x) {
                    const uint8_t* sp = srow + (size_t)((uint64_t)x * w / dw) * 3;
                    drow[x * 3 + 0] = sp[0];
                    drow[x * 3 + 1] = sp[1];
                    drow[x * 3 + 2] = sp[2];
                }
            }
            pix.swap(fitted);
            w = ow;
            h = oh;
        }

        last.swap(pix);
        lw = w; lh = h; lfps = fps;

        if (!alloc) {
            mem->GetAllocator(&alloc);
            if (alloc) {
                ALLOCATOR_PROPERTIES req{}, act{};
                req.cBuffers = 4;
                EnterCriticalSection(&lock_);
                const bool y2 = yuy2_;
                LeaveCriticalSection(&lock_);
                req.cbBuffer = (long)(lw * lh * (y2 ? 2 : 3) + 4096);
                req.cbAlign = 1;
                alloc->SetProperties(&req, &act);
                alloc->Commit();
                EnterCriticalSection(&lock_);
                if (!alloc_) alloc_ = alloc, alloc->AddRef();
                LeaveCriticalSection(&lock_);
            }
        }
        if (!alloc) {
            peer->Release(); mem->Release();
            Sleep(10);
            continue;
        }

        IMediaSample* sample = nullptr;
        if (SUCCEEDED(alloc->GetBuffer(&sample, nullptr, nullptr, 0)) && sample) {
            BYTE* data = nullptr;
            if (SUCCEEDED(sample->GetPointer(&data)) && data) {
                EnterCriticalSection(&lock_);
                const bool y2 = yuy2_;
                LeaveCriticalSection(&lock_);
                const long need = (long)(lw * lh * (y2 ? 2 : 3));
                if (sample->GetSize() >= need) {
                    if (y2) {
                        bgr24ToYuy2(last.data(), data, (int)lw, (int)lh);
                    } else {
                        memcpy(data, last.data(), need);
                    }
                    sample->SetActualDataLength(need);
                    REFERENCE_TIME step = lfps > 0 ? (10000000LL / lfps) : 333333;
                    REFERENCE_TIME te = ts + step;
                    sample->SetTime(&ts, &te);
                    sample->SetSyncPoint(TRUE);
                    mem->Receive(sample);
                    ts = te;
                }
            }
            sample->Release();
        }

        int sleepMs = 1000 / (lfps > 0 ? (int)lfps : 30);
        if (sleepMs < 1) sleepMs = 1;
        WaitForSingleObject(stopEvent_, sleepMs);

        peer->Release();
        mem->Release();
        alloc->Release();
    }
}

VCamFilter::VCamFilter() {
    InitializeCriticalSection(&lock_);
    pin_ = new VCamPin(this);
    LockModule();
}
VCamFilter::~VCamFilter() {
    if (pin_) { pin_->Release(); pin_ = nullptr; }
    if (clock_) { clock_->Release(); clock_ = nullptr; }
    if (graph_) { graph_->Release(); graph_ = nullptr; }
    DeleteCriticalSection(&lock_);
    UnlockModule();
}

STDMETHODIMP VCamFilter::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_POINTER;
    if (riid == IID_IUnknown || riid == IID_IPersist || riid == IID_IBaseFilter || riid == IID_IMediaFilter)
        *ppv = static_cast<IBaseFilter*>(this);
    else { *ppv = nullptr; return E_NOINTERFACE; }
    AddRef();
    return S_OK;
}
STDMETHODIMP_(ULONG) VCamFilter::AddRef() { LockModule(); return (ULONG)InterlockedIncrement(&ref_); }
STDMETHODIMP_(ULONG) VCamFilter::Release() {
    LONG r = InterlockedDecrement(&ref_);
    UnlockModule();
    if (r == 0) delete this;
    return (ULONG)r;
}
STDMETHODIMP VCamFilter::GetClassID(CLSID* p) { if (!p) return E_POINTER; *p = CLSID_CameraPhoneVCam; return S_OK; }

STDMETHODIMP VCamFilter::Stop() {
    EnterCriticalSection(&lock_);
    state_ = State_Stopped;
    if (pin_) pin_->setRunning(false);
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::Pause() {
    EnterCriticalSection(&lock_);
    if (state_ == State_Stopped && pin_) pin_->setRunning(true);
    state_ = State_Paused;
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::Run(REFERENCE_TIME) {
    EnterCriticalSection(&lock_);
    if (state_ == State_Stopped && pin_) pin_->setRunning(true);
    state_ = State_Running;
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::GetState(DWORD, FILTER_STATE* s) {
    if (!s) return E_POINTER; *s = state_; return S_OK;
}
STDMETHODIMP VCamFilter::SetSyncSource(IReferenceClock* c) {
    EnterCriticalSection(&lock_);
    if (clock_) clock_->Release();
    clock_ = c; if (clock_) clock_->AddRef();
    LeaveCriticalSection(&lock_);
    return S_OK;
}
STDMETHODIMP VCamFilter::GetSyncSource(IReferenceClock** c) {
    if (!c) return E_POINTER;
    EnterCriticalSection(&lock_);
    *c = clock_; if (clock_) clock_->AddRef();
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
    lstrcpynW(info->achName, name_.c_str(), 128);
    info->pGraph = graph_;
    if (graph_) graph_->AddRef();
    return S_OK;
}
STDMETHODIMP VCamFilter::JoinFilterGraph(IFilterGraph* g, LPCWSTR name) {
    EnterCriticalSection(&lock_);
    if (graph_) graph_->Release();
    graph_ = g; if (graph_) graph_->AddRef();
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

class VCamFactory : public IClassFactory {
public:
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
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

static void regRoot(HKEY root, bool on) {
    std::wstring clsid = guidStr(CLSID_CameraPhoneVCam);
    std::wstring path = L"CLSID\\" + clsid;
    std::wstring inst = L"CLSID\\{860BB310-5D01-11d0-BD3B-00A0C911CE86}\\Instance\\" + clsid;
    // Legacy DirectShow filter category (same path Python registers).
    std::wstring ds = L"CLSID\\{083863F1-70DE-11D0-BD40-00A0C911CE86}\\Instance\\" + clsid;
    if (!on) {
        RegDeleteKeyW(root, (path + L"\\InprocServer32").c_str());
        RegDeleteKeyW(root, path.c_str());
        RegDeleteKeyW(root, inst.c_str());
        RegDeleteKeyW(root, ds.c_str());
        return;
    }
    setSz(root, path.c_str(), nullptr, kFriendlyName);
    std::wstring inproc = path + L"\\InprocServer32";
    setSz(root, inproc.c_str(), nullptr, modulePath().c_str());
    setSz(root, inproc.c_str(), L"ThreadingModel", L"Both");
    setSz(root, inst.c_str(), L"CLSID", clsid.c_str());
    setSz(root, inst.c_str(), L"FriendlyName", kFriendlyName);
    setSz(root, ds.c_str(), L"CLSID", clsid.c_str());
    setSz(root, ds.c_str(), L"FriendlyName", kFriendlyName);
}

/**
 * Register via IFilterMapper2 so the system writes FilterData and the
 * complete Video Input Device moniker. OBS's DirectShow enumerator is picky
 * about that blob; a bare CLSID/FriendlyName pair is enough for many meeting
 * apps but not for OBS.
 */
static void registerViaFilterMapper() {
    IFilterMapper2* fm = nullptr;
    HRESULT hr = CoCreateInstance(
        CLSID_FilterMapper2, nullptr, CLSCTX_INPROC_SERVER,
        IID_IFilterMapper2, (void**)&fm);
    if (FAILED(hr) || !fm) {
        return;
    }
    static const REGPINTYPES pinTypes[] = {
        { &MEDIATYPE_Video, &MEDIASUBTYPE_YUY2 },
        { &MEDIATYPE_Video, &MEDIASUBTYPE_RGB24 },
    };
    static const REGFILTERPINS2 pins[] = {
        {
            REG_PINFLAG_B_OUTPUT,
            1,
            2,
            pinTypes,
            0,
            nullptr,
            &PIN_CATEGORY_CAPTURE,
        },
    };
    REGFILTER2 rf2;
    memset(&rf2, 0, sizeof(rf2));
    rf2.dwVersion = 2;
    // OBS's device list can skip MERIT_DO_NOT_USE filters; meeting apps do not.
    rf2.dwMerit = MERIT_NORMAL;
    rf2.cPins2 = 1;
    rf2.rgPins2 = pins;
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
    // FilterMapper2 writes FilterData under HKCU. Copy it to HKLM so an
    // elevated OBS (which enumerates HKLM) can see the device.
    {
        const wchar_t* inst =
            L"Software\\Classes\\CLSID\\{860BB310-5D01-11d0-BD3B-00A0C911CE86}\\Instance\\";
        std::wstring clsid = guidStr(CLSID_CameraPhoneVCam);
        std::wstring srcPath = std::wstring(inst) + clsid;
        HKEY src = nullptr;
        if (RegOpenKeyExW(HKEY_CURRENT_USER, srcPath.c_str(), 0, KEY_QUERY_VALUE, &src) == ERROR_SUCCESS) {
            DWORD type = 0, cb = 0;
            if (RegQueryValueExW(src, L"FilterData", nullptr, &type, nullptr, &cb) == ERROR_SUCCESS
                && type == REG_BINARY && cb > 0) {
                std::vector<BYTE> blob(cb);
                if (RegQueryValueExW(src, L"FilterData", nullptr, &type, blob.data(), &cb) == ERROR_SUCCESS) {
                    std::wstring dstPath =
                        L"SOFTWARE\\Classes\\CLSID\\{860BB310-5D01-11d0-BD3B-00A0C911CE86}\\Instance\\" + clsid;
                    HKEY dst = nullptr;
                    if (RegCreateKeyExW(HKEY_LOCAL_MACHINE, dstPath.c_str(), 0, nullptr, 0,
                                        KEY_SET_VALUE, nullptr, &dst, nullptr) == ERROR_SUCCESS) {
                        RegSetValueExW(dst, L"FilterData", 0, REG_BINARY, blob.data(), cb);
                        RegCloseKey(dst);
                    }
                }
            }
            RegCloseKey(src);
        }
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
    regRoot(HKEY_CURRENT_USER, true);
    regRoot(HKEY_LOCAL_MACHINE, true);
    registerViaFilterMapper();
    if (SUCCEEDED(co)) CoUninitialize();
    return S_OK;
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
    regRoot(HKEY_CURRENT_USER, false);
    regRoot(HKEY_LOCAL_MACHINE, false);
    if (SUCCEEDED(co)) CoUninitialize();
    return S_OK;
}
