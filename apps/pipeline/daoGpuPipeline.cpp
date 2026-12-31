/*
 * daoGpuPipeline - run a chain of GPU stages in one process, one CUDA graph per frame.
 *
 * Replaces a chain of processes (daoCalIntensityNorm -> daoMvMGPU -> daoApplyGain
 * -> daoMvMGPU ...) connected by SHMs: the same SHMs are read and written, but
 * the whole chain is launched at once when the trigger SHM is updated, and
 * intermediate data stays on the GPU (make the intermediate SHMs GPU SHMs,
 * daoShmCreateGpu, mirrored if CPU tools read them). Every output SHM is still
 * published (cnt0, timestamp, semaphores) each frame, in stage order, after the
 * whole frame, and timestamped when published. With stage timestamps (-T, or
 * stageTimestamps: true) each is timestamped with the time its own data was ready
 * (the GPU clock after its stage) instead: about 10 us more per frame, for
 * measuring the latency of each stage.
 *
 * Usage: daoGpuPipeline -c <config.yaml> [-s <stage>] [-C <cpu>] [-T] [-W] [-P <spin_ns>] [-d <level>] -L
 *
 * -P copies the trigger SHM to the GPU packet by packet while it is written, when it
 * has a packet table (daoShmSetPartLayout, written with daoShmSetDataPart; whole frames
 * until it has one): each packet as soon as it is there, so that at the end of the
 * frame only its last packet is left to copy before the graph is launched (the whole
 * frame's copy, ~30 us for 600 KB, mostly done during the readout), once the frame is
 * published (its counters: the stages read them). For a host trigger
 * SHM copied to the GPU (hostAccess: copy); the stages still run on the whole frame.
 * spin_ns: how to wait for a packet, 0 sleep, -1 spin, N spin N ns then sleep (also
 * trigger: {..., part: spin_ns}). The loop's times then count from the last packet.
 *
 * -s N runs only stage N (0 = first) of the configuration, as its own process,
 * triggered by that stage's input SHM (on a semaphore of its own): one process per
 * stage, like the separate daoTools processes but on the GPU SHMs. Useful while
 * developing and tuning; the same configuration then runs as one pipeline.
 *
 * Configuration (YAML):
 *   device: 0                          # CUDA device (GPU SHMs must be on it)
 *   trigger: {shm: /tmp/pyrIm.im.shm}  # waits on a semaphore of its own (sem: N forces one);
 *                                      # wait: spin polls its cnt0 instead (as -W): about 5 us
 *                                      # sooner, for a CPU core busy all the time (pin it, -C);
 *                                      # part: spin_ns copies it by packets (as -P spin_ns)
 *   hostAccess: copy                   # host SHMs: copied through a GPU buffer each frame
 *                                      # (one DMA transfer, default), or map: mapped into the
 *                                      # GPU (zero copy: kernels fetch only what they use,
 *                                      # faster only for a stage reading a small part)
 *   stageTimestamps: false             # true: each output timestamped when its data was
 *                                      # ready (as -T), about 10 us more per frame
 *   stages:                            # in order; each is the daoTools app of that name
 *     # pixels
 *     - pixelCalibrate:   {in: ..., ff: ..., bg: ..., out: ...}
 *     - calIntensityNorm: {in: ..., ff: ..., bg: ..., ref: ..., validPix: ..., illumPix: ..., out: ...}
 *     - calIntensity:     {in: ..., ff: ..., bg: ..., ref: ..., validPix: ..., illumPix: ..., out: ...}
 *     - pixelExtract:     {in: ..., mask: ..., out: ...}
 *     - pixelSubstractExtract:          {in: ..., sub: ..., mask: ..., out: ..., norm: ...}  # norm optional
 *     - pixelSubstractExtractNorm:      {in: ..., sub: ..., mask: ..., out: ...}
 *     - pixelSubstractExtractNormImage: {in: ..., sub: ..., mask: ..., out: ...}
 *     - descrambleOcam2:  {in: ..., lut: ..., out: ..., binning: 1}
 *     # Shack-Hartmann
 *     - centroid:            {in: ..., ref: ..., threshold: ..., out: ..., subaSize: 20, nbSuba: 52}
 *     - centroidRelative:    {in: ..., ref: ..., threshold: ..., out: ..., subaSize: 20, nbSuba: 52}
 *     - centroidRelativeRef: {in: ..., subApCentre: ..., ref: ..., threshold: ..., out: ...,
 *                             subaSize: 20, nbSuba: 52}
 *     - centroidCorrelation:    {in: ..., subApCentre: ..., refImage: ..., threshold: ..., out: ...,
 *                                subaSize: 20, nbSuba: 52, searchRange: 5, alpha: 0}
 *     - centroidCorrelationFFT: {in: ..., subApCentre: ..., refImage: ..., threshold: ..., out: ...,
 *                                subaSize: 20, nbSuba: 52, alpha: 0}
 *       every centroid stage also takes minFlux: ... (optional): a 1-value SHM; a
 *       sub-aperture with less light (sum of its raw pixels) gets cx, cy = 0
 *     - centroidWindows: {in: ..., table: ..., refImage: ..., threshold: ..., out: ...,
 *                         method: correlation, peak: parabola}           # minFlux optional
 *       analysis windows (an extended object, one or several directions): table = one row
 *       of 9 per window (daoTools.h DAO_WINDOW_*); method correlation | correlationNormalized
 *       | cog (no refImage); peak max | parabola | barycenter | barycenterThreshold |
 *       barycenterThresholdWeighted | barycenterThresholdHistogram | barycenterThresholdFraction
 *       (every value weighted by max(value - f max, 0); f per window in peakThreshold: ...,
 *       one float per window)
 *     # vectors
 *     - mvm:       {in: ..., matrix: ..., out: ...}
 *     - applyGain: {in: ..., gain: ..., out: ..., modal: false}
 *     - leakyIntegrator: {in: ..., out: ..., loop: ..., gain: ..., leak: ...,
 *                         enable: ..., offset: ..., modal: false, keepPiston: false, clip: 10}
 *       daoLeakyIntegrator; enable and offset optional. The output is the state: keep it
 *       a GPU SHM (mirrored if CPU tools read it). keepPiston: true on modes (the mean
 *       is only removed from actuator commands).
 *     - slice:     {in: ..., out: ..., offset: 0, count: n}      # count: default the size of out
 *     # after the GPU stages, on the host
 *     - combine:   {out: /tmp/dmCmd.im.shm, channels: [/tmp/dmCmd00.im.shm, /tmp/dmCmd01.im.shm]}
 *       daoShmCombiner: out = the sum of the channels (daoShmCombine), host SHMs, each
 *       read as it is after the frame (the others written by other processes); nb: N
 *       instead of channels: <out>00 .. <out>NN, as daoShmCombiner -S <out> N. Run by
 *       the loop thread once the frame's outputs are published (e.g. the M2A's output,
 *       a host SHM, as channel 00): the DM command without waking another process.
 *       Silent with the stage writing one of its channels (the first such); cnt2 from
 *       that channel, else from the first. Last in the list; not with -s
 *       first: true (default false), when the last stage writes one of the channels: only
 *       what the command needs is done before it. The other outputs are copied to the host
 *       and published after it, the last stage's included, in the order of the stages.
 *       clip: c, sum: <SHM> (float): out is within +-c, the sum itself goes to the SHM sum: what
 *       modalFilter's command must be, its anti-windup needs what is beyond the limit.
 *
 * Stage types from other libraries (see daoGpuStages.h, daoGpuRegisterStage):
 *   plugins: [/path/to/libmyStages.so]    # each exports daoGpuPluginRegister()
 *
 * Parameter SHMs (ff, bg, ref, masks, matrix, gain, ...) are reloaded to the GPU
 * when their cnt0 changes, between frames: the frame waits for the copy (about 12 ms
 * for a 200 MB matrix, 10 frames at 800 Hz). With
 *   paramUpload: async                 # (default: sync)
 * a parameter of 1 MB or more is copied in the background instead, into a second GPU
 * buffer, while the frames go on with the old values; the first frame after the copy
 * uses the new ones (the graph captured again before it, about 0.1 ms once). The copy
 * goes 1 MB at a time, one piece after each published frame, out of the frames' way.
 * Twice the GPU memory for those parameters; smaller ones are still copied between frames.
 *
 * A stage can be silent for a frame (e.g. a disabled integrator): its output is not
 * published. A stage whose input comes from a silent stage is silent too, and is not
 * run: an M2A after a disabled integrator leaves its output SHM alone (another
 * process may be writing it).
 */
#include <yaml-cpp/yaml.h>
#include <cuda_runtime.h>
#include <dlfcn.h>
#include <signal.h>
#include <string.h>
#include <time.h>
#include <algorithm>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>
#include "dao.h"
extern "C" {
#include "daoTools.h"      /* C header without extern "C" guards */
}
#include "daoGpuStages.h"

static volatile sig_atomic_t stop = 0;
static void onSignal(int) { stop = 1; }

static double nowUs()
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e6 + t.tv_nsec * 1e-3;
}

static inline void cpuRelax()
{
#if defined(__x86_64__) || defined(__i386__)
    __builtin_ia32_pause();
#elif defined(__aarch64__)
    __asm__ volatile("yield");
#endif
}

/* -W / trigger.wait: spin: wait for the next frame of shm by polling its cnt0, written
 * right after its timestamp, instead of a semaphore: no wake-up by the kernel (about
 * 5 us on the Ekarus RTC), for a CPU core busy all the time. *last: the cnt0 of the
 * last frame seen. DAO_SUCCESS, or DAO_TIMEOUT after `seconds` or on a signal. */
static int spinWait(IMAGE *shm, uint64_t *last, double seconds)
{
    volatile IMAGE_METADATA *md = (volatile IMAGE_METADATA *) shm->md;
    double until = nowUs() + seconds * 1e6;
    for (unsigned i = 1;; i++) {
        uint64_t c = md[md[0].fifo_last_written].cnt0;
        if (c != *last) {
            *last = c;
            return DAO_SUCCESS;
        }
        cpuRelax();
        if ((i & 4095) == 0 && (stop || nowUs() > until))
            return DAO_TIMEOUT;
    }
}

/* combine: daoShmCombiner after the GPU stages, on the host: out = the sum of the
 * channels (daoShmCombine), host SHMs, after the frame's outputs are published. */
struct HostCombine {
    IMAGE *out = nullptr, *in = nullptr;                      // in: the channel it follows (cnt2)
    IMAGE *sum = nullptr;                                     // clip: the sum before it, else null
    float clip = 0;
    std::vector<IMAGE *> chans;
    long n = 0;
    int producer = -1;                                        // the stage writing in, or -1
};

struct Pipeline {
    int device = 0;
    std::string triggerName;
    int triggerSem = DAO_SEM_AUTO;                            // trigger.sem: a fixed semaphore
    bool triggerSpin = false;                                 // trigger.wait: spin (-W): poll cnt0
    bool part = false;                                        // -P / trigger.part: by packets
    int64_t partSpinNs = 0;                                   // how to wait for a packet
    daoGpuPort *partPort = nullptr;                           // -P: the trigger, copied by packets
    int mapHost = 0;                                          // hostAccess: copy (default) | map
    int onlyStage = -1;                                       // -s: run only this stage
    std::map<std::string, IMAGE *> shms;                     // every opened SHM
    std::map<std::string, std::unique_ptr<daoGpuPort>> ports; // data SHMs
    std::vector<daoGpuStage *> stages;
    std::vector<daoGpuPort *> uploads;                        // host SHMs read from outside
    std::vector<daoGpuPort *> outputs;                        // in stage order
    std::vector<int> producer;                                // stage writing each stage's input, or -1
    std::vector<char> upstream;                               // its input was published this frame: run it
    std::vector<char> pub;                                    // its output is published this frame
    std::vector<HostCombine> combines;                        // after the stages, on the host
    bool commandFirst = false;                                // combine.first: before the other outputs

    IMAGE *shm(const std::string &name)
    {
        auto it = shms.find(name);
        if (it != shms.end())
            return it->second;
        IMAGE *im = (IMAGE *) calloc(1, sizeof(IMAGE));
        if (daoShmOpen(name.c_str(), im) != DAO_SUCCESS)
            throw std::runtime_error("cannot open " + name);
        shms[name] = im;
        return im;
    }

    /* map < 0: hostAccess; 0: copy (for scattered reads, slow over PCIe) */
    daoGpuPort *port(const std::string &name, int map = -1)
    {
        auto it = ports.find(name);
        if (it != ports.end())
            return it->second.get();
        std::unique_ptr<daoGpuPort> p(new daoGpuPort);
        if (!daoGpuPortInit(p.get(), shm(name), map < 0 ? mapHost : map))
            throw std::runtime_error("cannot use " + name + " on the GPU");
        return (ports[name] = std::move(p)).get();
    }
};

static std::string need(const YAML::Node &n, const char *key, const std::string &stage)
{
    if (!n[key])
        throw std::runtime_error(stage + ": missing '" + key + "'");
    return n[key].as<std::string>();
}

template <typename T>
static T num(const YAML::Node &n, const char *key, const std::string &stage, const T *dflt = nullptr)
{
    if (!n[key]) {
        if (dflt)
            return *dflt;
        throw std::runtime_error(stage + ": missing '" + key + "'");
    }
    return n[key].as<T>();
}

/* Arguments of a plugin stage: its YAML keys and the pipeline's SHMs / ports. */
struct PluginArgs {
    Pipeline *p;
    YAML::Node node;
    std::map<std::string, std::string> values;            // keeps the returned strings alive
};

static const char *pluginValue(void *ctx, const char *key)
{
    PluginArgs *a = (PluginArgs *) ctx;
    if (!a->node[key])
        return nullptr;
    std::string v = a->node[key].IsScalar() ? a->node[key].as<std::string>() : YAML::Dump(a->node[key]);
    return (a->values[key] = v).c_str();
}

static IMAGE *pluginShm(void *ctx, const char *key)
{
    const char *name = pluginValue(ctx, key);
    try {
        return name ? ((PluginArgs *) ctx)->p->shm(name) : nullptr;
    } catch (const std::exception &e) {
        daoError("%s\n", e.what());
        return nullptr;
    }
}

static daoGpuPort *pluginPort(void *ctx, const char *key)
{
    const char *name = pluginValue(ctx, key);
    try {
        return name ? ((PluginArgs *) ctx)->p->port(name) : nullptr;
    } catch (const std::exception &e) {
        daoError("%s\n", e.what());
        return nullptr;
    }
}

/* Load the configuration's plugins: each registers its stage types. */
static void loadPlugins(const YAML::Node &cfg)
{
    if (!cfg["plugins"])
        return;
    for (const auto &item : cfg["plugins"]) {
        std::string path = item.as<std::string>();
        void *h = dlopen(path.c_str(), RTLD_NOW | RTLD_GLOBAL);
        if (!h)
            throw std::runtime_error("plugin " + path + ": " + dlerror());
        auto reg = (void (*)(void)) dlsym(h, "daoGpuPluginRegister");
        if (!reg)
            throw std::runtime_error("plugin " + path + ": no daoGpuPluginRegister()");
        reg();
        daoInfo("plugin %s loaded\n", path.c_str());
    }
}

/* combine's channels: channels: [..], or nb: N for <out>00 .. <out>NN (daoShmCombiner -S <out> N) */
static std::vector<std::string> combineChannels(const YAML::Node &a, const std::string &out)
{
    std::vector<std::string> names;
    if (a["channels"]) {
        if (a["nb"])
            throw std::runtime_error("combine: channels or nb, not both");
        for (const auto &c : a["channels"])
            names.push_back(c.as<std::string>());
    } else if (a["nb"]) {
        int nb = a["nb"].as<int>();
        if (nb < 1 || nb > DAO_MAX_COMBINE_CHANNELS)
            throw std::runtime_error("combine: nb 1 to " + std::to_string(DAO_MAX_COMBINE_CHANNELS));
        for (int k = 0; k < nb; k++) {
            char id[16], name[DAO_SHM_NAME_LEN];
            snprintf(id, sizeof id, "%02d", k);
            if (daoToolsInsertShmNamePrefixN(out.c_str(), id, name, sizeof name) != DAO_SUCCESS)
                throw std::runtime_error("combine: " + out + " is not a <name>.im.shm");
            names.push_back(name);
        }
    } else
        throw std::runtime_error("combine: missing 'channels' (or 'nb')");
    if (names.empty() || names.size() > DAO_MAX_COMBINE_CHANNELS)
        throw std::runtime_error("combine: 1 to " + std::to_string(DAO_MAX_COMBINE_CHANNELS) + " channels");
    return names;
}

/* a combine step: host SHMs only; it follows the first channel a stage writes, else the first */
static HostCombine makeCombine(Pipeline &p, const YAML::Node &a)
{
    HostCombine c;
    c.out = p.shm(need(a, "out", "combine"));
    for (const std::string &name : combineChannels(a, c.out->name)) {
        IMAGE *im = p.shm(name);
        if (im == c.out)
            throw std::runtime_error("combine: " + name + " is the output");
        c.chans.push_back(im);
    }
    c.n = (long) c.out->md[0].size[0] * c.out->md[0].size[1];   // as daoShmCombiner
    if (!a["clip"] != !a["sum"])
        throw std::runtime_error("combine: clip and sum go together");
    if (a["clip"]) {
        c.clip = num<float>(a, "clip", "combine");
        c.sum = p.shm(need(a, "sum", "combine"));
        if (!(c.clip > 0) || c.out->md[0].atype != _DATATYPE_FLOAT || c.sum == c.out
            || std::count(c.chans.begin(), c.chans.end(), c.sum))
            throw std::runtime_error("combine: clip above 0, float SHMs, and a sum of its own");
    }
    std::vector<IMAGE *> all = c.chans;
    all.push_back(c.out);
    if (c.sum)
        all.push_back(c.sum);
    for (IMAGE *im : all) {
        if (daoShmIsGpu(im))
            throw std::runtime_error(std::string("combine: ") + im->name
                                     + " is a GPU SHM: combine runs on the host (host SHMs only)");
        if (im->md[0].atype != c.out->md[0].atype || (long) im->md[0].nelement < c.n)
            throw std::runtime_error(std::string("combine: ") + im->name + " has not the type and size of "
                                     + c.out->name);
    }
    c.in = c.chans[0];
    for (IMAGE *im : c.chans) {
        for (size_t k = 0; k < p.outputs.size(); k++)
            if (p.outputs[k]->shm == im)
                c.producer = (int) k;
        if (c.producer >= 0) {
            c.in = im;
            break;
        }
    }
    daoInfo("combine: %zu channels -> %s (on the host, after the GPU stages)\n", c.chans.size(), c.out->name);
    return c;
}

static void build(Pipeline &p, const YAML::Node &cfg)
{
    std::set<daoGpuPort *> produced;
    int index = -1;
    for (const auto &item : cfg["stages"]) {
        if (!item.IsMap() || item.size() != 1)
            throw std::runtime_error("each stage is a map with one key (the stage type)");
        if (p.onlyStage >= 0 && ++index != p.onlyStage)
            continue;
        std::string type = item.begin()->first.as<std::string>();
        YAML::Node a = item.begin()->second;
        if (type == "combine") {                         // a host step after the GPU stages
            if (p.onlyStage >= 0)
                throw std::runtime_error("combine runs in the whole pipeline only (else daoShmCombiner)");
            const bool no = false;
            p.combines.push_back(makeCombine(p, a));
            if (num<bool>(a, "first", type, &no)) {
                if (p.combines.size() > 1 || p.combines[0].producer != (int) p.stages.size() - 1)
                    throw std::runtime_error("combine: first needs one combine, of the last stage's output");
                p.commandFirst = true;
            }
            continue;
        }
        if (!p.combines.empty())
            throw std::runtime_error(type + ": after a combine (combine steps run after every GPU stage: "
                                     "put them last)");
        if (p.onlyStage >= 0)                            // one stage: triggered by its own input
            p.triggerName = need(a, "in", type);
        auto shm = [&](const char *key) { return p.shm(need(a, key, type)); };
        auto optShm = [&](const char *key) { return a[key] ? shm(key) : (IMAGE *) nullptr; };
        const int one = 1;
        const float zero = 0.f;
        const bool no = false;
        // the descrambler reads the raw frame in scattered order: copy it in whole
        daoGpuPort *in = p.port(need(a, "in", type), type == "descrambleOcam2" ? 0 : -1);
        daoGpuPort *out = p.port(need(a, "out", type));
        daoGpuStage *s = nullptr;
        if (type == "pixelCalibrate")
            s = daoGpuPixelCalibrateCreate(in, shm("ff"), shm("bg"), out);
        else if (type == "calIntensityNorm")
            s = daoGpuCalIntensityNormCreate(in, shm("ff"), shm("bg"), shm("ref"), shm("validPix"),
                                             shm("illumPix"), out);
        else if (type == "calIntensity")
            s = daoGpuCalIntensityCreate(in, shm("ff"), shm("bg"), shm("ref"), shm("validPix"), shm("illumPix"),
                                         out);
        else if (type == "pixelExtract")
            s = daoGpuPixelExtractCreate(in, shm("mask"), out);
        else if (type == "pixelSubstractExtract")
            s = daoGpuPixelSubstractExtractCreate(in, shm("sub"), shm("mask"), a["norm"] ? shm("norm") : nullptr,
                                                  out);
        else if (type == "pixelSubstractExtractNorm")
            s = daoGpuPixelSubstractExtractNormCreate(in, shm("sub"), shm("mask"), out);
        else if (type == "pixelSubstractExtractNormImage")
            s = daoGpuPixelSubstractExtractNormImageCreate(in, shm("sub"), shm("mask"), out);
        else if (type == "descrambleOcam2")
            s = daoGpuDescrambleOcam2Create(in, shm("lut"), num<int>(a, "binning", type, &one), out);
        else if (type == "centroid")
            s = daoGpuCentroidCreate(in, shm("ref"), shm("threshold"), optShm("minFlux"), num<int>(a, "subaSize", type),
                                     num<int>(a, "nbSuba", type), out);
        else if (type == "centroidRelative")
            s = daoGpuCentroidRelativeCreate(in, shm("ref"), shm("threshold"), optShm("minFlux"),
                                             num<int>(a, "subaSize", type),
                                             num<int>(a, "nbSuba", type), out);
        else if (type == "centroidRelativeRef")
            s = daoGpuCentroidRelativeRefCreate(in, shm("subApCentre"), shm("ref"), shm("threshold"), optShm("minFlux"),
                                                num<int>(a, "subaSize", type), num<int>(a, "nbSuba", type), out);
        else if (type == "centroidCorrelation")
            s = daoGpuCentroidCorrelationCreate(in, shm("subApCentre"), shm("refImage"), shm("threshold"),
                                                optShm("minFlux"),
                                                num<int>(a, "subaSize", type), num<int>(a, "nbSuba", type),
                                                num<int>(a, "searchRange", type), num<float>(a, "alpha", type, &zero),
                                                out);
        else if (type == "centroidCorrelationFFT")
            s = daoGpuCentroidCorrelationFFTCreate(in, shm("subApCentre"), shm("refImage"), shm("threshold"),
                                                   optShm("minFlux"),
                                                   num<int>(a, "subaSize", type), num<int>(a, "nbSuba", type),
                                                   num<float>(a, "alpha", type, &zero), out);
        else if (type == "centroidWindows") {
            static const std::map<std::string, int> methods = {
                {"correlation", 0}, {"cog", 1}, {"correlationNormalized", 2}};
            static const std::map<std::string, int> peaks = {
                {"max", 0}, {"parabola", 1}, {"barycenter", 2}, {"barycenterThreshold", 3},
                {"barycenterThresholdWeighted", 4}, {"barycenterThresholdHistogram", 5},
                {"barycenterThresholdFraction", 6}};
            std::string m = a["method"] ? a["method"].as<std::string>() : "correlation";
            std::string k = a["peak"] ? a["peak"].as<std::string>() : (m == "cog" ? "barycenterThreshold" : "parabola");
            if (!methods.count(m) || !peaks.count(k))
                throw std::runtime_error(type + ": method correlation | correlationNormalized | cog, peak max | "
                                         "parabola | barycenter | barycenterThreshold | barycenterThresholdWeighted | "
                                         "barycenterThresholdHistogram | barycenterThresholdFraction");
            const int peak = peaks.at(k);
            s = daoGpuCentroidWindowsCreate(in, shm("table"), optShm("refImage"), shm("threshold"),
                                            peak == 6 ? shm("peakThreshold") : optShm("peakThreshold"),
                                            optShm("minFlux"), methods.at(m), peak, out);
        }
        else if (type == "mvm")
            s = daoGpuMvmCreate(in, shm("matrix"), out);
        else if (type == "applyGain")
            s = daoGpuApplyGainCreate(in, shm("gain"), out, num<bool>(a, "modal", type, &no));
        else if (type == "leakyIntegrator") {
            const float clip = 10.f;                     // daoLeakyIntegrator's default
            s = daoGpuLeakyIntegratorCreate(in, shm("loop"), shm("gain"), shm("leak"), optShm("enable"),
                                            optShm("offset"), num<bool>(a, "modal", type, &no),
                                            num<bool>(a, "keepPiston", type, &no), num<float>(a, "clip", type, &clip),
                                            out);
        }
        else if (type == "modalFilter") {
            const float limit = 1.f;
            // one process per stage: the DM command is not yet this frame's, no anti-windup
            s = daoGpuModalFilterCreate(in, shm("loop"), shm("gain"), shm("leak"), shm("ctrlA"), shm("ctrlB"),
                                        shm("advanced"), optShm("offset"), p.onlyStage < 0 ? optShm("command") : nullptr,
                                        optShm("c2m"), num<float>(a, "limit", type, &limit), optShm("m2c"),
                                        p.onlyStage < 0 ? optShm("truncate") : nullptr, out);
        }
        else if (type == "slice") {
            const long zero = 0, all = -1;
            s = daoGpuSliceCreate(in, num<long>(a, "offset", type, &zero), num<long>(a, "count", type, &all), out);
        } else if (daoGpuStageFactory factory = daoGpuFindStage(type.c_str())) {
            PluginArgs pa{&p, a, {}};
            daoGpuStageArgs args{type.c_str(), &pa, pluginValue, pluginShm, pluginPort};
            s = factory(&args);
        } else
            throw std::runtime_error("unknown stage type '" + type + "' (a plugin missing under plugins:?)");
        if (!s)
            throw std::runtime_error(type + ": could not be created");
        // a host SHM read before any stage wrote it comes from outside: upload it each frame
        if (!produced.count(in) && !in->onGpu && !in->mapped)
            p.uploads.push_back(in);
        int from = -1;                                   // the last stage before this one writing its input
        for (size_t k = 0; k < p.outputs.size(); k++)
            if (p.outputs[k] == in)
                from = (int) k;
        p.producer.push_back(from);
        produced.insert(out);
        p.stages.push_back(s);
        p.outputs.push_back(out);
    }
    if (p.stages.empty())
        throw std::runtime_error(p.onlyStage >= 0 ? "no stage " + std::to_string(p.onlyStage) : "no stages");
    p.upstream.assign(p.stages.size(), 1);
    p.pub.assign(p.stages.size(), 1);
}

/* Which stages run and publish this frame (after the stages' update): a stage is
 * published if it says so and its input's stage was published; it runs if its
 * input's stage was published. */
static void decidePublish(Pipeline &p)
{
    for (size_t k = 0; k < p.stages.size(); k++) {
        int from = p.producer[k];
        p.upstream[k] = from < 0 || p.pub[from];
        p.pub[k] = p.upstream[k] && daoGpuStagePublishes(p.stages[k]);
    }
}

/* Per-step GPU timing (DAO_GPU_PIPELINE_PROFILE=1): no graph, events between steps. */
struct Profile {
    bool on = false;
    std::vector<cudaEvent_t> ev;
    std::vector<std::string> names;
    std::vector<double> acc;
    long frames = 0;
    size_t i = 0;
    void mark(cudaStream_t st, const std::string &name)
    {
        if (!on)
            return;
        if (i >= ev.size()) {
            cudaEvent_t e;
            cudaEventCreate(&e);
            ev.push_back(e);
            names.push_back(name);
            acc.push_back(0);
        }
        cudaEventRecord(ev[i++], st);
    }
    void collect()                                  // after the stream is synchronised
    {
        for (size_t k = 1; k < i; k++) {
            float ms = 0;
            cudaEventElapsedTime(&ms, ev[k - 1], ev[k]);
            acc[k] += ms * 1e3;
        }
        frames++;
        i = 0;
    }
    std::string report()
    {
        std::string r;
        char buf[128];
        for (size_t k = 1; k < names.size(); k++) {
            snprintf(buf, sizeof buf, " %s %.1f", names[k].c_str(), acc[k] / frames);
            r += buf;
            acc[k] = 0;
        }
        frames = 0;
        return r;
    }
};
static Profile prof;

/* Copies of intermediate results to the host (mirrors of GPU SHMs, host SHMs read
 * by the next stage from the host) run on a side stream, in parallel with the next
 * stages: they delay only the publishing, not the chain. */
struct SideCopies {
    cudaStream_t st = nullptr;
    std::vector<cudaEvent_t> ready;                   // one per stage
    cudaEvent_t done = nullptr;
};
static SideCopies side;

/* When each output was really written: the GPU clock after its stage (and its copy to
 * the host), compared after the frame with the GPU clock at its end. The outputs are
 * published after the whole frame, each with the time its own data was ready, not the
 * time of publishing (the same for all of them).
 * The stamps run on a branch of their own, so they never delay the next stage (timing
 * events in the graph cost about 2.5 us each, a stamp in the chain about 1.5 us); the
 * branch joins the chain at the end of the frame. Still about 10 us per frame on the
 * Ekarus chain: off unless asked for, every output then stamped when published. */
enum { STAMP_NONE, STAMP_BRANCH, STAMP_END };
struct Stamps {
    bool on = false;                                  // -T / stageTimestamps
    cudaStream_t st = nullptr;                        // the branch
    std::vector<cudaEvent_t> ready;                   // one per stage: the branch waits on it
    cudaEvent_t joined = nullptr;                     // the chain waits for the branch
    volatile unsigned long long *host = nullptr;      // GPU ns per stage, then the end (mapped)
    unsigned long long *dev = nullptr;
    std::vector<char> how;                            // STAMP_*, per stage, in this frame's work
    bool anyBranch = false;
    bool end = false;                                 // the end stamp is in this frame's work
    void atEnd(size_t k) { how[k] = on ? STAMP_END : STAMP_NONE; }   // nothing after it
    void record(size_t k, cudaStream_t from)          // after the work on from
    {
        if (!on)
            return;
        cudaEventRecord(ready[k], from);
        cudaStreamWaitEvent(st, ready[k], 0);
        daoGpuStampTime(dev + k, st);
        bool ok = cudaGetLastError() == cudaSuccess;  // never left for the next stage to report
        how[k] = ok ? STAMP_BRANCH : STAMP_NONE;
        anyBranch = anyBranch || ok;
    }
};
static Stamps stamps;

static int64_t realtimeNs()
{
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    return (int64_t) t.tv_sec * 1000000000LL + t.tv_nsec;
}

static bool needsCopyOut(const daoGpuPort *o) { return (!o->onGpu && !o->mapped) || o->mirror; }

/* Everything one frame does on the GPU, in order (captured once as a graph). */
static bool enqueueFrame(Pipeline &p, cudaStream_t st)
{
    prof.mark(st, "start");
    for (daoGpuPort *u : p.uploads)
        if (u != p.partPort)                             // -P: copied by packets, outside the graph
            daoGpuPortUpload(u, st);
    if (!p.uploads.empty())
        prof.mark(st, "upload");
    bool anySide = false;
    std::fill(stamps.how.begin(), stamps.how.end(), STAMP_NONE);
    stamps.anyBranch = false;
    for (size_t k = 0; k < p.stages.size(); k++) {
        daoGpuStage *s = p.stages[k];
        if (!p.upstream[k])                              // its input's stage is silent: nothing new
            continue;
        if (!daoGpuStageRun(s, st))
            return false;
        prof.mark(st, daoGpuStageName(s));
        daoGpuPort *o = daoGpuStageOutput(s);
        if (!p.pub[k])                                   // not published this frame: host SHM left alone
            continue;
        bool last = k + 1 == p.stages.size();
        if (p.commandFirst && !last)                     // copied after the command (copyOutputs)
            continue;
        if (!needsCopyOut(o)) {                          // written in place: ready now
            if (last)
                stamps.atEnd(k);
            else
                stamps.record(k, st);
            continue;
        }
        if (last || prof.on) {                       // nothing left to overlap with
            daoGpuPortDownload(o, st);
            prof.mark(st, "copyOut");
            if (last)
                stamps.atEnd(k);
            else
                stamps.record(k, st);
        } else {                                     // copy while the next stages run
            cudaEventRecord(side.ready[k], st);
            cudaStreamWaitEvent(side.st, side.ready[k], 0);
            daoGpuPortDownload(o, side.st);
            stamps.record(k, side.st);
            anySide = true;
        }
    }
    if (anySide) {                                   // publish only once every copy is done
        cudaEventRecord(side.done, side.st);
        cudaStreamWaitEvent(st, side.done, 0);
    }
    stamps.end = false;                              // if not, publish() stamps "now"
    if (stamps.on) {
        daoGpuStampTime(stamps.dev + p.stages.size(), st);
        stamps.end = cudaGetLastError() == cudaSuccess;
    }
    if (stamps.anyBranch) {                          // the frame ends once every stamp is written
        cudaEventRecord(stamps.joined, stamps.st);
        cudaStreamWaitEvent(st, stamps.joined, 0);
    }
    return true;
}

/* commandFirst: the copies left out of the frame by enqueueFrame */
static bool copyOutputs(Pipeline &p, cudaStream_t st)
{
    for (size_t k = 0; k + 1 < p.stages.size(); k++)
        if (p.pub[k] && needsCopyOut(p.outputs[k]))
            daoGpuPortDownload(p.outputs[k], st);
    return cudaStreamSynchronize(st) == cudaSuccess;
}

/* The cnt2 stage k's output gets in publish(), known before it */
static uint64_t outputCnt2(const Pipeline &p, int k)
{
    long long cnt2 = daoGpuStageOutputCnt2(p.stages[k]);
    if (cnt2 < 0)                                        // the stage keeps it
        return p.outputs[k]->shm->md[0].cnt2;
    return p.producer[k] < 0 ? (uint64_t) cnt2 : outputCnt2(p, p.producer[k]);
}

/* The DM command, without another process */
static void combine(Pipeline &p)
{
    for (HostCombine &c : p.combines) {
        if (c.producer >= 0 && !p.pub[c.producer])       // its channel's stage is silent
            continue;
        c.out->md[0].cnt2 = p.commandFirst ? outputCnt2(p, c.producer) : c.in->md[0].cnt2;
        if ((c.sum ? daoToolsShmCombineClip(c.chans.data(), c.sum, c.out, (int) c.chans.size(), (int) c.n, c.clip)
                   : daoShmCombine(c.chans.data(), c.out, (int) c.chans.size(), (int) c.n)) == DAO_ERROR)
            daoError("combine: %s failed\n", c.out->name);
    }
}

/* tEnd: CLOCK_REALTIME (ns) right after the frame's synchronisation, i.e. at the end
 * stamp (later by the synchronisation's wake-up, about a us). */
static void publish(Pipeline &p, int64_t tEnd)
{
    for (size_t k = 0; k < p.stages.size(); k++) {
        daoGpuStage *s = p.stages[k];
        if (!p.pub[k])                                   // the stage skips this frame
            continue;
        IMAGE *out = daoGpuStageOutput(s)->shm;
        long long cnt2 = daoGpuStageOutputCnt2(s);
        if (cnt2 >= 0)
            out->md[0].cnt2 = (uint64_t) cnt2;
        if (stamps.how[k] == STAMP_NONE || !stamps.end) {
            daoShmSetDataPartFinalize(out);              // no stamp: stamped now
            continue;
        }
        int64_t ns = 0;                                  // from its data ready to the frame's end
        if (stamps.how[k] == STAMP_BRANCH)
            ns = (int64_t) (stamps.host[p.stages.size()] - stamps.host[k]);
        daoShmSetDataPartFinalizeAt(out, tEnd - (ns > 0 ? ns : 0));   // cnt0, timestamp, semaphores
    }
}

/* -P: the trigger SHM copied to the GPU packet by packet while it is written (its
 * packet table, daoShmSetPartLayout), each packet as soon as it is there: at the end
 * of the frame only its last packet is left to copy before the graph is launched.
 * The trigger's whole-frame copy is then left out of the graph, and done before the
 * launch when the trigger has no packet table (whole frames until it has one). */
struct PartTrigger {
    daoToolsPartReader r;
    bool on = false;                                 // reading by packets now
    size_t esize = 0;
    long frames = 0, lost = 0;
    uint64_t startCnt0 = 0;                          // the trigger's cnt0 at the frame's first packet
    int64_t delta = 0;                               // cnt0 once a frame is published - its packets' frame
    bool deltaKnown = false;                         // (constant for a writer: learnt once)
    bool unpublishedSaid = false;

    /* 1: the trigger has a packet table: read by packets (from its next frame) */
    bool start(Pipeline &p, IMAGE *trigger)
    {
        if (!p.partPort || on || trigger->md[0].partCount == 0
            || daoToolsPartReaderInit(&r, trigger, p.partSpinNs) != DAO_SUCCESS)
            return on;
        esize = daoToolsTypeSize(trigger->md[0].atype);
        deltaKnown = false;
        on = true;
        daoInfo("%s has a packet table (%u packets): copied to the GPU packet by packet\n", trigger->name,
                (unsigned) trigger->md[0].partCount);
        return true;
    }

    /* After the last packet, until the writer has published the frame (its cnt0, cnt2,
     * timestamp: daoShmSetDataPartFinalize, right after its last packet): the stages
     * read them before the graph (e.g. the frame number to wait for), and would see the
     * previous frame's. The frame is published when cnt0 reaches its packets' frame
     * number + delta (learnt on the first frame: then a cnt0 past the one at its first
     * packet), so a frame already published (this loop late) is not waited for. 1 ms
     * at most (a writer that does not publish, or restarted: said once, learnt again).
     * Waits as for the packets (spin_ns): 0 sleeps 2 us at a time, -1 spins, N spins N ns
     * then sleeps (a real-time loop spinning on the writer's core would keep it from
     * publishing). */
    void waitPublished(IMAGE *trigger, int64_t spinNs)
    {
        volatile IMAGE_METADATA *md = (volatile IMAGE_METADATA *) trigger->md;
        int64_t target = deltaKnown ? (int64_t) r.frame + delta : (int64_t) startCnt0 + 1;
        double t0 = nowUs(), until = t0 + 1000.0, spinUntil = spinNs < 0 ? until : t0 + spinNs * 1e-3;
        const struct timespec pause = {0, 2000};
        for (unsigned i = 1; (int64_t) md->cnt0 - target < 0; i++) {
            if (spinNs < 0 || nowUs() < spinUntil)
                cpuRelax();
            else
                nanosleep(&pause, nullptr);
            if (((i & 255) == 0 || spinNs >= 0) && nowUs() > until) {
                if (!unpublishedSaid)
                    daoWarning("%s: frame not published 1 ms after its last packet: its counters "
                               "(cnt0, cnt2) may be the previous frame's\n", trigger->name);
                unpublishedSaid = true;
                deltaKnown = false;
                return;
            }
        }
        if (!deltaKnown) {
            delta = (int64_t) md->cnt0 - (int64_t) r.frame;
            deltaKnown = true;
        }
    }

    /* A frame's packets queued on st as they arrive: DAO_SUCCESS once every packet is
     * queued, DAO_TIMEOUT (no frame), DAO_OVERWRITE (the frame was lost) or DAO_ERROR
     * (the table was removed or changed: back to whole frames). */
    int frame(Pipeline &p, IMAGE *trigger, cudaStream_t st)
    {
        int w = daoToolsPartFrame(&r, 1.0);
        if (w == DAO_SUCCESS) {
            startCnt0 = ((volatile IMAGE_METADATA *) trigger->md)->cnt0;   // the frame before, published
            uint16_t id;
            uint32_t pos, nb;
            void *data;
            while ((w = daoToolsPartNext(&r, 1.0, &id, &pos, &nb, &data)) == DAO_SUCCESS)
                cudaMemcpyAsync((char *) p.partPort->d + pos * esize, (const char *) data + pos * esize,
                                nb * esize, cudaMemcpyHostToDevice, st);
            if (w == DAOTOOLS_PART_DONE) {
                waitPublished(trigger, p.partSpinNs);
                frames++;
                return DAO_SUCCESS;
            }
            cudaStreamSynchronize(st);               // a lost frame: its copies done before the next
            lost++;
        }
        if (w == DAO_ERROR || trigger->md[0].partCount == 0) {
            on = false;
            daoInfo("%s: no packet table any more: whole frames\n", trigger->name);
            return DAO_ERROR;
        }
        return w;
    }
};

static int run(const char *configPath, int cpu, int onlyStage, bool stageTimestamps, bool spin,
               bool part, int64_t partSpinNs)
{
    YAML::Node cfg = YAML::LoadFile(configPath);
    Pipeline p;
    p.onlyStage = onlyStage;
    p.device = cfg["device"] ? cfg["device"].as<int>() : 0;
    p.triggerName = need(cfg["trigger"], "shm", "trigger");
    p.triggerSem = cfg["trigger"]["sem"] ? cfg["trigger"]["sem"].as<int>() : DAO_SEM_AUTO;
    p.triggerSpin = spin;
    if (cfg["trigger"]["wait"]) {
        std::string mode = cfg["trigger"]["wait"].as<std::string>();
        if (mode != "semaphore" && mode != "spin")
            throw std::runtime_error("trigger wait: 'semaphore' or 'spin'");
        p.triggerSpin = p.triggerSpin || mode == "spin";
    }
    if (part) {
        p.part = true;
        p.partSpinNs = partSpinNs;
    } else if (cfg["trigger"]["part"]) {
        p.part = true;
        p.partSpinNs = cfg["trigger"]["part"].as<int64_t>();
    }
    if (cfg["hostAccess"]) {
        std::string mode = cfg["hostAccess"].as<std::string>();
        if (mode != "map" && mode != "copy")
            throw std::runtime_error("hostAccess: 'map' or 'copy'");
        p.mapHost = mode == "map";
    }
    stamps.on = stageTimestamps || (cfg["stageTimestamps"] && cfg["stageTimestamps"].as<bool>());
    if (cfg["paramUpload"]) {
        std::string mode = cfg["paramUpload"].as<std::string>();
        if (mode != "sync" && mode != "async")
            throw std::runtime_error("paramUpload: 'sync' or 'async'");
        daoGpuSetParamUpload(mode == "async", (size_t) 1 << 20);
    }

    // device and spin scheduling before any CUDA context exists in this process
    if (cudaSetDevice(p.device) != cudaSuccess || cudaSetDeviceFlags(cudaDeviceScheduleSpin) != cudaSuccess)
        daoWarning("could not select GPU %d with spin scheduling\n", p.device);
    if (cpu >= 0)
        daoThreadPin(NULL, cpu);                     // says why when it cannot

    loadPlugins(cfg);
    build(p, cfg);
    IMAGE *trigger = p.shm(p.triggerName);
    if (p.part) {                                    // -P: only a trigger copied to the GPU
        auto it = p.ports.find(p.triggerName);
        for (daoGpuPort *u : p.uploads)
            if (it != p.ports.end() && u == it->second.get())
                p.partPort = u;
        if (!p.partPort)
            daoWarning("-P: %s is not copied to the GPU (a GPU SHM, hostAccess: map, or no stage reads "
                       "it): whole frames\n", p.triggerName.c_str());
    }
    for (auto &kv : p.ports)
        if (kv.second->onGpu && kv.second->shm->md[0].gpu_device != p.device)
            daoWarning("%s was created on GPU %d, the pipeline runs on GPU %d\n", kv.first.c_str(),
                       kv.second->shm->md[0].gpu_device, p.device);

    cudaStream_t st;
    cudaStreamCreateWithFlags(&st, cudaStreamNonBlocking);
    cudaStreamCreateWithFlags(&side.st, cudaStreamNonBlocking);
    side.ready.resize(p.stages.size());
    for (auto &e : side.ready)
        cudaEventCreateWithFlags(&e, cudaEventDisableTiming);
    cudaEventCreateWithFlags(&side.done, cudaEventDisableTiming);
    cudaStreamCreateWithFlags(&stamps.st, cudaStreamNonBlocking);
    stamps.ready.resize(p.stages.size());
    for (auto &e : stamps.ready)
        cudaEventCreateWithFlags(&e, cudaEventDisableTiming);
    cudaEventCreateWithFlags(&stamps.joined, cudaEventDisableTiming);
    stamps.how.assign(p.stages.size(), STAMP_NONE);
    unsigned long long *stampHost = nullptr;         // one per stage, then the end
    if (cudaHostAlloc((void **) &stampHost, (p.stages.size() + 1) * sizeof *stampHost, cudaHostAllocMapped)
            != cudaSuccess
        || cudaHostGetDevicePointer((void **) &stamps.dev, stampHost, 0) != cudaSuccess)
        throw std::runtime_error("cannot allocate the stage time stamps");
    stamps.host = stampHost;
    for (daoGpuStage *s : p.stages)
        if (daoGpuStageUpdate(s, st) < 0)
            throw std::runtime_error(std::string(daoGpuStageName(s)) + ": cannot load its parameters");
    decidePublish(p);
    // warm-up (cuBLAS workspace, kernel loading), then capture one frame as a graph
    if (!enqueueFrame(p, st) || cudaStreamSynchronize(st) != cudaSuccess)
        throw std::runtime_error("first frame failed");
    cudaGraph_t graph = nullptr;
    cudaGraphExec_t exec = nullptr;
    const char *profEnv = getenv("DAO_GPU_PIPELINE_PROFILE");
    prof.on = profEnv && *profEnv && strcmp(profEnv, "0") != 0;
    std::vector<char> capturedPublish(p.stages.size());   // which outputs the graph copies back
    auto capture = [&]() {                           // one frame's work as a graph
        for (size_t k = 0; k < p.stages.size(); k++)
            capturedPublish[k] = p.pub[k];
        if (exec)
            cudaGraphExecDestroy(exec);
        if (graph)
            cudaGraphDestroy(graph);
        exec = nullptr;
        graph = nullptr;
        return cudaStreamBeginCapture(st, cudaStreamCaptureModeThreadLocal) == cudaSuccess
               && enqueueFrame(p, st) && cudaStreamEndCapture(st, &graph) == cudaSuccess
               && cudaGraphInstantiateWithFlags(&exec, graph, 0) == cudaSuccess;
    };
    if (p.commandFirst && (prof.on || stamps.on)) {
        daoWarning("combine: first ignored with the stage timestamps or the profile\n");
        p.commandFirst = false;
    }
    bool useGraph = !prof.on && capture();
    if (!useGraph) {
        cudaGetLastError();
        daoWarning("CUDA graph unavailable, launching the stages one by one\n");
    }
    std::string waitHow = p.triggerSpin ? "spinning on its cnt0"
                                        : "semaphore " + std::to_string(p.triggerSem >= 0 ? p.triggerSem
                                                                                         : daoShmClaimSem(trigger));
    daoInfo("%zu stages, %zu upload(s), triggered by %s (%s)%s%s\n", p.stages.size(), p.uploads.size(),
            p.triggerName.c_str(), waitHow.c_str(), useGraph ? ", CUDA graph" : "",
            stamps.on ? ", stage timestamps" : "");
    if (p.onlyStage < 0)
        daoInfo("one process for the whole chain: MPS is only useful if other processes compute on GPU %d\n",
                p.device);

    daoToolsOnExitSignals(onSignal);   // Ctrl+C, kill, tmux kill-session
    double acc = 0, worst = 0, tPrint = nowUs();
    double accWake = 0, accUpd = 0, accGpu = 0, accPub = 0;   // breakdown, us
    long n = 0;
    long waits = 0;
    uint64_t lastCnt = trigger->md[trigger->md[0].fifo_last_written].cnt0;   // -W: the next frame
    PartTrigger pt;
    while (!stop) {
        int w;
        bool byParts = pt.start(p, trigger);
        if (byParts) {                                   // the frame copied while it is written
            w = pt.frame(p, trigger, st);
            if (w == DAO_ERROR) {                        // back to whole frames: from the next one
                while (daoToolsWait(trigger, p.triggerSem, 0.0) == DAO_SUCCESS)
                    ;
                lastCnt = trigger->md[trigger->md[0].fifo_last_written].cnt0;
                continue;
            }
        } else
            w = p.triggerSpin ? spinWait(trigger, &lastCnt, 1.0) : daoToolsWait(trigger, p.triggerSem, 1.0);
        if (w == DAO_OVERWRITE)                          // -P: a frame lost (this loop was late)
            continue;
        if (w != DAO_SUCCESS)
        {
            printf("\rwaiting for %s (%ld s)                    ", p.triggerName.c_str(), ++waits);
            fflush(stdout);
            tPrint = nowUs();                            // the rate counts from the next frame
            acc = worst = accWake = accUpd = accGpu = accPub = 0;
            n = 0;
            continue;
        }
        waits = 0;
        double t0 = nowUs();
        if (!byParts) {   // wake-up delay: trigger timestamp (CLOCK_REALTIME) to now, in full seconds and ns
                          // (by packets: the frame is timestamped once written, maybe not yet)
            struct timespec rt;
            clock_gettime(CLOCK_REALTIME, &rt);
            const struct timespec &ts = trigger->md[0].atime.ts;
            accWake += ((double)(rt.tv_sec - ts.tv_sec) * 1e9 + (double)(rt.tv_nsec - ts.tv_nsec)) * 1e-3;
        }
        bool paramsOk = true, recapture = false;
        daoGpuSetParamPhase(DAO_GPU_PARAMS_BEFORE_FRAME);
        for (daoGpuStage *s : p.stages) {                // rare: new flat, matrix, gain...
            int r = daoGpuStageUpdate(s, st);
            paramsOk = r >= 0 && paramsOk;
            recapture = recapture || r == DAO_GPU_RECAPTURE;
        }
        decidePublish(p);
        for (size_t k = 0; k < p.stages.size() && !recapture; k++)   // a stage starts / stops publishing:
            recapture = p.pub[k] != capturedPublish[k];   // its copy-back (and what runs) changes
        if (!paramsOk)                                   // the stage said why; skip this frame
            continue;
        if (recapture && useGraph && !capture()) {       // a stage's work changed (e.g. sizes)
            cudaGetLastError();
            useGraph = false;
            daoWarning("CUDA graph capture failed, launching the stages one by one\n");
        }
        double t1 = nowUs();
        for (size_t k = 0; k < p.stages.size(); k++)     // outputs about to be written
            if (p.pub[k])
                daoShmBeginWrite(daoGpuStageOutput(p.stages[k])->shm);
        if (p.partPort && !byParts)                      // -P, whole frames: the trigger's copy
            daoGpuPortUpload(p.partPort, st);
        if (useGraph)
            cudaGraphLaunch(exec, st);
        else
            enqueueFrame(p, st);
        if (cudaStreamSynchronize(st) != cudaSuccess) {
            daoError("GPU error: %s\n", cudaGetErrorString(cudaGetLastError()));
            break;
        }
        int64_t tEnd = realtimeNs();
        double t2 = nowUs();
        if (prof.on)
            prof.collect();
        if (!p.commandFirst)
            publish(p, tEnd);
        combine(p);
        double dt = nowUs() - t0;                        // the command is out
        if (p.commandFirst) {
            if (!copyOutputs(p, st)) {
                daoError("GPU error: %s\n", cudaGetErrorString(cudaGetLastError()));
                break;
            }
            publish(p, realtimeNs());
        }
        for (daoGpuStage *s : p.stages)                  // after publishing: reference updates...
            daoGpuStagePost(s, st);
        daoGpuSetParamPhase(DAO_GPU_PARAMS_BACKGROUND);  // ... and a piece of a large new matrix
        recapture = false;
        for (daoGpuStage *s : p.stages)
            recapture = daoGpuStageUpdate(s, st) == DAO_GPU_RECAPTURE || recapture;
        if (recapture && useGraph && !capture()) {
            cudaGetLastError();
            useGraph = false;
            daoWarning("CUDA graph capture failed, launching the stages one by one\n");
        }
        accUpd += t1 - t0;
        accGpu += t2 - t1;
        accPub += nowUs() - t2;
        acc += dt;
        worst = dt > worst ? dt : worst;
        n++;
        if (nowUs() - tPrint > 1e6) {
            printf("\r%s: avg %.1f us  max %.1f us  %.1f Hz  [wake %.1f  params %.1f  gpu %.1f  "
                   "publish %.1f us]      ", p.onlyStage >= 0 ? daoGpuStageName(p.stages[0]) : "pipeline",
                   acc / n, worst, n * 1e6 / (nowUs() - tPrint), accWake / n,
                   accUpd / n, accGpu / n, accPub / n);
            if (pt.on)                                   // -P: after the last packet; frames lost
                printf("by packets, %ld lost  ", pt.lost);
            if (prof.on)
                printf("\n  GPU us per step:%s\n", prof.report().c_str());
            fflush(stdout);
            acc = worst = accWake = accUpd = accGpu = accPub = 0;
            n = 0;
            tPrint = nowUs();
        }
    }
    printf("\n");
    if (useGraph) {
        cudaGraphExecDestroy(exec);
        cudaGraphDestroy(graph);
    }
    for (daoGpuStage *s : p.stages)
        daoGpuStageDestroy(s);
    for (auto &kv : p.ports)
        daoGpuPortFree(kv.second.get());
    for (auto &kv : p.shms) {
        daoShmClose(kv.second);
        free(kv.second);
    }
    cudaFreeHost(stampHost);
    cudaStreamDestroy(st);
    return 0;
}

static void help(const char *argv0)
{
    printf("usage: %s -c <config.yaml> [-s <stage>] [-C <cpu>] [-T] [-W] [-P <spin_ns>] [-d <level>] -L\n"
           "  -h, --help  display this message and exit\n"
           "  -c  pipeline configuration (see the header of daoGpuPipeline.cpp)\n"
           "  -s  run only this stage (0 = first), triggered by its input SHM\n"
           "  -C  pin the loop to this CPU core\n"
           "  -T  stage timestamps: each output timestamped when its data was ready on the GPU,\n"
           "      not when published (about 10 us more per frame; also stageTimestamps: true)\n"
           "  -W  wait for the trigger by polling its cnt0, not on a semaphore: about 5 us sooner,\n"
           "      for a CPU core busy all the time (also trigger: {..., wait: spin})\n"
           "  -P <spin_ns>  copy the trigger to the GPU packet by packet while it is written, when it\n"
           "      has a packet table (daoShmSetPartLayout; whole frames until then): at the end of the\n"
           "      frame only its last packet is left to copy. spin_ns: 0 sleep while waiting, -1 spin,\n"
           "      N spin N ns then sleep (also trigger: {..., part: spin_ns})\n"
           "  -d  log level: 0 warnings and errors (default), 1 info, 2 debug, 3 trace\n"
           "  -L  run\n"
           "\n"
           "examples:\n"
           "  %s -c loop.yaml -L                    # the whole chain, semaphore wait\n"
           "  %s -c loop.yaml -C 4 -W -T -L         # pinned, spinning, stage timestamps\n"
           "  %s -c loop.yaml -s 0 -C 5 -L          # only the first stage, in its own process\n"
           "  %s -c loop.yaml -C 4 -P -1 -L         # the camera frame copied by packets, spinning\n",
        argv0, argv0, argv0, argv0, argv0);
}

int main(int argc, char **argv)
{
    const char *config = nullptr;
    int cpu = -1, go = 0, stage = -1;
    bool stageTimestamps = false, spin = false, part = false;
    int64_t partSpinNs = 0;
    // the options, from the first argument (daoToolsArg* exit with an error when a value is missing)
    int left = argc - 1;
    char **arg = argv + 1;
    while (left-- > 0)
    {
        const char *opt = *arg++;
        if (!strcmp(opt, "-c"))
        {
            config = daoToolsArgValue(&left, &arg, opt);
        }
        else if (!strcmp(opt, "-C"))
        {
            cpu = (int)daoToolsArgInt(&left, &arg, opt);
        }
        else if (!strcmp(opt, "-s"))
        {
            stage = (int)daoToolsArgInt(&left, &arg, opt);
        }
        else if (!strcmp(opt, "-d"))
        {
            daoLogLevel = (int)daoToolsArgInt(&left, &arg, opt);
            daoSetLogLevel(daoLogLevel);
        }
        else if (!strcmp(opt, "-T"))
        {
            stageTimestamps = true;
        }
        else if (!strcmp(opt, "-W"))
        {
            spin = true;
        }
        else if (!strcmp(opt, "-P"))
        {
            part = true;
            partSpinNs = (int64_t)daoToolsArgInt(&left, &arg, opt);
        }
        else if (!strcmp(opt, "-L"))
        {
            go = 1;
        }
        else
        {
            help(argv[0]);
            return daoToolsIsHelp(opt) ? 0 : 2;
        }
    }
    if (!config || !go) {
        help(argv[0]);
        return 2;
    }
    // The whole chain runs in this process: no GPU hand-over between processes, so
    // daoBase's MPS warning (made for chains of separate processes) does not apply.
    // With -s it does: the stages are separate processes again.
    if (stage < 0)
        setenv("DAO_GPU_NO_MPS_WARNING", "1", 0);
    daoThreadSetRtPriority(NULL, 93);
    daoMemLock();
    try {
        return run(config, cpu, stage, stageTimestamps, spin, part, partSpinNs);
    } catch (const std::exception &e) {
        daoError("%s\n", e.what());
        return 1;
    }
}
