// airman-capture: records what Windows plays and writes it to stdout as raw PCM
// (signed 16 bit, little endian, 44100 Hz, stereo) for AirMan's ffmpeg.
//
//   airman-capture --pid 1234   only the sound of this process and its children
//                               (Application Loopback, Windows 10 build 20348+ / 11)
//   airman-capture --device     everything the default output device plays
//                               (older Windows such as Server 2019)
//
// Silence is written while nothing plays, so the stream keeps real time. The
// program ends when stdout is closed or, with --pid, when that process ends.
// Only Windows' own audio APIs are used; build with build.cmd.

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <audioclient.h>
#include <endpointvolume.h>
#include <mmdeviceapi.h>
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

// From audioclientactivationparams.h (Windows SDK 10.0.20348+), not in older SDKs.
enum AirmanActivationType { ACTIVATION_TYPE_DEFAULT = 0, ACTIVATION_TYPE_PROCESS_LOOPBACK = 1 };
enum AirmanLoopbackMode { LOOPBACK_INCLUDE_TARGET_PROCESS_TREE = 0 };
struct AirmanLoopbackParams {
    DWORD TargetProcessId;
    AirmanLoopbackMode ProcessLoopbackMode;
};
struct AirmanActivationParams {
    AirmanActivationType ActivationType;
    AirmanLoopbackParams ProcessLoopbackParams;
};
static const wchar_t kProcessLoopbackDevice[] = L"VAD\\Process_Loopback";

static const DWORD kRate = 44100;
static const WORD kChannels = 2;
static const WORD kBytesPerFrame = kChannels * 2;

static void fail(const char* what, HRESULT hr) {
    fprintf(stderr, "airman-capture: %s failed (0x%08lx)\n", what, (unsigned long)hr);
    exit(2);
}

// Completion handler for ActivateAudioInterfaceAsync; must be agile (free-threaded).
class ActivateHandler : public IActivateAudioInterfaceCompletionHandler, public IAgileObject {
public:
    HANDLE done = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    HRESULT result = E_FAIL;
    IAudioClient* client = nullptr;

    STDMETHODIMP QueryInterface(REFIID riid, void** out) override {
        if (riid == __uuidof(IUnknown) || riid == __uuidof(IActivateAudioInterfaceCompletionHandler)) {
            *out = static_cast<IActivateAudioInterfaceCompletionHandler*>(this);
        } else if (riid == __uuidof(IAgileObject)) {
            *out = static_cast<IAgileObject*>(this);
        } else {
            *out = nullptr;
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs_); }
    STDMETHODIMP_(ULONG) Release() override {
        ULONG left = InterlockedDecrement(&refs_);
        if (left == 0) delete this;
        return left;
    }
    STDMETHODIMP ActivateCompleted(IActivateAudioInterfaceAsyncOperation* op) override {
        IUnknown* unknown = nullptr;
        HRESULT hr = op->GetActivateResult(&result, &unknown);
        if (SUCCEEDED(hr) && SUCCEEDED(result) && unknown) {
            result = unknown->QueryInterface(__uuidof(IAudioClient), (void**)&client);
        } else if (SUCCEEDED(result)) {
            result = hr;
        }
        if (unknown) unknown->Release();
        SetEvent(done);
        return S_OK;
    }

private:
    LONG refs_ = 1;
};

static IAudioClient* process_client(DWORD pid) {
    AirmanActivationParams params = {};
    params.ActivationType = ACTIVATION_TYPE_PROCESS_LOOPBACK;
    params.ProcessLoopbackParams.TargetProcessId = pid;
    params.ProcessLoopbackParams.ProcessLoopbackMode = LOOPBACK_INCLUDE_TARGET_PROCESS_TREE;
    PROPVARIANT prop = {};
    prop.vt = VT_BLOB;
    prop.blob.cbSize = sizeof(params);
    prop.blob.pBlobData = reinterpret_cast<BYTE*>(&params);

    ActivateHandler* handler = new ActivateHandler();
    IActivateAudioInterfaceAsyncOperation* op = nullptr;
    HRESULT hr = ActivateAudioInterfaceAsync(kProcessLoopbackDevice, __uuidof(IAudioClient), &prop,
                                             handler, &op);
    if (FAILED(hr)) fail("ActivateAudioInterfaceAsync", hr);
    WaitForSingleObject(handler->done, INFINITE);
    if (FAILED(handler->result)) fail("process loopback (needs Windows 10 build 20348+)", handler->result);
    IAudioClient* client = handler->client;
    op->Release();
    handler->Release();
    return client;
}

static IAudioClient* device_client() {
    IMMDeviceEnumerator* enumerator = nullptr;
    HRESULT hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                                  __uuidof(IMMDeviceEnumerator), (void**)&enumerator);
    if (FAILED(hr)) fail("MMDeviceEnumerator", hr);
    IMMDevice* device = nullptr;
    hr = enumerator->GetDefaultAudioEndpoint(eRender, eConsole, &device);
    if (FAILED(hr)) fail("default output device (is one set up?)", hr);
    IAudioClient* client = nullptr;
    hr = device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, (void**)&client);
    if (FAILED(hr)) fail("IAudioClient", hr);
    device->Release();
    enumerator->Release();
    return client;
}

// Windows applies its output volume before the program's sound reaches us, so a low
// volume makes the speakers quiet and grainy: tell AirMan's log.
static void report_volume() {
    IMMDeviceEnumerator* enumerator = nullptr;
    IMMDevice* device = nullptr;
    IAudioEndpointVolume* volume = nullptr;
    float level = 0;
    BOOL mute = FALSE;
    if (SUCCEEDED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                                   __uuidof(IMMDeviceEnumerator), (void**)&enumerator)) &&
        SUCCEEDED(enumerator->GetDefaultAudioEndpoint(eRender, eConsole, &device)) &&
        SUCCEEDED(device->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr, (void**)&volume)) &&
        SUCCEEDED(volume->GetMasterVolumeLevelScalar(&level)) && SUCCEEDED(volume->GetMute(&mute))) {
        fprintf(stderr, "airman-capture: Windows output volume %d%%%s\n", (int)(level * 100 + 0.5f),
                mute ? ", muted" : "");
    }
    if (volume) volume->Release();
    if (device) device->Release();
    if (enumerator) enumerator->Release();
}

static bool write_all(HANDLE out, const BYTE* data, DWORD size) {
    while (size) {
        DWORD written = 0;
        if (!WriteFile(out, data, size, &written, nullptr) || written == 0) return false;
        data += written;
        size -= written;
    }
    return true;
}

static bool write_silence(HANDLE out, const std::vector<BYTE>& silence, UINT32 frames) {
    unsigned long long left = (unsigned long long)frames * kBytesPerFrame;
    while (left) {
        DWORD chunk = (DWORD)min(left, (unsigned long long)silence.size());
        if (!write_all(out, silence.data(), chunk)) return false;
        left -= chunk;
    }
    return true;
}

int wmain(int argc, wchar_t** argv) {
    DWORD pid = 0;
    bool device = false;
    for (int i = 1; i < argc; ++i) {
        if (wcscmp(argv[i], L"--pid") == 0 && i + 1 < argc) {
            pid = wcstoul(argv[++i], nullptr, 10);
        } else if (wcscmp(argv[i], L"--device") == 0) {
            device = true;
        }
    }
    if (device == (pid != 0)) {
        fprintf(stderr, "usage: airman-capture --pid PID | --device\n");
        return 1;
    }
    HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (FAILED(hr)) fail("CoInitializeEx", hr);

    HANDLE target = nullptr;
    if (pid) {
        target = OpenProcess(SYNCHRONIZE, FALSE, pid);
        if (!target) fail("OpenProcess", HRESULT_FROM_WIN32(GetLastError()));
    }
    IAudioClient* client = pid ? process_client(pid) : device_client();

    WAVEFORMATEX format = {};
    format.wFormatTag = WAVE_FORMAT_PCM;
    format.nChannels = kChannels;
    format.nSamplesPerSec = kRate;
    format.wBitsPerSample = 16;
    format.nBlockAlign = kBytesPerFrame;
    format.nAvgBytesPerSec = kRate * kBytesPerFrame;
    // The device mixes in its own format; Windows converts to ours.
    DWORD flags = AUDCLNT_STREAMFLAGS_LOOPBACK;
    if (device) flags |= AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
    hr = client->Initialize(AUDCLNT_SHAREMODE_SHARED, flags, 2000000 /* 200 ms */, 0, &format, nullptr);
    if (FAILED(hr)) fail("IAudioClient::Initialize", hr);
    IAudioCaptureClient* capture = nullptr;
    hr = client->GetService(__uuidof(IAudioCaptureClient), (void**)&capture);
    if (FAILED(hr)) fail("IAudioCaptureClient", hr);
    hr = client->Start();
    if (FAILED(hr)) fail("IAudioClient::Start", hr);
    fprintf(stderr, "airman-capture: recording %s\n", pid ? "one program" : "the output device");
    report_volume();
    fflush(stderr);

    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    std::vector<BYTE> silence(kRate / 10 * kBytesPerFrame, 0);  // 100 ms
    LARGE_INTEGER freq, start, now;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&start);
    unsigned long long frames_out = 0;

    for (;;) {
        if (target && WaitForSingleObject(target, 0) == WAIT_OBJECT_0) break;
        UINT32 packet = 0;
        while (SUCCEEDED(capture->GetNextPacketSize(&packet)) && packet) {
            BYTE* data = nullptr;
            UINT32 frames = 0;
            DWORD state = 0;
            hr = capture->GetBuffer(&data, &frames, &state, nullptr, nullptr);
            if (FAILED(hr)) fail("GetBuffer", hr);
            bool ok = (state & AUDCLNT_BUFFERFLAGS_SILENT)
                ? write_silence(out, silence, frames)
                : write_all(out, data, frames * kBytesPerFrame);
            capture->ReleaseBuffer(frames);
            if (!ok) return 0;  // AirMan closed the pipe
            frames_out += frames;
        }
        // Windows sends nothing while nothing plays: fill in silence to keep real time.
        QueryPerformanceCounter(&now);
        unsigned long long due = (unsigned long long)((now.QuadPart - start.QuadPart) * kRate / freq.QuadPart);
        if (due > frames_out + kRate / 20) {
            UINT32 missing = (UINT32)min(due - frames_out, (unsigned long long)(kRate / 10));
            if (!write_silence(out, silence, missing)) return 0;
            frames_out += missing;
        }
        Sleep(10);
    }
    client->Stop();
    return 0;
}
