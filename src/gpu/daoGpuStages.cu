/**
 * @file    daoGpuStages.cu
 * @brief   GPU stages on dao SHMs (see daoGpuStages.h).
 *
 * Each stage reproduces the CPU daoTools app it is named after; the
 * parameter preparation (masks, flat, reference, ...) is done on the host with
 * the same arithmetic, and only when a parameter SHM changes.
 */
#include <cublas_v2.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/vfs.h>
#include <linux/magic.h>
#include "daoGpuStages.h"

/* dao.h's daoLogLevel is a private copy in each source file (left at 0 here), which
 * daoSetLogLevel (daoGpuPipeline -d) does not reach: this library's messages follow
 * libdao's level instead. */
#define daoLogLevel daoGetLogLevel()

/* ============================================================== helpers */
static size_t elemSize(uint8_t atype)
{
    switch (atype) {
    case _DATATYPE_UINT8:  case _DATATYPE_INT8:  return 1;
    case _DATATYPE_UINT16: case _DATATYPE_INT16: return 2;
    case _DATATYPE_UINT32: case _DATATYPE_INT32: case _DATATYPE_FLOAT: return 4;
    case _DATATYPE_UINT64: case _DATATYPE_INT64: case _DATATYPE_DOUBLE:
    case _DATATYPE_COMPLEX_FLOAT: return 8;
    case _DATATYPE_COMPLEX_DOUBLE: return 16;
    default: return 0;
    }
}

#define CUDA_OK(call, what)                                                    \
    do {                                                                       \
        cudaError_t e_ = (call);                                               \
        if (e_ != cudaSuccess) {                                               \
            daoError("%s: %s\n", what, cudaGetErrorString(e_));               \
            return 0;                                                          \
        }                                                                      \
    } while (0)

static uint64_t cnt0(const IMAGE *im) { return im->md[0].cnt0; }

/* ================================================================ ports */
extern "C" int daoGpuPortInit(daoGpuPort *p, IMAGE *shm, int mapHost)
{
    memset(p, 0, sizeof *p);
    p->shm = shm;
    p->bytes = (size_t) shm->md[0].nelement * elemSize(shm->md[0].atype);
    if (daoShmIsGpu(shm)) {
        if (!shm->d_array) {
            daoError("%s: GPU SHM not accessible from this process\n", shm->name);
            return 0;
        }
        p->onGpu = 1;
        p->d = shm->d_array;
        p->mirror = (shm->md[0].gpu_flags & DAO_GPU_MIRROR) != 0;
        return 1;
    }
    if (mapHost) {
        /* zero copy: the GPU reads/writes the host SHM itself over PCIe */
        cudaError_t e = cudaHostRegister(shm->array.V, p->bytes, cudaHostRegisterPortable | cudaHostRegisterMapped);
        if (e == cudaErrorHostMemoryAlreadyRegistered)
            cudaGetLastError();                      /* not an error here: clear it */
        if ((e == cudaSuccess || e == cudaErrorHostMemoryAlreadyRegistered)
            && cudaHostGetDevicePointer(&p->d, shm->array.V, 0) == cudaSuccess) {
            p->mapped = 1;
            return 1;
        }
        cudaGetLastError();
        struct statfs fs;
        if (statfs(shm->name, &fs) == 0 && fs.f_type != TMPFS_MAGIC)
            daoWarning("%s is not in RAM (its filesystem is not tmpfs): the GPU cannot read it in place and "
                       "copies it each frame instead, which is slower. Put the SHMs in /dev/shm, or mount /tmp "
                       "as tmpfs (see the GPU SHM documentation)\n", shm->name);
        else
            daoWarning("%s: cannot map into the GPU, copying it instead\n", shm->name);
    }
    CUDA_OK(cudaMalloc(&p->d, p->bytes), "cudaMalloc");
    /* pin the host SHM for asynchronous copies (fine if already pinned) */
    if (cudaHostRegister(shm->array.V, p->bytes, cudaHostRegisterPortable) != cudaSuccess)
        cudaGetLastError();
    return 1;
}

extern "C" void daoGpuPortFree(daoGpuPort *p)
{
    if (p->d && !p->onGpu) {
        if (!p->mapped)
            cudaFree(p->d);
        cudaHostUnregister(p->shm->array.V);
        cudaGetLastError();
    }
    p->d = NULL;
}

extern "C" void daoGpuPortUpload(daoGpuPort *p, cudaStream_t s)
{
    if (!p->onGpu && !p->mapped)
        cudaMemcpyAsync(p->d, p->shm->array.V, p->bytes, cudaMemcpyHostToDevice, s);
}

extern "C" void daoGpuPortDownload(daoGpuPort *p, cudaStream_t s)
{
    if ((!p->onGpu && !p->mapped) || p->mirror)
        cudaMemcpyAsync(p->shm->array.V, p->d, p->bytes, cudaMemcpyDeviceToHost, s);
}

/* A parameter SHM kept on the GPU: uploaded again when its cnt0 changes.
 *
 * By default between two frames, the frame waiting for the copy (12 ms for 200 MB).
 * With daoGpuSetParamUpload(1, minBytes), a parameter of at least minBytes is copied
 * in the background instead: its SHM is pinned, the copy goes on a stream of its
 * own into a second buffer while the frames go on, and the buffers are swapped
 * between two frames once it is done. The copy goes 1 MB at a time, the next piece
 * queued (at the next update, see daoGpuSetParamPhase) once the last one is done: a frame's own copies (the
 * camera frame with hostAccess: copy) share the copy engine, and wait at most for
 * one piece (tens of us) instead of the whole copy. The kernels then read another buffer: the
 * stage's update says DAO_GPU_RECAPTURE (daoGpuStageUpdate), the runner captures
 * its graph again (about 0.1 ms, once). */
static int gAsyncUpload = 0;
static size_t gAsyncMinBytes = (size_t) 1 << 20;
static const size_t gAsyncChunk = (size_t) 1 << 20;  /* bytes queued at a time */
static cudaStream_t gUploadStream = NULL;            /* the background copies, lowest priority */
static int gParamPhase = DAO_GPU_PARAMS_ALL;
static unsigned long gParamSwaps = 0;                 /* buffers swapped: a graph to capture again */

extern "C" void daoGpuSetParamUpload(int async, size_t minBytes)
{
    gAsyncUpload = async;
    gAsyncMinBytes = minBytes;
}

extern "C" void daoGpuSetParamPhase(int phase) { gParamPhase = phase; }

struct Param {
    IMAGE *im;
    uint64_t c0;                                      /* the cnt0 of what d holds */
    void *d;                                          /* what the kernels read */
    size_t bytes;
    int loaded;                                       /* d holds a copy (the first one is synchronous) */
    /* background upload */
    int async, pinned;
    void *next;                                       /* the buffer being filled */
    cudaEvent_t done;
    int copying;
    uint64_t pending;                                 /* the cnt0 being copied */
    size_t queued;                                    /* bytes of it queued so far */
};

/* queue the next piece of the background copy */
static int paramQueue(Param *p)
{
    size_t n = p->bytes - p->queued < gAsyncChunk ? p->bytes - p->queued : gAsyncChunk;
    if (cudaMemcpyAsync((char *) p->next + p->queued, (const char *) p->im->array.V + p->queued, n,
                        cudaMemcpyHostToDevice, gUploadStream) != cudaSuccess
        || cudaEventRecord(p->done, gUploadStream) != cudaSuccess) {
        daoError("upload %s: %s\n", p->im->name, cudaGetErrorString(cudaGetLastError()));
        return -1;
    }
    p->queued += n;
    p->copying = 1;
    return 0;
}

static int paramInit(Param *p, IMAGE *im, size_t bytes)
{
    memset(p, 0, sizeof *p);
    p->im = im;
    p->bytes = bytes;
    CUDA_OK(cudaMalloc(&p->d, bytes), "cudaMalloc");
    if (!gAsyncUpload || bytes < gAsyncMinBytes)
        return 1;
    cudaError_t e = cudaHostRegister(im->array.V, bytes, cudaHostRegisterPortable);
    if (e != cudaSuccess && e != cudaErrorHostMemoryAlreadyRegistered) {
        cudaGetLastError();
        daoWarning("%s: cannot pin it: uploaded between frames (the frame waits)\n", im->name);
        return 1;
    }
    cudaGetLastError();
    p->pinned = e == cudaSuccess;                     /* ours to unpin */
    if (!gUploadStream) {
        int lo = 0, hi = 0;
        cudaDeviceGetStreamPriorityRange(&lo, &hi);
        CUDA_OK(cudaStreamCreateWithPriority(&gUploadStream, cudaStreamNonBlocking, lo), "upload stream");
    }
    CUDA_OK(cudaMalloc(&p->next, bytes), "cudaMalloc");
    CUDA_OK(cudaEventCreateWithFlags(&p->done, cudaEventDisableTiming), "cudaEventCreate");
    p->async = 1;
    daoInfo("%s (%.1f MB): uploaded in the background when it changes\n", im->name, bytes / 1048576.0);
    return 1;
}

/* 1: reloaded (d holds the new values), 0: unchanged (or still copying), -1: error */
static int paramSync(Param *p)
{
    int background = p->async && p->loaded;
    if (gParamPhase == (background ? DAO_GPU_PARAMS_BEFORE_FRAME : DAO_GPU_PARAMS_BACKGROUND))
        return 0;
    if (p->async && p->copying) {
        cudaError_t e = cudaEventQuery(p->done);
        if (e == cudaErrorNotReady)
            return 0;
        p->copying = 0;
        if (e != cudaSuccess) {
            daoError("upload %s: %s\n", p->im->name, cudaGetErrorString(cudaGetLastError()));
            return -1;
        }
        if (cnt0(p->im) == p->pending && p->queued < p->bytes)
            return paramQueue(p);                     /* the next piece */
        if (cnt0(p->im) == p->pending) {              /* not written again meanwhile: use it */
            void *t = p->d;
            p->d = p->next;
            p->next = t;
            p->c0 = p->pending;
            gParamSwaps++;
            daoInfo("%s: new values in use\n", p->im->name);
            return 1;
        }                                             /* written again during the copy: once more */
    }
    if (p->loaded && p->c0 == cnt0(p->im))
        return 0;
    if (p->async && p->loaded) {                      /* a new copy, from its start */
        p->pending = cnt0(p->im);
        p->queued = 0;
        return paramQueue(p);
    }
    p->c0 = cnt0(p->im);
    if (cudaMemcpy(p->d, p->im->array.V, p->bytes, cudaMemcpyHostToDevice) != cudaSuccess) {
        daoError("upload %s: %s\n", p->im->name, cudaGetErrorString(cudaGetLastError()));
        return -1;
    }
    p->loaded = 1;
    return 1;
}

static void paramFree(Param *p)
{
    if (p->copying)
        cudaEventSynchronize(p->done);
    cudaFree(p->d);
    p->d = NULL;
    if (p->async) {
        cudaFree(p->next);
        cudaEventDestroy(p->done);
        if (p->pinned)
            cudaHostUnregister(p->im->array.V);
        cudaGetLastError();
    }
}

static bool isFloat(const daoGpuPort *p) { return p->shm->md[0].atype == _DATATYPE_FLOAT; }
static bool isFloat(const IMAGE *im) { return im->md[0].atype == _DATATYPE_FLOAT; }
static long nelem(const daoGpuPort *p) { return (long) p->shm->md[0].nelement; }
static long nelem(const IMAGE *im) { return (long) im->md[0].nelement; }

/* atomicAdd on doubles is native from sm_60; emulate it below (sm_5x builds). */
__device__ __forceinline__ void atomicAddDouble(double *addr, double v)
{
#if !defined(__CUDA_ARCH__) || __CUDA_ARCH__ >= 600
    atomicAdd(addr, v);
#else
    unsigned long long *a = (unsigned long long *) addr, old = *a, prev;
    do {
        prev = old;
        old = atomicCAS(a, prev, __double_as_longlong(__longlong_as_double((long long) prev) + v));
    } while (old != prev);
#endif
}

/* Sum over the block, returned to every thread (all threads must call it). */
__device__ float blockSum(float v)
{
    __shared__ float part[32];
    __shared__ float total;
    for (int o = 16; o > 0; o >>= 1)
        v += __shfl_down_sync(0xffffffffu, v, o);
    __syncthreads();                                 /* previous call's readers are done */
    if ((threadIdx.x & 31) == 0)
        part[threadIdx.x >> 5] = v;
    __syncthreads();
    if (threadIdx.x < 32) {
        v = threadIdx.x < (blockDim.x + 31) / 32 ? part[threadIdx.x] : 0.f;
        for (int o = 16; o > 0; o >>= 1)
            v += __shfl_down_sync(0xffffffffu, v, o);
        if (threadIdx.x == 0)
            total = v;
    }
    __syncthreads();
    return total;
}

__device__ float blockMax(float v)
{
    __shared__ float part[32];
    __shared__ float total;
    for (int o = 16; o > 0; o >>= 1)
        v = fmaxf(v, __shfl_down_sync(0xffffffffu, v, o));
    __syncthreads();
    if ((threadIdx.x & 31) == 0)
        part[threadIdx.x >> 5] = v;
    __syncthreads();
    if (threadIdx.x < 32) {
        v = threadIdx.x < (blockDim.x + 31) / 32 ? part[threadIdx.x] : -INFINITY;
        for (int o = 16; o > 0; o >>= 1)
            v = fmaxf(v, __shfl_down_sync(0xffffffffu, v, o));
        if (threadIdx.x == 0)
            total = v;
    }
    __syncthreads();
    return total;
}

/* Positions of mask == 1 pixels (the CPU tools' extraction order). */
static int *maskLut(IMAGE *mask, long imSize, int *n)
{
    *n = 0;
    for (long i = 0; i < imSize; i++)
        *n += mask->array.UI32[i] == 1;
    int *lut = (int *) malloc((*n > 0 ? *n : 1) * sizeof(int));
    for (long i = 0, k = 0; i < imSize; i++)
        if (mask->array.UI32[i] == 1)
            lut[k++] = (int) i;
    return lut;
}

/* Raw-type dispatch: CASE(ATYPE, T) for every numeric pixel type. */
#define DAO_FOR_EACH_PIXEL_TYPE(CASE)                                          \
    CASE(_DATATYPE_UINT8, uint8_t)                                             \
    CASE(_DATATYPE_INT8, int8_t)                                               \
    CASE(_DATATYPE_UINT16, uint16_t)                                           \
    CASE(_DATATYPE_INT16, int16_t)                                             \
    CASE(_DATATYPE_UINT32, uint32_t)                                           \
    CASE(_DATATYPE_INT32, int32_t)                                             \
    CASE(_DATATYPE_UINT64, uint64_t)                                           \
    CASE(_DATATYPE_INT64, int64_t)                                             \
    CASE(_DATATYPE_FLOAT, float)                                               \
    CASE(_DATATYPE_DOUBLE, double)

/* =============================================================== stages */
struct daoGpuStage {
    const char *name;
    daoGpuPort *in, *out;
    int cnt2FromIn;                                   /* propagate in.cnt2 to out */
    int (*update)(daoGpuStage *, cudaStream_t);
    int (*run)(daoGpuStage *, cudaStream_t);
    int (*post)(daoGpuStage *, cudaStream_t);        /* optional */
    void (*destroy)(daoGpuStage *);
    int noPublish;                                   /* skip publishing out this frame */
};

extern "C" const char *daoGpuStageName(const daoGpuStage *s) { return s->name; }
extern "C" daoGpuPort *daoGpuStageOutput(daoGpuStage *s) { return s->out; }
extern "C" long long daoGpuStageOutputCnt2(const daoGpuStage *s)
{
    return s->cnt2FromIn ? (long long) s->in->shm->md[0].cnt2 : -1;
}
extern "C" int daoGpuStageUpdate(daoGpuStage *s, cudaStream_t st)
{
    unsigned long swaps = gParamSwaps;
    int r = s->update(s, st);
    return r >= 0 && gParamSwaps != swaps ? DAO_GPU_RECAPTURE : r;   /* its kernels read new buffers */
}
extern "C" int daoGpuStageRun(daoGpuStage *s, cudaStream_t st) { return s->run(s, st); }
extern "C" int daoGpuStagePost(daoGpuStage *s, cudaStream_t st) { return s->post ? s->post(s, st) : 1; }
extern "C" void daoGpuStageDestroy(daoGpuStage *s)
{
    if (s)
        s->destroy(s);
}
extern "C" void daoGpuStageSetPublish(daoGpuStage *s, int publish) { s->noPublish = !publish; }
extern "C" int daoGpuStagePublishes(const daoGpuStage *s) { return !s->noPublish; }

/* ---------------------------------------------------------------- timing */
__global__ void stampTimeKernel(unsigned long long *t)
{
    unsigned long long ns;
    asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(ns));
    *t = ns;
}

extern "C" void daoGpuStampTime(unsigned long long *t, cudaStream_t st) { stampTimeKernel<<<1, 1, 0, st>>>(t); }

/* -------------------------------------------- stages written elsewhere */
struct CustomStage {
    daoGpuStage base;
    daoGpuStageOps ops;
    void *self;
    char name[64];
};

static int customUpdate(daoGpuStage *b, cudaStream_t st)
{
    CustomStage *c = (CustomStage *) b;
    if (gParamPhase == DAO_GPU_PARAMS_BACKGROUND)    /* once per frame, before it */
        return 0;
    return c->ops.update ? c->ops.update(c->self, st) : 0;
}
static int customRun(daoGpuStage *b, cudaStream_t st) { return ((CustomStage *) b)->ops.run(((CustomStage *) b)->self, st); }
static int customPost(daoGpuStage *b, cudaStream_t st)
{
    CustomStage *c = (CustomStage *) b;
    return c->ops.post ? c->ops.post(c->self, st) : 1;
}
static void customDestroy(daoGpuStage *b)
{
    CustomStage *c = (CustomStage *) b;
    if (c->ops.destroy)
        c->ops.destroy(c->self);
    free(c);
}

extern "C" daoGpuStage *daoGpuStageCreate(const char *name, daoGpuPort *in, daoGpuPort *out, int cnt2FromIn,
                                          const daoGpuStageOps *ops, void *self)
{
    if (!ops || !ops->run || !out) {
        daoError("daoGpuStageCreate(%s): run() and an output port are required\n", name ? name : "?");
        return NULL;
    }
    CustomStage *c = (CustomStage *) calloc(1, sizeof *c);
    snprintf(c->name, sizeof c->name, "%s", name ? name : "stage");
    c->base.name = c->name;
    c->base.in = in ? in : out;                      /* cnt2 source, never NULL */
    c->base.out = out;
    c->base.cnt2FromIn = cnt2FromIn && in;
    c->base.update = customUpdate;
    c->base.run = customRun;
    c->base.post = customPost;
    c->base.destroy = customDestroy;
    c->ops = *ops;
    c->self = self;
    return &c->base;
}

/* plugin stage types */
#define MAX_STAGE_TYPES 64
static struct { char type[64]; daoGpuStageFactory factory; } gTypes[MAX_STAGE_TYPES];
static int gNTypes = 0;

extern "C" int daoGpuRegisterStage(const char *type, daoGpuStageFactory factory)
{
    if (!type || !factory || gNTypes == MAX_STAGE_TYPES || daoGpuFindStage(type)) {
        daoError("cannot register stage type %s\n", type ? type : "?");
        return 0;
    }
    snprintf(gTypes[gNTypes].type, sizeof gTypes[0].type, "%s", type);
    gTypes[gNTypes++].factory = factory;
    return 1;
}

extern "C" daoGpuStageFactory daoGpuFindStage(const char *type)
{
    for (int k = 0; k < gNTypes; k++)
        if (!strcmp(gTypes[k].type, type))
            return gTypes[k].factory;
    return NULL;
}

/* ------------------------------------------- calIntensityNorm / calIntensity */
/* daoCalIntensityNorm on the GPU:
 *   cal[k] = (raw[lut[k]] - bg[k]) * w[k]           w = ff>0 ? ff : 0, 0 outside illum
 *   out[k] = cal[k] / sum(cal) - refTerm[k]         refTerm = ref * illum / sum(ref * illum)
 * daoCalIntensity (norm = 0):
 *   cal[k] = (raw[lut[k]] - bg[k]) * w[k]           w = ff>0 ? ff : 0
 *   out[k] = (cal[k] - ref[k]) / sum(cal * illum) * illum[k] */
struct CalStage {
    daoGpuStage base;
    int norm;
    IMAGE *ff, *bg, *ref, *valid, *illum;
    uint64_t c0ff, c0bg, c0ref, c0illum;
    int nValid;
    int *lut;                                        /* host */
    float *w, *bgp, *refTerm, *ill;                  /* host */
    int *dLut;
    float *dW, *dBg, *dRef, *dIll, *dSum;
};

template <typename T>
__global__ void calPass1(const T *raw, const int *lut, const float *bg, const float *w,
                         const float *sumMask, float *out, float *sum, int n)
{
    __shared__ float s[256];
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    float v = 0.f;
    if (k < n) {
        v = ((float) raw[lut[k]] - bg[k]) * w[k];
        out[k] = v;
        if (sumMask)
            v *= sumMask[k];
    }
    s[threadIdx.x] = v;
    __syncthreads();
    for (int m = blockDim.x / 2; m > 0; m >>= 1) {
        if (threadIdx.x < m)
            s[threadIdx.x] += s[threadIdx.x + m];
        __syncthreads();
    }
    if (threadIdx.x == 0)
        atomicAdd(sum, s[0]);
}

__global__ void calPass2(float *out, const float *refTerm, const float *sum, int n)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k < n) {
        float total = *sum;
        float inv = total > 0.f ? 1.f / total : 0.f;
        out[k] = out[k] * inv - refTerm[k];
    }
}

__global__ void calPass2Plain(float *out, const float *ref, const float *ill, const float *sum, int n)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k < n) {
        float total = *sum;
        float inv = total > 0.f ? 1.f / total : 0.f;
        out[k] = (out[k] - ref[k]) * inv * ill[k];
    }
}

static int calUpdate(daoGpuStage *b, cudaStream_t st)
{
    CalStage *c = (CalStage *) b;
    (void) st;
    if (c->c0ff == cnt0(c->ff) && c->c0bg == cnt0(c->bg) && c->c0ref == cnt0(c->ref)
        && c->c0illum == cnt0(c->illum))
        return 0;
    /* same arithmetic as daoCalIntensityNorm / daoCalIntensity */
    float sumRef = 0.f;
    for (int k = 0; k < c->nValid; k++) {
        int idx = c->lut[k];
        int il = c->illum->array.UI32[idx] == 1;
        float ff = c->ff->array.F[idx];
        c->bgp[k] = c->bg->array.F[idx];
        c->ill[k] = (float) il;
        if (c->norm) {
            c->w[k] = il ? (ff > 0.f ? ff : 0.f) : 0.f;
            if (il)
                sumRef += c->ref->array.F[idx];
        } else {
            c->w[k] = ff > 0.f ? ff : 0.f;
            c->refTerm[k] = c->ref->array.F[idx];
        }
    }
    if (c->norm) {
        float invSumRef = sumRef > 0.f ? 1.f / sumRef : 0.f;
        for (int k = 0; k < c->nValid; k++)
            c->refTerm[k] = c->ref->array.F[c->lut[k]] * invSumRef * c->ill[k];
    }
    size_t n = c->nValid * sizeof(float);
    CUDA_OK(cudaMemcpy(c->dW, c->w, n, cudaMemcpyHostToDevice), "upload flat");
    CUDA_OK(cudaMemcpy(c->dBg, c->bgp, n, cudaMemcpyHostToDevice), "upload background");
    CUDA_OK(cudaMemcpy(c->dRef, c->refTerm, n, cudaMemcpyHostToDevice), "upload reference");
    CUDA_OK(cudaMemcpy(c->dIll, c->ill, n, cudaMemcpyHostToDevice), "upload illuminated pixels");
    c->c0ff = cnt0(c->ff);
    c->c0bg = cnt0(c->bg);
    c->c0ref = cnt0(c->ref);
    c->c0illum = cnt0(c->illum);
    daoInfo("%s: flat/background/reference (re)loaded\n", b->name);
    return 1;
}

static int calRun(daoGpuStage *b, cudaStream_t st)
{
    CalStage *c = (CalStage *) b;
    int n = c->nValid, blocks = (n + 255) / 256;
    float *out = (float *) b->out->d;
    const float *sumMask = c->norm ? NULL : c->dIll;
    cudaMemsetAsync(c->dSum, 0, sizeof(float), st);
    switch (b->in->shm->md[0].atype) {
#define CAL_CASE(ATYPE, T)                                                                 \
    case ATYPE:                                                                            \
        calPass1<T><<<blocks, 256, 0, st>>>((const T *) b->in->d, c->dLut, c->dBg, c->dW,  \
                                            sumMask, out, c->dSum, n);                     \
        break;
    DAO_FOR_EACH_PIXEL_TYPE(CAL_CASE)
#undef CAL_CASE
    default:
        daoError("%s: unsupported raw image type %d\n", b->name, (int) b->in->shm->md[0].atype);
        return 0;
    }
    if (c->norm)
        calPass2<<<blocks, 256, 0, st>>>(out, c->dRef, c->dSum, n);
    else
        calPass2Plain<<<blocks, 256, 0, st>>>(out, c->dRef, c->dIll, c->dSum, n);
    return cudaGetLastError() == cudaSuccess;
}

static void calDestroy(daoGpuStage *b)
{
    CalStage *c = (CalStage *) b;
    cudaFree(c->dLut);
    cudaFree(c->dW);
    cudaFree(c->dBg);
    cudaFree(c->dRef);
    cudaFree(c->dIll);
    cudaFree(c->dSum);
    free(c->lut);
    free(c->w);
    free(c->bgp);
    free(c->refTerm);
    free(c->ill);
    free(c);
}

static daoGpuStage *calCreate(const char *name, int norm, daoGpuPort *raw, IMAGE *ff, IMAGE *bg,
                              IMAGE *ref, IMAGE *validPix, IMAGE *illumPix, daoGpuPort *out)
{
    CalStage *c = (CalStage *) calloc(1, sizeof *c);
    long imSize = (long) raw->shm->md[0].size[0] * raw->shm->md[0].size[1];
    c->base.name = name;
    c->base.in = raw;
    c->base.out = out;
    c->base.cnt2FromIn = 1;
    c->base.update = calUpdate;
    c->base.run = calRun;
    c->base.destroy = calDestroy;
    c->norm = norm;
    c->ff = ff;
    c->bg = bg;
    c->ref = ref;
    c->valid = validPix;
    c->illum = illumPix;
    c->lut = maskLut(validPix, imSize, &c->nValid);
    if (!isFloat(out) || nelem(out) < c->nValid) {
        daoError("%s: %s must be float with at least %d values\n", name, out->shm->name, c->nValid);
        free(c->lut);
        free(c);
        return NULL;
    }
    size_t n = c->nValid * sizeof(float);
    c->w = (float *) malloc(n);
    c->bgp = (float *) malloc(n);
    c->refTerm = (float *) malloc(n);
    c->ill = (float *) malloc(n);
    cudaMalloc(&c->dLut, c->nValid * sizeof(int));
    cudaMalloc(&c->dW, n);
    cudaMalloc(&c->dBg, n);
    cudaMalloc(&c->dRef, n);
    cudaMalloc(&c->dIll, n);
    cudaMalloc(&c->dSum, sizeof(float));
    cudaMemcpy(c->dLut, c->lut, c->nValid * sizeof(int), cudaMemcpyHostToDevice);
    c->c0ff = cnt0(ff) - 1;                          /* force the first update */
    daoInfo("%s: %d valid pixels -> %s\n", name, c->nValid, out->shm->name);
    return &c->base;
}

extern "C" daoGpuStage *daoGpuCalIntensityNormCreate(daoGpuPort *raw, IMAGE *ff, IMAGE *bg, IMAGE *ref,
                                                     IMAGE *validPix, IMAGE *illumPix, daoGpuPort *out)
{
    return calCreate("calIntensityNorm", 1, raw, ff, bg, ref, validPix, illumPix, out);
}

extern "C" daoGpuStage *daoGpuCalIntensityCreate(daoGpuPort *raw, IMAGE *ff, IMAGE *bg, IMAGE *ref,
                                                 IMAGE *validPix, IMAGE *illumPix, daoGpuPort *out)
{
    return calCreate("calIntensity", 0, raw, ff, bg, ref, validPix, illumPix, out);
}

/* ---------------------------------------------------------------- slice */
/* daoShmSlice: out[0, count) = in[offset, offset + count), a device copy */
struct SliceStage {
    daoGpuStage base;
    size_t offset, bytes;
};

static int sliceUpdate(daoGpuStage *, cudaStream_t) { return 0; }

static int sliceRun(daoGpuStage *b, cudaStream_t st)
{
    SliceStage *c = (SliceStage *) b;
    return cudaMemcpyAsync(b->out->d, (const char *) b->in->d + c->offset, c->bytes, cudaMemcpyDeviceToDevice, st)
           == cudaSuccess;
}

static void sliceDestroy(daoGpuStage *b) { free(b); }

extern "C" daoGpuStage *daoGpuSliceCreate(daoGpuPort *in, long offset, long count, daoGpuPort *out)
{
    size_t es = elemSize(in->shm->md[0].atype);
    if (count < 0)
        count = nelem(out);
    if (out->shm->md[0].atype != in->shm->md[0].atype || es == 0 || offset < 0 || count < 1
        || offset + count > nelem(in) || count > nelem(out)) {
        daoError("slice: cannot copy %ld values from offset %ld of %s (%ld) into %s (%ld, same type)\n", count,
                 offset, in->shm->name, nelem(in), out->shm->name, nelem(out));
        return NULL;
    }
    SliceStage *c = (SliceStage *) calloc(1, sizeof *c);
    c->base.name = "slice";
    c->base.in = in;
    c->base.out = out;
    c->base.cnt2FromIn = 1;
    c->base.update = sliceUpdate;
    c->base.run = sliceRun;
    c->base.destroy = sliceDestroy;
    c->offset = (size_t) offset * es;
    c->bytes = (size_t) count * es;
    return &c->base;
}

/* ------------------------------------------------------------------ mvm */
/* daoMvMGPU: out = matrix . in, matrix size[0] = outputs, size[1] = inputs */
struct MvmStage {
    daoGpuStage base;
    IMAGE *matrix;
    int nIn, nOut;
    Param M;
    cublasHandle_t h;
};

static int mvmUpdate(daoGpuStage *b, cudaStream_t st)
{
    MvmStage *m = (MvmStage *) b;
    (void) st;
    int r = paramSync(&m->M);
    if (r > 0)
        daoInfo("mvm: matrix %s (re)loaded\n", m->matrix->name);
    return r;
}

static int mvmRun(daoGpuStage *b, cudaStream_t st)
{
    MvmStage *m = (MvmStage *) b;
    const float one = 1.f, zero = 0.f;
    cublasSetStream(m->h, st);
    return cublasSgemv(m->h, CUBLAS_OP_T, m->nIn, m->nOut, &one, (const float *) m->M.d, m->nIn,
                       (const float *) b->in->d, 1, &zero, (float *) b->out->d, 1)
           == CUBLAS_STATUS_SUCCESS;
}

static void mvmDestroy(daoGpuStage *b)
{
    MvmStage *m = (MvmStage *) b;
    cublasDestroy(m->h);
    paramFree(&m->M);
    free(m);
}

extern "C" daoGpuStage *daoGpuMvmCreate(daoGpuPort *in, IMAGE *matrix, daoGpuPort *out)
{
    MvmStage *m = (MvmStage *) calloc(1, sizeof *m);
    m->base.name = "mvm";
    m->base.in = in;
    m->base.out = out;
    m->base.cnt2FromIn = 1;
    m->base.update = mvmUpdate;
    m->base.run = mvmRun;
    m->base.destroy = mvmDestroy;
    m->matrix = matrix;
    m->nOut = matrix->md[0].size[0];
    m->nIn = matrix->md[0].size[1];
    if (matrix->md[0].atype != _DATATYPE_FLOAT || in->shm->md[0].atype != _DATATYPE_FLOAT
        || out->shm->md[0].atype != _DATATYPE_FLOAT) {
        daoError("mvm: only float SHMs are supported (%s)\n", matrix->name);
        free(m);
        return NULL;
    }
    if ((long) in->shm->md[0].nelement < m->nIn || (long) out->shm->md[0].nelement < m->nOut) {
        daoError("mvm: %s is %d x %d, but %s has %lu and %s %lu values\n", matrix->name, m->nOut, m->nIn,
                 in->shm->name, (unsigned long) in->shm->md[0].nelement, out->shm->name,
                 (unsigned long) out->shm->md[0].nelement);
        free(m);
        return NULL;
    }
    if (!paramInit(&m->M, matrix, (size_t) m->nIn * m->nOut * sizeof(float))) {
        free(m);
        return NULL;
    }
    cublasCreate(&m->h);
    cublasSetPointerMode(m->h, CUBLAS_POINTER_MODE_HOST);
    daoInfo("mvm: %s (%d x %d) . %s -> %s\n", matrix->name, m->nOut, m->nIn, in->shm->name, out->shm->name);
    return &m->base;
}

/* ------------------------------------------------------------ applyGain */
/* daoApplyGain: out = in * gain[0], or in * gain[k] (modal) */
struct GainStage {
    daoGpuStage base;
    IMAGE *gain;
    uint64_t c0;
    int n, modal;
    float *dGain;
};

__global__ void applyGainKernel(const float *in, const float *gain, float *out, int n, int modal)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k < n)
        out[k] = in[k] * gain[modal ? k : 0];
}

static int gainUpdate(daoGpuStage *b, cudaStream_t st)
{
    GainStage *g = (GainStage *) b;
    (void) st;
    if (g->c0 == cnt0(g->gain))
        return 0;
    CUDA_OK(cudaMemcpy(g->dGain, g->gain->array.F, (g->modal ? g->n : 1) * sizeof(float),
                       cudaMemcpyHostToDevice), "upload gain");
    g->c0 = cnt0(g->gain);
    return 1;
}

static int gainRun(daoGpuStage *b, cudaStream_t st)
{
    GainStage *g = (GainStage *) b;
    applyGainKernel<<<(g->n + 255) / 256, 256, 0, st>>>((const float *) b->in->d, g->dGain,
                                                          (float *) b->out->d, g->n, g->modal);
    return cudaGetLastError() == cudaSuccess;
}

static void gainDestroy(daoGpuStage *b)
{
    GainStage *g = (GainStage *) b;
    cudaFree(g->dGain);
    free(g);
}

extern "C" daoGpuStage *daoGpuApplyGainCreate(daoGpuPort *in, IMAGE *gain, daoGpuPort *out, int modal)
{
    GainStage *g = (GainStage *) calloc(1, sizeof *g);
    g->base.name = "applyGain";
    g->base.in = in;
    g->base.out = out;
    g->base.cnt2FromIn = 1;
    g->base.update = gainUpdate;
    g->base.run = gainRun;
    g->base.destroy = gainDestroy;
    g->gain = gain;
    g->n = (int) in->shm->md[0].nelement;
    g->modal = modal;
    if (in->shm->md[0].atype != _DATATYPE_FLOAT || gain->md[0].atype != _DATATYPE_FLOAT
        || out->shm->md[0].atype != _DATATYPE_FLOAT || (long) out->shm->md[0].nelement < g->n
        || (modal && (long) gain->md[0].nelement < g->n)) {
        daoError("applyGain: float SHMs of matching sizes expected (%s, %s, %s)\n", in->shm->name,
                 gain->name, out->shm->name);
        free(g);
        return NULL;
    }
    cudaMalloc(&g->dGain, g->n * sizeof(float));
    g->c0 = cnt0(gain) - 1;
    return &g->base;
}

/* ------------------------------------------------------- leakyIntegrator */
/* daoLeakyIntegrator: the output is the integrator's state.
 *   loop closed, enabled:  out = leak * out - gain * (in - offset)   (NaN input -> 0),
 *                          then minus its mean (unless keepPiston), clipped to +-clip
 *   loop open, enabled:    out = 0, published every frame
 *   disabled:              out = 0 published once, then nothing (not even written)
 * The mode is read by the kernel from pinned host memory, set in update(): the loop
 * opening or closing needs no graph capture. */
enum { INTEG_RUN, INTEG_ZERO, INTEG_IDLE };

struct IntegHost {
    int mode;
};

struct IntegStage {
    daoGpuStage base;
    IMAGE *loop, *enable;                            /* enable may be NULL: always on */
    Param gain, leak, offset;
    int n, modal, keepPiston, hasOffset, zeroSent;
    float clip;
    IntegHost *host, *dHost;                         /* pinned, mapped */
};

__global__ void leakyIntegratorKernel(const volatile IntegHost *h, const float *in, const float *gain,
                                      const float *leak, const float *offset, float *out, int n, int modal,
                                      int keepPiston, float clip)
{
    const int mode = h->mode;                        /* the same for every thread */
    if (mode == INTEG_IDLE)
        return;
    float sum = 0.f;
    for (int k = threadIdx.x; k < n; k += blockDim.x) {
        float v = 0.f;
        if (mode == INTEG_RUN) {
            float x = in[k];
            if (isnan(x))
                x = 0.f;
            if (offset)
                x -= offset[k];
            v = leak[modal ? k : 0] * out[k] - gain[modal ? k : 0] * x;
        }
        out[k] = v;
        sum += v;
    }
    if (mode != INTEG_RUN)
        return;
    const float mean = keepPiston ? 0.f : blockSum(sum) / n;
    for (int k = threadIdx.x; k < n; k += blockDim.x)
        out[k] = fminf(fmaxf(out[k] - mean, -clip), clip);
}

static double scalarValue(const IMAGE *im)
{
    switch (im->md[0].atype) {
    case _DATATYPE_FLOAT: return im->array.F[0];
    case _DATATYPE_DOUBLE: return im->array.D[0];
    case _DATATYPE_UINT32: return im->array.UI32[0];
    case _DATATYPE_INT32: return im->array.SI32[0];
    case _DATATYPE_UINT8: return im->array.UI8[0];
    default: return 0;
    }
}

static int integUpdate(daoGpuStage *b, cudaStream_t)
{
    IntegStage *g = (IntegStage *) b;
    int r1 = paramSync(&g->gain), r2 = paramSync(&g->leak), r3 = g->hasOffset ? paramSync(&g->offset) : 0;
    if (r1 < 0 || r2 < 0 || r3 < 0)
        return -1;
    if (gParamPhase == DAO_GPU_PARAMS_BACKGROUND)    /* the switches are read once per frame, before it */
        return r1 || r2 || r3;
    const int enabled = !g->enable || scalarValue(g->enable) == 1;
    const int closed = scalarValue(g->loop) == 1;
    int publish = 1;
    if (!enabled) {                                  /* zeros once, then silent */
        publish = !g->zeroSent;
        g->host->mode = g->zeroSent ? INTEG_IDLE : INTEG_ZERO;
        g->zeroSent = 1;
    } else {
        g->zeroSent = 0;
        g->host->mode = closed ? INTEG_RUN : INTEG_ZERO;
    }
    daoGpuStageSetPublish(b, publish);
    return r1 || r2 || r3;
}

static int integRun(daoGpuStage *b, cudaStream_t st)
{
    IntegStage *g = (IntegStage *) b;
    leakyIntegratorKernel<<<1, 256, 0, st>>>(g->dHost, (const float *) b->in->d, (const float *) g->gain.d,
                                             (const float *) g->leak.d,
                                             g->hasOffset ? (const float *) g->offset.d : NULL,
                                             (float *) b->out->d, g->n, g->modal, g->keepPiston, g->clip);
    return cudaGetLastError() == cudaSuccess;
}

static void integDestroy(daoGpuStage *b)
{
    IntegStage *g = (IntegStage *) b;
    paramFree(&g->gain);
    paramFree(&g->leak);
    if (g->hasOffset)
        paramFree(&g->offset);
    cudaFreeHost(g->host);
    free(g);
}

extern "C" daoGpuStage *daoGpuLeakyIntegratorCreate(daoGpuPort *in, IMAGE *loop, IMAGE *gain, IMAGE *leak,
                                                    IMAGE *enable, IMAGE *offset, int modal, int keepPiston,
                                                    float clip, daoGpuPort *out)
{
    const long n = nelem(in), per = modal ? n : 1;
    if (!isFloat(in) || !isFloat(out) || !isFloat(gain) || !isFloat(leak) || nelem(out) < n
        || nelem(gain) < per || nelem(leak) < per || (offset && (!isFloat(offset) || nelem(offset) < n))) {
        daoError("leakyIntegrator: float SHMs expected, out and offset of %ld values, gain and leak of %ld "
                 "(%s -> %s)\n", n, per, in->shm->name, out->shm->name);
        return NULL;
    }
    IntegStage *g = (IntegStage *) calloc(1, sizeof *g);
    g->base.name = "leakyIntegrator";
    g->base.in = in;
    g->base.out = out;
    g->base.cnt2FromIn = 1;
    g->base.update = integUpdate;
    g->base.run = integRun;
    g->base.destroy = integDestroy;
    g->loop = loop;
    g->enable = enable;
    g->n = (int) n;
    g->modal = modal;
    g->keepPiston = keepPiston;
    g->clip = clip;
    g->hasOffset = offset != NULL;
    if (!paramInit(&g->gain, gain, per * sizeof(float)) || !paramInit(&g->leak, leak, per * sizeof(float))
        || (offset && !paramInit(&g->offset, offset, n * sizeof(float)))
        || cudaHostAlloc((void **) &g->host, sizeof *g->host, cudaHostAllocMapped) != cudaSuccess
        || cudaHostGetDevicePointer((void **) &g->dHost, g->host, 0) != cudaSuccess) {
        daoError("leakyIntegrator: GPU allocation failed\n");
        free(g);
        return NULL;
    }
    g->host->mode = INTEG_ZERO;
    daoInfo("leakyIntegrator: %s -> %s, %s gain/leak, loop %s%s%s, %s, clip %g\n", in->shm->name, out->shm->name,
            modal ? "per-value" : "scalar", loop->name, enable ? ", enable " : "", enable ? enable->name : "",
            keepPiston ? "piston kept" : "piston removed", clip);
    return &g->base;
}

/* ----------------------------------------------------------- modalFilter */
/* The controller of each mode, a filter of order M <= FILTER_MAX (the coefficients and
 * their layout are those of daoChaosController):
 *   a0 u[k] = -(b0 y'[k] + ... + bM y'[k-M]) - a1 u[k-1] - ... - aM u[k-M],  y' = y - offset
 * The kernel only does u = c - g * y (g = b0 / a0). c, everything that comes from the
 * past, is computed on the host once the frame is published (filterPost), in double.
 *   advanced == 0:  b0 = gain, a0 = 1, a1 = -leak: the leaky integrator, unclipped
 *   advanced == 1:  the coefficients of A and B, read when `advanced` is written
 * Loop open: u = 0, published every frame, and the past is forgotten.
 * Where the DM command passes +-limit, the past keeps what the DM received (anti-windup):
 * u -= C2M . (command - clipped command).
 * truncate == 1: on such a frame, the last modes are also forgotten, TRUNCATE_STEP by TRUNCATE_STEP
 * until the command without them peaks below TRUNCATE_PEAK * limit (never: all kept), as
 * daoChaosController does. cnt1 of truncate: how many times since the loop closed, cnt2: modes kept. */
#define FILTER_MAX 3
#define TRUNCATE_STEP 25
#define TRUNCATE_PEAK 0.9

struct FilterStage {
    daoGpuStage base;
    IMAGE *loop, *gain, *leak, *ctrlA, *ctrlB, *advanced, *offset, *command, *c2m, *m2c, *truncate;
    double limit;
    int n, order, on, past;                          /* past: frames since the loop closed, <= order */
    uint64_t c0advanced, c0m2c;
    float *modes, *rest;                             /* M2C, mode after mode (n x nAct); the command without some */
    double *a, *b;                                   /* n x (order + 1), copies of A and B */
    double *u, *y;                                   /* n x order: the last frames, newest first */
    double *c, *g;
    int closed, *dClosed;                            /* the loop switch, and its copy on the GPU */
    float *hCgy, *dCg;                               /* c, g and y (n values each), pinned; c, g on the GPU */
};

__global__ void modalFilterKernel(const int *closed, const float *cg, const float *y, float *u, int n)
{
    const int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= n)
        return;
    const float v = cg[k] - cg[n + k] * (isfinite(y[k]) ? y[k] : 0.f);
    u[k] = *closed && isfinite(v) ? v : 0.f;
}

static double coefficient(const IMAGE *im, long k)
{
    return im->md[0].atype == _DATATYPE_DOUBLE ? im->array.D[k] : im->array.F[k];
}

/* c and g of the next frame */
static int filterPrepare(FilterStage *f)
{
    const int M = f->order;
    if (f->c0advanced != cnt0(f->advanced)) {
        f->c0advanced = cnt0(f->advanced);
        f->on = scalarValue(f->advanced) == 1;
        for (long k = 0; k < (long) f->n * (M + 1) && f->on; k++) {
            f->a[k] = coefficient(f->ctrlA, k);
            f->b[k] = coefficient(f->ctrlB, k);
        }
        daoInfo("modalFilter: %s\n", f->on ? "filter coefficients (re)loaded" : "gain and leak");
    }
    for (int j = 0; j < f->n; j++) {
        const double classicA[FILTER_MAX + 1] = {1, -f->leak->array.F[j]}, classicB[FILTER_MAX + 1] = {f->gain->array.F[j]};
        const double *a = f->on ? f->a + j * (M + 1) : classicA, *b = f->on ? f->b + j * (M + 1) : classicB;
        const double *u = f->u + j * M, *y = f->y + j * M, offset = f->offset ? f->offset->array.F[j] : 0;
        double sum = offset * b[0];
        for (int i = 1; i <= f->past; i++)
            sum -= b[i] * (y[i - 1] - offset) + a[i] * u[i - 1];
        f->c[j] = a[0] != 0 ? sum / a[0] : 0;        /* a0 = 0: a mode without filter, u = 0 */
        f->g[j] = a[0] != 0 ? b[0] / a[0] : 0;
        f->hCgy[j] = (float) f->c[j];
        f->hCgy[f->n + j] = (float) f->g[j];
    }
    /* on the GPU before the next frame: read over PCIe by the kernel, they cost it several us */
    return cudaMemcpy(f->dCg, f->hCgy, 2 * f->n * sizeof(float), cudaMemcpyHostToDevice) == cudaSuccess;
}

/* The M2C, mode after mode: the products below then run on contiguous values */
static void filterReadModes(FilterStage *f)
{
    if (!f->truncate || f->c0m2c == cnt0(f->m2c))
        return;
    f->c0m2c = cnt0(f->m2c);
    const long nAct = f->command->md[0].nelement, w = f->m2c->md[0].size[1];
    for (long i = 0; i < nAct; i++)
        for (int j = 0; j < f->n; j++)
            f->modes[j * nAct + i] = f->m2c->array.F[i * w + j];
}

/* The number of modes to keep on a limited frame, from the command and the u it was made with */
static int filterKeep(FilterStage *f)
{
    const long nAct = f->command->md[0].nelement;
    int keep = f->n;
    while (keep > 0 && f->u[(keep - 1) * f->order] == 0)     /* slots without a mode */
        keep--;
    memcpy(f->rest, f->command->array.F, nAct * sizeof(float));
    while (keep > 0) {
        const int from = keep > TRUNCATE_STEP ? keep - TRUNCATE_STEP : 0;
        for (int j = from; j < keep; j++) {
            const float u = (float) f->u[j * f->order], *mode = f->modes + j * nAct;
            for (long i = 0; i < nAct; i++)
                f->rest[i] -= mode[i] * u;
        }
        keep = from;
        float peak = 0;
        for (long i = 0; i < nAct; i++)
            peak = fmaxf(peak, fabsf(f->rest[i]));
        if (peak < TRUNCATE_PEAK * f->limit)
            return keep;
    }
    return f->n;
}

/* The frame's command and input become the past */
static int filterPost(daoGpuStage *s, cudaStream_t st)
{
    FilterStage *f = (FilterStage *) s;
    const int n = f->n, M = f->order;
    float *y = f->hCgy + 2 * n;
    if (cudaMemcpyAsync(y, s->in->d, n * sizeof(float), cudaMemcpyDefault, st) != cudaSuccess
        || cudaStreamSynchronize(st) != cudaSuccess)
        return 0;
    filterReadModes(f);
    if (!f->closed) {
        f->past = 0;
        return filterPrepare(f);
    }
    for (int j = 0; j < n; j++) {
        const double yj = isfinite(y[j]) ? y[j] : 0, uj = f->c[j] - f->g[j] * yj;
        memmove(f->u + j * M + 1, f->u + j * M, (M - 1) * sizeof(double));
        memmove(f->y + j * M + 1, f->y + j * M, (M - 1) * sizeof(double));
        f->u[j * M] = isfinite(uj) ? uj : 0;
        f->y[j * M] = yj;
    }
    if (f->truncate && f->past == 0)
        f->truncate->md[0].cnt1 = 0;
    if (f->past < M)
        f->past++;
    const long nAct = f->command ? f->command->md[0].nelement : 0;
    int keep = n;
    if (f->truncate && scalarValue(f->truncate) == 1)
        for (long i = 0; i < nAct; i++)
            if (fabsf(f->command->array.F[i]) > f->limit) {
                keep = filterKeep(f);                /* before u is corrected below */
                break;
            }
    for (long i = 0; i < nAct; i++) {                /* usually none is beyond the limit */
        const double v = f->command->array.F[i], excess = v - fmin(fmax(v, -f->limit), f->limit);
        for (int j = 0; j < n && excess != 0 && isfinite(excess); j++)
            f->u[j * M] -= f->c2m->array.F[j * nAct + i] * excess;
    }
    if (keep < n) {
        for (int k = keep * M; k < n * M; k++) {
            f->u[k] = 0;
            f->y[k] = f->offset ? f->offset->array.F[k / M] : 0;
        }
        f->truncate->md[0].cnt1++;
        f->truncate->md[0].cnt2 = keep;
    }
    return filterPrepare(f);
}

static int filterUpdate(daoGpuStage *b, cudaStream_t)
{
    FilterStage *f = (FilterStage *) b;
    const int closed = scalarValue(f->loop) == 1;
    if (gParamPhase == DAO_GPU_PARAMS_BACKGROUND || closed == f->closed)   /* read once per frame, before it */
        return 0;
    f->closed = closed;
    return cudaMemcpy(f->dClosed, &closed, sizeof closed, cudaMemcpyHostToDevice) == cudaSuccess ? 0 : -1;
}

static int filterRun(daoGpuStage *b, cudaStream_t st)
{
    FilterStage *f = (FilterStage *) b;
    modalFilterKernel<<<(f->n + 255) / 256, 256, 0, st>>>(f->dClosed, f->dCg, (const float *) b->in->d,
                                                          (float *) b->out->d, f->n);
    return cudaGetLastError() == cudaSuccess;
}

static void filterDestroy(daoGpuStage *b)
{
    FilterStage *f = (FilterStage *) b;
    cudaFree(f->dClosed);
    cudaFreeHost(f->hCgy);
    cudaFree(f->dCg);
    free(f->modes);
    free(f->a);                                      /* one block for all the double arrays */
    free(f);
}

extern "C" daoGpuStage *daoGpuModalFilterCreate(daoGpuPort *in, IMAGE *loop, IMAGE *gain, IMAGE *leak,
                                                IMAGE *ctrlA, IMAGE *ctrlB, IMAGE *advanced, IMAGE *offset,
                                                IMAGE *command, IMAGE *c2m, float limit, IMAGE *m2c, IMAGE *truncate,
                                                daoGpuPort *out)
{
    const long n = nelem(in), taps = ctrlA->md[0].size[0], M = taps - 1;
    auto isCoeff = [&](const IMAGE *im) {
        return (isFloat(im) || im->md[0].atype == _DATATYPE_DOUBLE) && im->md[0].size[0] == ctrlA->md[0].size[0]
               && (long) im->md[0].nelement == n * taps;
    };
    if (!isFloat(in) || !isFloat(out) || !isFloat(gain) || !isFloat(leak) || nelem(out) < n || nelem(gain) < n
        || nelem(leak) < n || (offset && (!isFloat(offset) || nelem(offset) < n))) {
        daoError("modalFilter: float SHMs of %ld values expected (%s -> %s)\n", n, in->shm->name, out->shm->name);
        return NULL;
    }
    if (M < 1 || M > FILTER_MAX || !isCoeff(ctrlA) || !isCoeff(ctrlB)) {
        daoError("modalFilter: %s and %s must be (order + 1) x %ld, order 1 to %d, float or double\n", ctrlA->name,
                 ctrlB->name, n, FILTER_MAX);
        return NULL;
    }
    if (command && (!c2m || !isFloat(command) || !isFloat(c2m) || (long) c2m->md[0].size[0] < n
                    || c2m->md[0].size[1] != command->md[0].nelement)) {
        daoError("modalFilter: %s needs a float c2m of %ld modes x its %ld values\n", command->name, n,
                 (long) command->md[0].nelement);
        return NULL;
    }
    if (truncate && (!command || !m2c || !isFloat(m2c) || m2c->md[0].size[0] != command->md[0].nelement
                     || (long) m2c->md[0].size[1] < n)) {
        daoError("modalFilter: %s needs the command and a float m2c of its values x %ld modes\n", truncate->name, n);
        return NULL;
    }
    FilterStage *f = (FilterStage *) calloc(1, sizeof *f);
    f->base.name = "modalFilter";
    f->base.in = in;
    f->base.out = out;
    f->base.cnt2FromIn = 1;
    f->base.update = filterUpdate;
    f->base.run = filterRun;
    f->base.post = filterPost;
    f->base.destroy = filterDestroy;
    f->loop = loop;
    f->gain = gain;
    f->leak = leak;
    f->ctrlA = ctrlA;
    f->ctrlB = ctrlB;
    f->advanced = advanced;
    f->offset = offset;
    f->command = command;
    f->c2m = c2m;
    f->limit = limit;
    f->m2c = m2c;
    f->truncate = truncate;
    f->n = (int) n;
    f->order = (int) M;
    f->c0advanced = ~cnt0(advanced);                 /* read at once */
    f->a = (double *) calloc(n * (2 * taps + 2 * M + 2), sizeof(double));
    f->b = f->a + n * taps;
    f->u = f->b + n * taps;
    f->y = f->u + n * M;
    f->c = f->y + n * M;
    f->g = f->c + n;
    if (truncate) {
        const long nAct = command->md[0].nelement;
        f->modes = (float *) malloc((n + 1) * nAct * sizeof(float));
        f->rest = f->modes + n * nAct;
        f->c0m2c = ~cnt0(m2c);
        filterReadModes(f);
    }
    f->closed = -1;                                  /* copied at the first update */
    if (cudaMalloc(&f->dClosed, sizeof(int)) != cudaSuccess
        || cudaHostAlloc((void **) &f->hCgy, 3 * n * sizeof(float), cudaHostAllocDefault) != cudaSuccess
        || cudaMalloc(&f->dCg, 2 * n * sizeof(float)) != cudaSuccess || !filterPrepare(f)) {
        daoError("modalFilter: allocation failed\n");
        filterDestroy(&f->base);
        return NULL;
    }
    daoInfo("modalFilter: %s -> %s, %ld modes, order %ld at most, loop %s%s%s\n", in->shm->name, out->shm->name, n,
            M, loop->name, command ? ", anti-windup on " : "", command ? command->name : "");
    return &f->base;
}

/* ======================================================== pixel stages */
/* ------------------------------------------------------- pixelCalibrate */
/* daoPixelCalibrate: out = (raw - bg) * ff over the output's size */
struct PixCalStage {
    daoGpuStage base;
    Param ff, bg;
    int n;
};

template <typename T>
__global__ void pixelCalibrateKernel(const T *raw, const float *bg, const float *ff, float *out, int n)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k < n)
        out[k] = ((float) raw[k] - bg[k]) * ff[k];
}

static int pixCalUpdate(daoGpuStage *b, cudaStream_t)
{
    PixCalStage *c = (PixCalStage *) b;
    int r1 = paramSync(&c->ff), r2 = paramSync(&c->bg);
    return r1 < 0 || r2 < 0 ? -1 : r1 | r2;
}

static int pixCalRun(daoGpuStage *b, cudaStream_t st)
{
    PixCalStage *c = (PixCalStage *) b;
    int blocks = (c->n + 255) / 256;
    switch (b->in->shm->md[0].atype) {
#define PC_CASE(ATYPE, T)                                                                           \
    case ATYPE:                                                                                     \
        pixelCalibrateKernel<T><<<blocks, 256, 0, st>>>((const T *) b->in->d, (const float *) c->bg.d, \
                                                        (const float *) c->ff.d, (float *) b->out->d, c->n); \
        break;
    DAO_FOR_EACH_PIXEL_TYPE(PC_CASE)
#undef PC_CASE
    default:
        daoError("%s: unsupported raw image type %d\n", b->name, (int) b->in->shm->md[0].atype);
        return 0;
    }
    return cudaGetLastError() == cudaSuccess;
}

static void pixCalDestroy(daoGpuStage *b)
{
    PixCalStage *c = (PixCalStage *) b;
    paramFree(&c->ff);
    paramFree(&c->bg);
    free(c);
}

extern "C" daoGpuStage *daoGpuPixelCalibrateCreate(daoGpuPort *raw, IMAGE *ff, IMAGE *bg, daoGpuPort *out)
{
    long n = nelem(out);
    if (!isFloat(out) || !isFloat(ff) || !isFloat(bg) || nelem(raw) < n || nelem(ff) < n || nelem(bg) < n) {
        daoError("pixelCalibrate: float %s, %s, %s at least as large as %s expected\n", out->shm->name,
                 ff->name, bg->name, out->shm->name);
        return NULL;
    }
    PixCalStage *c = (PixCalStage *) calloc(1, sizeof *c);
    c->base.name = "pixelCalibrate";
    c->base.in = raw;
    c->base.out = out;
    c->base.cnt2FromIn = 1;
    c->base.update = pixCalUpdate;
    c->base.run = pixCalRun;
    c->base.destroy = pixCalDestroy;
    c->n = (int) n;
    if (!paramInit(&c->ff, ff, n * sizeof(float)) || !paramInit(&c->bg, bg, n * sizeof(float))) {
        pixCalDestroy(&c->base);
        return NULL;
    }
    return &c->base;
}

/* ---------------------------------------------------------- pixelExtract */
/* daoPixelExtract: out[k] = in[lut[k]], lut = positions of mask == 1 */
struct ExtractStage {
    daoGpuStage base;
    IMAGE *mask;
    uint64_t c0mask;
    int n;
    int *dLut;
    size_t esize;
};

template <typename T>
__global__ void gatherKernel(const T *in, const int *lut, T *out, int n)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k < n)
        out[k] = in[lut[k]];
}

/* (Re)build a mask LUT on the GPU; the output must hold every extracted pixel. */
static int lutSync(IMAGE *mask, uint64_t *c0, long imSize, int **dLut, int *n, const daoGpuPort *out,
                   const char *name)
{
    if (*c0 == cnt0(mask))
        return 0;
    *c0 = cnt0(mask);
    int nn;
    int *lut = maskLut(mask, imSize, &nn);
    if (nn > nelem(out)) {
        daoError("%s: %s selects %d pixels, %s holds %ld\n", name, mask->name, nn, out->shm->name, nelem(out));
        free(lut);
        return -1;
    }
    cudaFree(*dLut);
    *dLut = NULL;
    if (cudaMalloc(dLut, (nn > 0 ? nn : 1) * sizeof(int)) != cudaSuccess
        || cudaMemcpy(*dLut, lut, nn * sizeof(int), cudaMemcpyHostToDevice) != cudaSuccess) {
        daoError("%s: cannot upload %s\n", name, mask->name);
        free(lut);
        return -1;
    }
    free(lut);
    *n = nn;
    daoInfo("%s: %d pixels selected by %s\n", name, nn, mask->name);
    return 1;
}

static int extractUpdate(daoGpuStage *b, cudaStream_t)
{
    ExtractStage *e = (ExtractStage *) b;
    return lutSync(e->mask, &e->c0mask, nelem(b->in), &e->dLut, &e->n, b->out, b->name);
}

static int extractRun(daoGpuStage *b, cudaStream_t st)
{
    ExtractStage *e = (ExtractStage *) b;
    int blocks = (e->n + 255) / 256;
    if (e->n == 0)
        return 1;
    switch (e->esize) {
    case 1: gatherKernel<uint8_t><<<blocks, 256, 0, st>>>((const uint8_t *) b->in->d, e->dLut, (uint8_t *) b->out->d, e->n); break;
    case 2: gatherKernel<uint16_t><<<blocks, 256, 0, st>>>((const uint16_t *) b->in->d, e->dLut, (uint16_t *) b->out->d, e->n); break;
    case 4: gatherKernel<uint32_t><<<blocks, 256, 0, st>>>((const uint32_t *) b->in->d, e->dLut, (uint32_t *) b->out->d, e->n); break;
    default: gatherKernel<uint64_t><<<blocks, 256, 0, st>>>((const uint64_t *) b->in->d, e->dLut, (uint64_t *) b->out->d, e->n); break;
    }
    return cudaGetLastError() == cudaSuccess;
}

static void extractDestroy(daoGpuStage *b)
{
    ExtractStage *e = (ExtractStage *) b;
    cudaFree(e->dLut);
    free(e);
}

extern "C" daoGpuStage *daoGpuPixelExtractCreate(daoGpuPort *in, IMAGE *mask, daoGpuPort *out)
{
    size_t es = elemSize(in->shm->md[0].atype);
    if (out->shm->md[0].atype != in->shm->md[0].atype || mask->md[0].atype != _DATATYPE_UINT32
        || nelem(mask) < nelem(in) || es == 0 || es > 8) {
        daoError("pixelExtract: %s and %s of the same type and a uint32 mask %s expected\n", in->shm->name,
                 out->shm->name, mask->name);
        return NULL;
    }
    ExtractStage *e = (ExtractStage *) calloc(1, sizeof *e);
    e->base.name = "pixelExtract";
    e->base.in = in;
    e->base.out = out;
    e->base.cnt2FromIn = 1;
    e->base.update = extractUpdate;
    e->base.run = extractRun;
    e->base.destroy = extractDestroy;
    e->mask = mask;
    e->c0mask = cnt0(mask) - 1;
    e->esize = es;
    return &e->base;
}

/* ------------------------------------------------ pixelSubstractExtract* */
/* mode SUB:        out = (in - sub)[lut]            (/ norm[0] with a norm SHM)
 * mode NORM:       out = (in - sub)[lut] / sum(max(in - sub, 1))  (sum in double)
 * mode NORM_IMAGE: out = in[lut] / sum(in[lut]) - sub[lut]         (sum in double) */
enum { SUBX_SUB, SUBX_NORM, SUBX_NORM_IMAGE };

struct SubExtractStage {
    daoGpuStage base;
    int mode;
    IMAGE *mask;
    uint64_t c0mask;
    Param sub, norm;
    int hasNorm;
    int n;
    int *dLut;
    double *dSum;
};

template <typename T>
__global__ void subExtractKernel(const T *in, const T *sub, const int *lut, const T *norm, T *out, int n)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k < n) {
        int i = lut[k];
        T v = in[i] - sub[i];
        out[k] = norm ? (T) (v / norm[0]) : v;
    }
}

__global__ void subExtractSumKernel(const float *in, const float *sub, const int *lut, double *sum, int n,
                                    int mode)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    double v = 0.0;
    if (k < n) {
        int i = lut[k];
        if (mode == SUBX_NORM) {
            double pv = (double) (in[i] - sub[i]);
            v = pv < 1.0 ? 1.0 : pv;
        } else {
            v = (double) in[i];
        }
    }
    for (int o = 16; o > 0; o >>= 1)
        v += __shfl_down_sync(0xffffffffu, v, o);
    if ((threadIdx.x & 31) == 0)
        atomicAddDouble(sum, v);
}

__global__ void subExtractNormKernel(const float *in, const float *sub, const int *lut, const double *sum,
                                     float *out, int n, int mode)
{
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    double total = *sum;
    if (k < n && total != 0.0) {                     /* the CPU tools leave the output as is */
        int i = lut[k];
        float inv = (float) (1.0 / total);
        out[k] = mode == SUBX_NORM ? (in[i] - sub[i]) * inv : in[i] * inv - sub[i];
    }
}

static int subxUpdate(daoGpuStage *b, cudaStream_t)
{
    SubExtractStage *e = (SubExtractStage *) b;
    int r = lutSync(e->mask, &e->c0mask, nelem(b->in), &e->dLut, &e->n, b->out, b->name);
    int r1 = paramSync(&e->sub), r2 = e->hasNorm ? paramSync(&e->norm) : 0;
    return r < 0 || r1 < 0 || r2 < 0 ? -1 : r | r1 | r2;
}

static int subxRun(daoGpuStage *b, cudaStream_t st)
{
    SubExtractStage *e = (SubExtractStage *) b;
    int blocks = (e->n + 255) / 256;
    if (e->n == 0)
        return 1;
    if (e->mode != SUBX_SUB) {
        cudaMemsetAsync(e->dSum, 0, sizeof(double), st);
        subExtractSumKernel<<<blocks, 256, 0, st>>>((const float *) b->in->d, (const float *) e->sub.d, e->dLut,
                                                    e->dSum, e->n, e->mode);
        subExtractNormKernel<<<blocks, 256, 0, st>>>((const float *) b->in->d, (const float *) e->sub.d, e->dLut,
                                                     e->dSum, (float *) b->out->d, e->n, e->mode);
        return cudaGetLastError() == cudaSuccess;
    }
    uint8_t atype = b->in->shm->md[0].atype;
    /* like the CPU tool, the norm only applies to floating-point images */
    bool fp = atype == _DATATYPE_FLOAT || atype == _DATATYPE_DOUBLE;
    const void *norm = e->hasNorm && fp ? e->norm.d : NULL;
    switch (atype) {
#define SX_CASE(ATYPE, T)                                                                                   \
    case ATYPE:                                                                                             \
        subExtractKernel<T><<<blocks, 256, 0, st>>>((const T *) b->in->d, (const T *) e->sub.d, e->dLut,     \
                                                    (const T *) norm, (T *) b->out->d, e->n);               \
        break;
    DAO_FOR_EACH_PIXEL_TYPE(SX_CASE)
#undef SX_CASE
    default:
        daoError("%s: unsupported image type %d\n", b->name, (int) atype);
        return 0;
    }
    return cudaGetLastError() == cudaSuccess;
}

static void subxDestroy(daoGpuStage *b)
{
    SubExtractStage *e = (SubExtractStage *) b;
    cudaFree(e->dLut);
    cudaFree(e->dSum);
    paramFree(&e->sub);
    if (e->hasNorm)
        paramFree(&e->norm);
    free(e);
}

static daoGpuStage *subxCreate(const char *name, int mode, daoGpuPort *in, IMAGE *sub, IMAGE *mask, IMAGE *norm,
                               daoGpuPort *out)
{
    uint8_t atype = in->shm->md[0].atype;
    if (sub->md[0].atype != atype || out->shm->md[0].atype != atype || nelem(sub) < nelem(in)
        || mask->md[0].atype != _DATATYPE_UINT32 || nelem(mask) < nelem(in)
        || (mode != SUBX_SUB && atype != _DATATYPE_FLOAT) || (norm && norm->md[0].atype != atype)) {
        daoError("%s: %s, %s and %s of the same type%s and a uint32 mask %s expected\n", name, in->shm->name,
                 sub->name, out->shm->name, mode != SUBX_SUB ? " (float)" : "", mask->name);
        return NULL;
    }
    SubExtractStage *e = (SubExtractStage *) calloc(1, sizeof *e);
    e->base.name = name;
    e->base.in = in;
    e->base.out = out;
    e->base.cnt2FromIn = 1;
    e->base.update = subxUpdate;
    e->base.run = subxRun;
    e->base.destroy = subxDestroy;
    e->mode = mode;
    e->mask = mask;
    e->c0mask = cnt0(mask) - 1;
    e->hasNorm = norm != NULL;
    if (!paramInit(&e->sub, sub, nelem(in) * elemSize(atype))
        || (norm && !paramInit(&e->norm, norm, elemSize(atype)))
        || cudaMalloc(&e->dSum, sizeof(double)) != cudaSuccess) {
        daoError("%s: out of GPU memory\n", name);
        subxDestroy(&e->base);
        return NULL;
    }
    return &e->base;
}

extern "C" daoGpuStage *daoGpuPixelSubstractExtractCreate(daoGpuPort *in, IMAGE *sub, IMAGE *mask, IMAGE *norm,
                                                          daoGpuPort *out)
{
    return subxCreate("pixelSubstractExtract", SUBX_SUB, in, sub, mask, norm, out);
}

extern "C" daoGpuStage *daoGpuPixelSubstractExtractNormCreate(daoGpuPort *in, IMAGE *sub, IMAGE *mask,
                                                              daoGpuPort *out)
{
    return subxCreate("pixelSubstractExtractNorm", SUBX_NORM, in, sub, mask, NULL, out);
}

extern "C" daoGpuStage *daoGpuPixelSubstractExtractNormImageCreate(daoGpuPort *in, IMAGE *sub, IMAGE *mask,
                                                                   daoGpuPort *out)
{
    return subxCreate("pixelSubstractExtractNormImage", SUBX_NORM_IMAGE, in, sub, mask, NULL, out);
}

/* ------------------------------------------------------- descrambleOcam2 */
/* daoDescrambleOcam2: out[i] = little-endian uint16 at byte offset off[i] of the raw
 * frame. binning 1: off[i] from the LUT like the CPU tool; binning 2: the tool's
 * fixed 240x240 layout (two batches of 7200 samples, the rest zeroed). */
#define OCAM2_BATCH 7200
#define OCAM2_BIN_OFFSET 43200
#define OCAM2_BIN_ZERO_FROM 14400
#define OCAM2_BIN_SIZE (240 * 240)

struct DescrambleStage {
    daoGpuStage base;
    IMAGE *lut;
    uint64_t c0lut;
    int binning, n;
    int *dOff;
};

__global__ void descrambleKernel(const uint8_t *raw, const int *off, uint16_t *out, int nOff, int n)
{
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < nOff) {
        int o = off[i];
        out[i] = (uint16_t) ((raw[o + 1] << 8) | raw[o]);
    } else if (i < n) {
        out[i] = 0;
    }
}

static int descrambleUpdate(daoGpuStage *b, cudaStream_t)
{
    DescrambleStage *d = (DescrambleStage *) b;
    if (d->c0lut == cnt0(d->lut))
        return 0;
    d->c0lut = cnt0(d->lut);
    int imgWidth = b->in->shm->md[0].size[0];
    int nOff = d->binning == 2 ? 2 * OCAM2_BATCH : d->n;
    int *off = (int *) malloc(nOff * sizeof(int));
    const int32_t *lut = d->lut->array.SI32;
    for (int i = 0; i < nOff; i++) {
        if (d->binning == 2)          /* same samples as the CPU tool */
            off[i] = i < OCAM2_BATCH ? lut[i * 2] * 2 : lut[(i - OCAM2_BATCH) * 2 + OCAM2_BIN_OFFSET] * 2;
        else
            off[i] = lut[i] / (imgWidth / 2) * imgWidth + (lut[i] % (imgWidth / 2)) * 2;
        if (off[i] < 0 || off[i] + 1 >= nelem(b->in)) {
            daoError("%s: %s points outside %s\n", b->name, d->lut->name, b->in->shm->name);
            free(off);
            return -1;
        }
    }
    int r = cudaMemcpy(d->dOff, off, nOff * sizeof(int), cudaMemcpyHostToDevice) == cudaSuccess ? 1 : -1;
    free(off);
    return r;
}

static int descrambleRun(daoGpuStage *b, cudaStream_t st)
{
    DescrambleStage *d = (DescrambleStage *) b;
    int nOff = d->binning == 2 ? 2 * OCAM2_BATCH : d->n;
    int n = d->binning == 2 ? OCAM2_BIN_SIZE : d->n;
    /* binning 2 writes the two batches at [0, 7200) and [7200, 14400), then zeros */
    descrambleKernel<<<(n + 255) / 256, 256, 0, st>>>((const uint8_t *) b->in->d, d->dOff,
                                                       (uint16_t *) b->out->d, nOff, n);
    return cudaGetLastError() == cudaSuccess;
}

static void descrambleDestroy(daoGpuStage *b)
{
    DescrambleStage *d = (DescrambleStage *) b;
    cudaFree(d->dOff);
    free(d);
}

extern "C" daoGpuStage *daoGpuDescrambleOcam2Create(daoGpuPort *raw, IMAGE *lut, int binning, daoGpuPort *out)
{
    long n = (long) out->shm->md[0].size[0] * out->shm->md[0].size[1];
    long lutNeed = binning == 2 ? 2 * (OCAM2_BATCH - 1) + OCAM2_BIN_OFFSET + 1 : n;
    if (raw->shm->md[0].atype != _DATATYPE_UINT8 || out->shm->md[0].atype != _DATATYPE_UINT16
        || lut->md[0].atype != _DATATYPE_INT32 || nelem(lut) < lutNeed
        || (binning == 2 && n < OCAM2_BIN_SIZE) || (binning != 1 && binning != 2)) {
        daoError("descrambleOcam2: uint8 %s, uint16 %s, int32 %s (%ld values) and binning 1 or 2 expected\n",
                 raw->shm->name, out->shm->name, lut->name, lutNeed);
        return NULL;
    }
    DescrambleStage *d = (DescrambleStage *) calloc(1, sizeof *d);
    d->base.name = "descrambleOcam2";
    d->base.in = raw;
    d->base.out = out;
    d->base.cnt2FromIn = 1;
    d->base.update = descrambleUpdate;
    d->base.run = descrambleRun;
    d->base.destroy = descrambleDestroy;
    d->lut = lut;
    d->c0lut = cnt0(lut) - 1;
    d->binning = binning;
    d->n = (int) n;
    if (cudaMalloc(&d->dOff, (binning == 2 ? 2 * OCAM2_BATCH : n) * sizeof(int)) != cudaSuccess) {
        free(d);
        return NULL;
    }
    return &d->base;
}

/* ===================================================== SH centroiders */
/* One block per sub-aperture. Boxes are the CPU tools' closed intervals
 * [round(c) - size/2, round(c) + size/2]; pixel reads outside the image buffer
 * count as 0 (the CPU tools do not check). */
static __device__ __forceinline__ float pix(const float *img, long nImg, long idx)
{
    return idx >= 0 && idx < nImg ? img[idx] : 0.f;
}

/* ------------------------------------------ centroid (centre of gravity) */
enum { COG_ABSOLUTE, COG_RELATIVE, COG_RELATIVE_REF };

/* COG_ABSOLUTE (daoCentroidSpots):     pixel < thr -> 0;  out cx, cy, raw flux
 * COG_RELATIVE (daoCentroidSpotsRelative):  t = thr * max(0, box max),
 *     pixel < t -> 0 else pixel - t;  out cx, cy, raw flux, weight
 * COG_RELATIVE_REF: boxes at centre[], cx -= ref[] as well
 * No light, or a raw flux below minF[0] (> 0; minF NULL: no minimum): (0, 0). */
__global__ void cogKernel(const float *img, long nImg, int stride, const float *pos, const float *ref,
                          const float *thr, const float *minF, int box, int nSuba, int mode, float *out)
{
    int s = blockIdx.x;
    float px = pos[s], py = pos[nSuba + s];
    int half = box / 2, side = 2 * half + 1;
    int x1 = (int) roundf(px) - half, y1 = (int) roundf(py) - half;
    float threshold = thr[0];
    if (mode != COG_ABSOLUTE) {
        float m = 0.f;                               /* the CPU starts from 0 */
        for (int p = threadIdx.x; p < side * side; p += blockDim.x) {
            int x = x1 + p % side, y = y1 + p / side;
            m = fmaxf(m, pix(img, nImg, (long) y * stride + x));
        }
        threshold *= blockMax(m);
    }
    float flux = 0.f, den = 0.f, xn = 0.f, yn = 0.f;
    for (int p = threadIdx.x; p < side * side; p += blockDim.x) {
        int x = x1 + p % side, y = y1 + p / side;
        float v = pix(img, nImg, (long) y * stride + x);
        flux += v;
        if (v < threshold)
            v = 0.f;
        else if (mode != COG_ABSOLUTE)
            v -= threshold;
        den += v;
        xn += v * (float) x;
        yn += v * (float) y;
    }
    flux = blockSum(flux);
    den = blockSum(den);
    xn = blockSum(xn);
    yn = blockSum(yn);
    if (threadIdx.x == 0) {
        float cx = 0.f, cy = 0.f, minFlux = minF ? minF[0] : 0.f;
        if (den != 0.f && !(minFlux > 0.f && flux < minFlux)) {
            cx = xn / den - px;
            cy = yn / den - py;
            if (mode == COG_RELATIVE_REF) {
                cx -= ref[s];
                cy -= ref[nSuba + s];
            }
        }
        out[s] = cx;
        out[nSuba + s] = cy;
        out[2 * nSuba + s] = flux;
        if (mode != COG_ABSOLUTE)
            out[3 * nSuba + s] = den;
    }
}

struct CogStage {
    daoGpuStage base;
    int mode, box, nSuba, stride, hasMinFlux;
    Param pos, ref, thr, minFlux;
};

static int cogUpdate(daoGpuStage *b, cudaStream_t)
{
    CogStage *c = (CogStage *) b;
    int r1 = paramSync(&c->pos), r2 = c->mode == COG_RELATIVE_REF ? paramSync(&c->ref) : 0;
    int r3 = paramSync(&c->thr), r4 = c->hasMinFlux ? paramSync(&c->minFlux) : 0;
    return r1 < 0 || r2 < 0 || r3 < 0 || r4 < 0 ? -1 : r1 | r2 | r3 | r4;
}

static int cogRun(daoGpuStage *b, cudaStream_t st)
{
    CogStage *c = (CogStage *) b;
    cogKernel<<<c->nSuba, 256, 0, st>>>((const float *) b->in->d, nelem(b->in), c->stride,
                                        (const float *) c->pos.d, (const float *) c->ref.d,
                                        (const float *) c->thr.d,
                                        c->hasMinFlux ? (const float *) c->minFlux.d : NULL, c->box, c->nSuba,
                                        c->mode, (float *) b->out->d);
    return cudaGetLastError() == cudaSuccess;
}

static void cogDestroy(daoGpuStage *b)
{
    CogStage *c = (CogStage *) b;
    paramFree(&c->pos);
    paramFree(&c->ref);
    paramFree(&c->thr);
    if (c->hasMinFlux)
        paramFree(&c->minFlux);
    free(c);
}

static daoGpuStage *cogCreate(const char *name, int mode, daoGpuPort *in, IMAGE *pos, IMAGE *ref,
                              IMAGE *threshold, IMAGE *minFlux, int box, int nSuba, daoGpuPort *out)
{
    int nOut = (mode == COG_ABSOLUTE ? 3 : 4) * nSuba;
    if (!isFloat(in) || !isFloat(out) || !isFloat(pos) || !isFloat(threshold) || (ref && !isFloat(ref))
        || (minFlux && (!isFloat(minFlux) || nelem(minFlux) < 1))
        || nelem(pos) < 2 * nSuba || (ref && nelem(ref) < 2 * nSuba) || nelem(out) < nOut || box < 1
        || nSuba < 1) {
        daoError("%s: float SHMs expected, positions of 2 x %d values and an output of %d values\n", name,
                 nSuba, nOut);
        return NULL;
    }
    CogStage *c = (CogStage *) calloc(1, sizeof *c);
    c->base.name = name;
    c->base.in = in;
    c->base.out = out;
    c->base.cnt2FromIn = 1;
    c->base.update = cogUpdate;
    c->base.run = cogRun;
    c->base.destroy = cogDestroy;
    c->mode = mode;
    c->box = box;
    c->nSuba = nSuba;
    /* image row length as each CPU tool reads it */
    c->stride = mode == COG_ABSOLUTE ? in->shm->md[0].size[0] : in->shm->md[0].size[1];
    c->hasMinFlux = minFlux != NULL;
    if (!paramInit(&c->pos, pos, 2 * nSuba * sizeof(float)) || !paramInit(&c->thr, threshold, sizeof(float))
        || (ref && !paramInit(&c->ref, ref, 2 * nSuba * sizeof(float)))
        || (minFlux && !paramInit(&c->minFlux, minFlux, sizeof(float)))) {
        cogDestroy(&c->base);
        return NULL;
    }
    daoInfo("%s: %d sub-apertures of %d px on %s -> %s\n", name, nSuba, box, in->shm->name, out->shm->name);
    return &c->base;
}

extern "C" daoGpuStage *daoGpuCentroidCreate(daoGpuPort *in, IMAGE *ref, IMAGE *threshold, IMAGE *minFlux,
                                             int subaSize, int nbSuba, daoGpuPort *out)
{
    return cogCreate("centroid", COG_ABSOLUTE, in, ref, NULL, threshold, minFlux, subaSize, nbSuba, out);
}

extern "C" daoGpuStage *daoGpuCentroidRelativeCreate(daoGpuPort *in, IMAGE *ref, IMAGE *threshold,
                                                     IMAGE *minFlux, int subaSize, int nbSuba, daoGpuPort *out)
{
    return cogCreate("centroidRelative", COG_RELATIVE, in, ref, NULL, threshold, minFlux, subaSize, nbSuba,
                     out);
}

extern "C" daoGpuStage *daoGpuCentroidRelativeRefCreate(daoGpuPort *in, IMAGE *subApCentre, IMAGE *ref,
                                                        IMAGE *threshold, IMAGE *minFlux, int subaSize,
                                                        int nbSuba, daoGpuPort *out)
{
    return cogCreate("centroidRelativeRef", COG_RELATIVE_REF, in, subApCentre, ref, threshold, minFlux,
                     subaSize, nbSuba, out);
}

/* ----------------------------------------------------------- correlation */
/* Windowed (daoCentroidSpotsCorrelation): every shift in [-R, R]^2 is computed,
 * then the CPU's coarse-to-fine choice and parabolic refinement are replayed on
 * those values. Periodic (daoCentroidSpotsCorrelationFFT): the circular
 * correlation over the whole sub-aperture, computed directly (the FFT's result,
 * up to rounding), then the same peak search and refinement as the CPU. */
#define CORR_COARSE_STRIDE 2                         /* DAO_CENTROID_CORR_COARSE_STRIDE */

/* Both: out cx, cy, raw flux of the sub-aperture window (at no shift). No light
 * (a flat, zero correlation), or a raw flux below minF[0] (> 0; minF NULL: no
 * minimum): (0, 0) -- and below minF[0] the correlation is not computed. */
__global__ void corrWindowKernel(const float *img, long nImg, int stride, const float *pos,
                                 const float *refImage, const float *thr, const float *minF, int box, int nSuba,
                                 int R, float *out)
{
    extern __shared__ float sh[];
    int s = blockIdx.x, W = box + 2 * R, ns = 2 * R + 1;
    float *obs = sh, *ref = obs + W * W, *surf = ref + box * box;
    int x0 = (int) roundf(pos[s]) - box / 2, y0 = (int) roundf(pos[nSuba + s]) - box / 2;
    float threshold = thr[0], flux = 0.f;
    for (int p = threadIdx.x; p < W * W; p += blockDim.x) {
        int r = p / W, c = p % W;
        float v = pix(img, nImg, (long) (y0 - R + r) * stride + (x0 - R + c));
        if (r >= R && r < R + box && c >= R && c < R + box)
            flux += v;                               /* the window at no shift, raw */
        obs[p] = v < threshold ? 0.f : v;
    }
    flux = blockSum(flux);                           /* the same value in every thread */
    float minFlux = minF ? minF[0] : 0.f;
    if (minFlux > 0.f && flux < minFlux) {           /* too little light: no information */
        if (threadIdx.x == 0) {
            out[s] = 0.f;
            out[nSuba + s] = 0.f;
            out[2 * nSuba + s] = flux;
        }
        return;
    }
    const float *subRef = refImage + (size_t) s * box * box;
    for (int p = threadIdx.x; p < box * box; p += blockDim.x)
        ref[p] = subRef[p];
    __syncthreads();
    for (int t = threadIdx.x; t < ns * ns; t += blockDim.x) {
        int dx = t % ns, dy = t / ns;                /* offsets into obs: shift + R */
        float sum = 0.f;
        for (int i = 0; i < box; i++)
            for (int j = 0; j < box; j++)
                sum += obs[(i + dy) * W + j + dx] * ref[i * box + j];
        surf[t] = sum;
    }
    __syncthreads();
    if (threadIdx.x != 0)
        return;
#define SURF(dx, dy) surf[((dy) + R) * ns + (dx) + R]
    float peak = -INFINITY;
    int bx = 0, by = 0;
    if (R > CORR_COARSE_STRIDE) {
        for (int dy = -R; dy <= R; dy += CORR_COARSE_STRIDE)
            for (int dx = -R; dx <= R; dx += CORR_COARSE_STRIDE)
                if (SURF(dx, dy) > peak) { peak = SURF(dx, dy); bx = dx; by = dy; }
        int fy0 = max(by - CORR_COARSE_STRIDE, -R), fy1 = min(by + CORR_COARSE_STRIDE, R);
        int fx0 = max(bx - CORR_COARSE_STRIDE, -R), fx1 = min(bx + CORR_COARSE_STRIDE, R);
        for (int dy = fy0; dy <= fy1; dy++)
            for (int dx = fx0; dx <= fx1; dx++)
                if (SURF(dx, dy) > peak) { peak = SURF(dx, dy); bx = dx; by = dy; }
    } else {
        for (int dy = -R; dy <= R; dy++)
            for (int dx = -R; dx <= R; dx++)
                if (SURF(dx, dy) > peak) { peak = SURF(dx, dy); bx = dx; by = dy; }
    }
    float subx = 0.f, suby = 0.f;
    if (bx > -R && bx < R) {
        float l = SURF(bx - 1, by), r = SURF(bx + 1, by), d = l - 2.f * peak + r;
        if (fabsf(d) > 1e-12f)
            subx = 0.5f * (l - r) / d;
    }
    if (by > -R && by < R) {
        float l = SURF(bx, by - 1), r = SURF(bx, by + 1), d = l - 2.f * peak + r;
        if (fabsf(d) > 1e-12f)
            suby = 0.5f * (l - r) / d;
    }
#undef SURF
    bool dark = peak <= 0.f;                         /* flat correlation: its "peak" is the first shift */
    out[s] = dark ? 0.f : (float) bx + subx;
    out[nSuba + s] = dark ? 0.f : (float) by + suby;
    out[2 * nSuba + s] = flux;
}

__global__ void corrPeriodicKernel(const float *img, long nImg, int stride, const float *pos,
                                   const float *refImage, const float *thr, const float *minF, int box, int nSuba,
                                   float *out)
{
    extern __shared__ float sh[];
    int s = blockIdx.x, N = box * box, half = box / 2, W = 2 * box;
    float *obs = sh, *ref = obs + 4 * N, *surf = ref + N;   /* obs tiled 2 x 2: no modulo below */
    int x0 = (int) roundf(pos[s]) - half, y0 = (int) roundf(pos[nSuba + s]) - half;
    float threshold = thr[0], flux = 0.f;
    for (int p = threadIdx.x; p < N; p += blockDim.x) {
        int r = p / box, c = p % box;
        float v = pix(img, nImg, (long) (y0 + r) * stride + x0 + c);
        flux += v;                                   /* the window, raw */
        v = v < threshold ? 0.f : v;
        obs[r * W + c] = obs[r * W + c + box] = obs[(r + box) * W + c] = obs[(r + box) * W + c + box] = v;
        ref[p] = refImage[(size_t) s * N + p];
    }
    flux = blockSum(flux);                           /* also the barrier obs / ref needed */
    float minFlux = minF ? minF[0] : 0.f;
    if (minFlux > 0.f && flux < minFlux) {           /* too little light: no information */
        if (threadIdx.x == 0) {
            out[s] = 0.f;
            out[nSuba + s] = 0.f;
            out[2 * nSuba + s] = flux;
        }
        return;
    }
    __syncthreads();
    for (int k = threadIdx.x; k < N; k += blockDim.x) {       /* c[k] = sum_n ref[n] obs[n + k] */
        int kx = k % box, ky = k / box;
        float sum = 0.f;
        for (int i = 0; i < box; i++) {
            const float *o = obs + (i + ky) * W + kx, *r = ref + i * box;
            for (int j = 0; j < box; j++)
                sum += r[j] * o[j];
        }
        surf[k] = sum;
    }
    __syncthreads();
    if (threadIdx.x != 0)
        return;
    float peak = -INFINITY;
    int bkx = 0, bky = 0;
    for (int ky = 0; ky < box; ky++) {
        int dy = ky <= half ? ky : ky - box;
        if (dy <= -half || dy >= half)
            continue;
        for (int kx = 0; kx < box; kx++) {
            int dx = kx <= half ? kx : kx - box;
            if (dx <= -half || dx >= half)
                continue;
            if (surf[ky * box + kx] > peak) { peak = surf[ky * box + kx]; bkx = kx; bky = ky; }
        }
    }
    float cLx = surf[bky * box + (bkx - 1 + box) % box], cRx = surf[bky * box + (bkx + 1) % box];
    float cLy = surf[((bky - 1 + box) % box) * box + bkx], cRy = surf[((bky + 1) % box) * box + bkx];
    /* the CPU compares the unnormalised FFT values (N times these) with 1e-12 */
    float subx = 0.f, suby = 0.f, dX = cLx - 2.f * peak + cRx, dY = cLy - 2.f * peak + cRy;
    if (fabsf(dX * N) > 1e-12f)
        subx = 0.5f * (cLx - cRx) / dX;
    if (fabsf(dY * N) > 1e-12f)
        suby = 0.5f * (cLy - cRy) / dY;
    bool dark = peak <= 0.f;                         /* flat correlation: no light in the window */
    out[s] = dark ? 0.f : (float) (bkx <= half ? bkx : bkx - box) + subx;
    out[nSuba + s] = dark ? 0.f : (float) (bky <= half ? bky : bky - box) + suby;
    out[2 * nSuba + s] = flux;
}

/* daoCentroidSpotsUpdateReference with threshold 0 (what both tools pass):
 * ref = (1 - alpha) ref + alpha obs, obs taken at the rounded centroid shift
 * clamped to +-box/4; a sub-aperture whose flux is below minF[0] keeps its
 * reference (a dark one must not fade its template) */
__global__ void corrUpdateRefKernel(const float *img, long nImg, int stride, const float *pos, const float *cent,
                                    const float *minF, int box, int nSuba, float alpha, float *refImage)
{
    int s = blockIdx.x, maxShift = box / 4;
    if (minF && minF[0] > 0.f && cent[2 * nSuba + s] < minF[0])
        return;
    int sx = min(max((int) roundf(cent[s]), -maxShift), maxShift);
    int sy = min(max((int) roundf(cent[nSuba + s]), -maxShift), maxShift);
    int x0 = (int) roundf(pos[s]) - box / 2 + sx, y0 = (int) roundf(pos[nSuba + s]) - box / 2 + sy;
    float *r = refImage + (size_t) s * box * box;
    for (int p = threadIdx.x; p < box * box; p += blockDim.x) {
        float v = pix(img, nImg, (long) (y0 + p / box) * stride + x0 + p % box);
        if (v < 0.f)
            v = 0.f;
        r[p] = (1.f - alpha) * r[p] + alpha * v;
    }
}

struct CorrStage {
    daoGpuStage base;
    int periodic, box, nSuba, R, stride, hasMinFlux;
    float alpha;
    size_t shmem;
    Param pos, refImage, thr, minFlux;
};

static int corrUpdate(daoGpuStage *b, cudaStream_t)
{
    CorrStage *c = (CorrStage *) b;
    int r1 = paramSync(&c->pos), r2 = paramSync(&c->refImage), r3 = paramSync(&c->thr);
    int r4 = c->hasMinFlux ? paramSync(&c->minFlux) : 0;
    if (r2 > 0)
        daoInfo("%s: reference image %s (re)loaded\n", b->name, c->refImage.im->name);
    return r1 < 0 || r2 < 0 || r3 < 0 || r4 < 0 ? -1 : r1 | r2 | r3 | r4;
}

static int corrRun(daoGpuStage *b, cudaStream_t st)
{
    CorrStage *c = (CorrStage *) b;
    const float *minF = c->hasMinFlux ? (const float *) c->minFlux.d : NULL;
    if (c->periodic)
        corrPeriodicKernel<<<c->nSuba, 256, c->shmem, st>>>((const float *) b->in->d, nelem(b->in), c->stride,
                                                            (const float *) c->pos.d, (const float *) c->refImage.d,
                                                            (const float *) c->thr.d, minF, c->box, c->nSuba,
                                                            (float *) b->out->d);
    else
        corrWindowKernel<<<c->nSuba, 256, c->shmem, st>>>((const float *) b->in->d, nelem(b->in), c->stride,
                                                          (const float *) c->pos.d, (const float *) c->refImage.d,
                                                          (const float *) c->thr.d, minF, c->box, c->nSuba,
                                                          c->R, (float *) b->out->d);
    return cudaGetLastError() == cudaSuccess;
}

/* after publishing: blend this frame into the reference and write it back to its SHM */
static int corrPost(daoGpuStage *b, cudaStream_t st)
{
    CorrStage *c = (CorrStage *) b;
    if (c->alpha <= 0.f)
        return 1;
    IMAGE *im = c->refImage.im;
    corrUpdateRefKernel<<<c->nSuba, 256, 0, st>>>((const float *) b->in->d, nelem(b->in), c->stride,
                                                  (const float *) c->pos.d, (const float *) b->out->d,
                                                  c->hasMinFlux ? (const float *) c->minFlux.d : NULL, c->box,
                                                  c->nSuba, c->alpha, (float *) c->refImage.d);
    cudaMemcpyAsync(im->array.V, c->refImage.d, c->refImage.bytes, cudaMemcpyDeviceToHost, st);
    if (cudaStreamSynchronize(st) != cudaSuccess) {
        daoError("%s: reference update failed: %s\n", b->name, cudaGetErrorString(cudaGetLastError()));
        return 0;
    }
    daoShmSetDataPartFinalize(im);
    c->refImage.c0 = cnt0(im);                       /* our own write: nothing to reload */
    return 1;
}

static void corrDestroy(daoGpuStage *b)
{
    CorrStage *c = (CorrStage *) b;
    paramFree(&c->pos);
    paramFree(&c->refImage);
    paramFree(&c->thr);
    if (c->hasMinFlux)
        paramFree(&c->minFlux);
    if (c->alpha > 0.f) {
        cudaHostUnregister(c->refImage.im->array.V);
        cudaGetLastError();
    }
    free(c);
}

static daoGpuStage *corrCreate(const char *name, int periodic, daoGpuPort *in, IMAGE *pos, IMAGE *refImage,
                               IMAGE *threshold, IMAGE *minFlux, int box, int nSuba, int R, float alpha,
                               daoGpuPort *out)
{
    int dev;
    cudaDeviceProp prop;
    cudaGetDevice(&dev);
    cudaGetDeviceProperties(&prop, dev);
    size_t shmem = periodic ? 6 * (size_t) box * box * sizeof(float)
                            : ((size_t) (box + 2 * R) * (box + 2 * R) + box * box + (2 * R + 1) * (2 * R + 1))
                                  * sizeof(float);
    if (!isFloat(in) || !isFloat(out) || !isFloat(pos) || !isFloat(refImage) || !isFloat(threshold)
        || (minFlux && (!isFloat(minFlux) || nelem(minFlux) < 1))
        || nelem(pos) < 2 * nSuba || nelem(refImage) < (long) nSuba * box * box || nelem(out) < 3 * nSuba
        || box < 2 || nSuba < 1) {
        daoError("%s: float SHMs expected: positions 2 x %d, reference image %d x %d x %d, output 3 x %d\n", name,
                 nSuba, nSuba, box, box, nSuba);
        return NULL;
    }
    if (!periodic && (R < 0 || R > 8)) {             /* DAO_CENTROID_CORR_MAX_SEARCH_RANGE */
        daoError("%s: searchRange %d out of range [0..8]\n", name, R);
        return NULL;
    }
    if (shmem > prop.sharedMemPerBlock) {
        daoError("%s: sub-apertures of %d px need %zu bytes of shared memory, the GPU has %zu\n", name, box,
                 shmem, (size_t) prop.sharedMemPerBlock);
        return NULL;
    }
    CorrStage *c = (CorrStage *) calloc(1, sizeof *c);
    c->base.name = name;
    c->base.in = in;
    c->base.out = out;
    c->base.cnt2FromIn = 1;
    c->base.update = corrUpdate;
    c->base.run = corrRun;
    c->base.post = corrPost;
    c->base.destroy = corrDestroy;
    c->periodic = periodic;
    c->box = box;
    c->nSuba = nSuba;
    c->R = R;
    c->alpha = alpha;
    c->shmem = shmem;
    c->stride = in->shm->md[0].size[1];
    c->hasMinFlux = minFlux != NULL;
    if (!paramInit(&c->pos, pos, 2 * nSuba * sizeof(float))
        || !paramInit(&c->refImage, refImage, (size_t) nSuba * box * box * sizeof(float))
        || !paramInit(&c->thr, threshold, sizeof(float))
        || (minFlux && !paramInit(&c->minFlux, minFlux, sizeof(float)))) {
        corrDestroy(&c->base);
        return NULL;
    }
    if (alpha > 0.f && cudaHostRegister(refImage->array.V, c->refImage.bytes, cudaHostRegisterPortable) != cudaSuccess)
        cudaGetLastError();                          /* fine: the copy back is then synchronous */
    daoInfo("%s: %d sub-apertures of %d px%s on %s -> %s\n", name, nSuba, box,
            alpha > 0.f ? ", reference following the spots" : "", in->shm->name, out->shm->name);
    return &c->base;
}

extern "C" daoGpuStage *daoGpuCentroidCorrelationCreate(daoGpuPort *in, IMAGE *subApCentre, IMAGE *refImage,
                                                        IMAGE *threshold, IMAGE *minFlux, int subaSize, int nbSuba,
                                                        int searchRange, float alpha, daoGpuPort *out)
{
    return corrCreate("centroidCorrelation", 0, in, subApCentre, refImage, threshold, minFlux, subaSize, nbSuba,
                      searchRange, alpha, out);
}

extern "C" daoGpuStage *daoGpuCentroidCorrelationFFTCreate(daoGpuPort *in, IMAGE *subApCentre, IMAGE *refImage,
                                                           IMAGE *threshold, IMAGE *minFlux, int subaSize,
                                                           int nbSuba, float alpha, daoGpuPort *out)
{
    return corrCreate("centroidCorrelationFFT", 1, in, subApCentre, refImage, threshold, minFlux, subaSize,
                      nbSuba, 0, alpha, out);
}

/* ------------------------------------------------------ centroidWindows */
/* daoCentroidWindows (daoToolsWindows.c): one block per window. The window's region
 * (window + search range) and its reference image go to shared memory; each thread
 * computes some of the shifts; the maximum and the parabola replay the CPU's
 * coarse-to-fine choice on the full map. The barycentres sort (value, position) so
 * that ties are kept in the CPU's order. The normalised correlation runs in float, in
 * two passes per shift (the window's mean, then the sums of the centred values, with
 * the template centred once): no cancellation, so its 1 - c near the peak keeps its
 * precision -- the weighted barycentre of a flat map weighs exactly those differences. */
#define WIN_COLS 9                                   /* DAO_WINDOW_COLS and its columns */
#define WIN_MAX_SEARCH 8                             /* DAO_CENTROID_CORR_MAX_SEARCH_RANGE */
#define WIN_MAX_PIXELS 4096                          /* DAO_WINDOW_MAX_PIXELS */
enum { WIN_CORRELATION = 0, WIN_COG = 1, WIN_CORRELATION_NORMALIZED = 2 };
enum { WIN_PEAK_MAX, WIN_PEAK_PARABOLA, WIN_PEAK_BARY, WIN_PEAK_BARY_THRESHOLD, WIN_PEAK_BARY_THRESHOLD_WEIGHTED,
       WIN_PEAK_BARY_THRESHOLD_HISTOGRAM, WIN_PEAK_BARY_THRESHOLD_FRACTION };

/* the window's geometry, as daoToolsWindows.c windowGeometry(); 0: it does not fit */
static __host__ __device__ int winGeometry(const float *row, int imW, int imH, int refW, int refH, int method,
                                           int *x0, int *y0, int *w, int *h, int *rx, int *ry)
{
    *w = (int) lroundf(row[2]);
    *h = (int) lroundf(row[3]);
    *rx = method != WIN_COG ? (int) lroundf(row[4]) : 0;
    *ry = method != WIN_COG ? (int) lroundf(row[5]) : 0;
    *x0 = (int) roundf(row[0]) - *w / 2;
    *y0 = (int) roundf(row[1]) - *h / 2;
    if (*w < 1 || *h < 1 || (long) *w * *h > WIN_MAX_PIXELS)
        return 0;
    if (*rx < 0 || *ry < 0 || *rx > WIN_MAX_SEARCH || *ry > WIN_MAX_SEARCH)
        return 0;
    if (method != WIN_COG && (*w > refW || *h > refH))
        return 0;
    return *x0 - *rx >= 0 && *y0 - *ry >= 0 && *x0 + *w - 1 + *rx < imW && *y0 + *h - 1 + *ry < imH;
}

/* sort v[0..P) (P a power of two) by value, largest first, ties by index, smallest first */
static __device__ void winSort(float *v, int *ix, int P)
{
    for (int k = 2; k <= P; k <<= 1)
        for (int j = k >> 1; j > 0; j >>= 1) {
            __syncthreads();
            for (int i = threadIdx.x; i < P; i += blockDim.x) {
                int l = i ^ j;
                if (l <= i)
                    continue;
                /* "a before b": a larger, or equal with the smaller index */
                bool iFirst = v[i] > v[l] || (v[i] == v[l] && ix[i] < ix[l]);
                bool up = (i & k) == 0;                    /* this run sorted in the final order */
                if (up != iFirst) {
                    float t = v[i]; v[i] = v[l]; v[l] = t;
                    int u = ix[i]; ix[i] = ix[l]; ix[l] = u;
                }
            }
        }
    __syncthreads();
}

/* the barycentre of n samples (v[i] at position i: x = i % nx + ox, y = i / nx + oy), as
 * daoToolsWindows.c barycenter(); 0 when the weights sum to 0. Every thread calls it. */
static __device__ int winBarycenter(float *v, int *ix, int n, int P, int nKeep, int peak, float frac, int nx,
                                    float ox, float oy, float *bx, float *by)
{
    float base = 0.f;
    int keep = n;
    if (peak == WIN_PEAK_BARY_THRESHOLD_FRACTION) {
        /* every value, weight max(v - t, 0), t = frac * max (float, as daoToolsWindows.c) */
        float m = -INFINITY;
        for (int i = threadIdx.x; i < n; i += blockDim.x) {
            ix[i] = i;
            m = fmaxf(m, v[i]);
        }
        base = frac * blockMax(m);
    } else if (peak != WIN_PEAK_BARY && nKeep > 0 && nKeep < n) {
        for (int i = threadIdx.x; i < P; i += blockDim.x) {
            ix[i] = i;
            if (i >= n)
                v[i] = -INFINITY;
        }
        winSort(v, ix, P);
        keep = nKeep;
        if (peak == WIN_PEAK_BARY_THRESHOLD_WEIGHTED)
            base = v[nKeep];                               /* the first one left out */
        else if (peak == WIN_PEAK_BARY_THRESHOLD_HISTOGRAM) {
            /* t = max - (floor(max - min) - floor(v - min)), v the (nKeep+1)-th largest, in
             * double then float as daoToolsWindows.c; every value above t, weight value - t
             * (sorted: the first `keep`) */
            const double vMax = v[0], vMin = v[n - 1];
            base = (float) (vMax - (floor(vMax - vMin) - floor((double) v[nKeep] - vMin)));
            keep = 0;
            while (keep < n && v[keep] > base)
                keep++;
        }
    } else {
        for (int i = threadIdx.x; i < n; i += blockDim.x)
            ix[i] = i;
        __syncthreads();
    }
    float sw = 0.f, sx = 0.f, sy = 0.f;
    for (int i = threadIdx.x; i < keep; i += blockDim.x) {
        float w = v[i] - base;
        if (!(w > 0.f) && peak == WIN_PEAK_BARY_THRESHOLD_FRACTION)
            continue;                                      /* unsorted: the values below t */
        sw += w;
        sx += w * (float) (ix[i] % nx + ox);
        sy += w * (float) (ix[i] / nx + oy);
    }
    sw = blockSum(sw);
    sx = blockSum(sx);
    sy = blockSum(sy);
    if (sw == 0.f)
        return 0;
    *bx = sx / sw;
    *by = sy / sw;
    return 1;
}

__global__ void windowsKernel(const float *img, long nImg, int stride, int imH, const float *table,
                              const float *refImages, int refW, int refH, const float *thr, const float *pthr,
                              const float *minF,
                              int method, int peak, int maxRegion, int maxTpl, int P, int nWin, float *out)
{
    extern __shared__ float sh[];
    float *obs = sh, *tpl = obs + maxRegion, *val = tpl + maxTpl;
    int *ix = (int *) (val + P);
    const int k = blockIdx.x;
    const float *row = table + (size_t) k * WIN_COLS;
    int x0, y0, w, h, rx, ry;
    if (!winGeometry(row, stride, imH, refW, refH, method, &x0, &y0, &w, &h, &rx, &ry)) {
        if (threadIdx.x == 0)
            out[k] = out[nWin + k] = out[2 * nWin + k] = 0.f;
        return;
    }
    const int W = w + 2 * rx, H = h + 2 * ry;
    const float threshold = thr[0], frac = pthr ? pthr[k] : 0.f;
    float flux = 0.f;
    for (int p = threadIdx.x; p < W * H; p += blockDim.x) {
        int r = p / W, c = p % W;
        float v = pix(img, nImg, (long) (y0 - ry + r) * stride + (x0 - rx + c));
        if (r >= ry && r < ry + h && c >= rx && c < rx + w)
            flux += v;                                     /* the window at no shift, raw */
        obs[p] = v < threshold ? 0.f : v;
    }
    flux = blockSum(flux);
    float slopeX = 0.f, slopeY = 0.f;
    bool ok = !(minF && minF[0] > 0.f && flux < minF[0]);
    if (ok && method == WIN_COG) {
        for (int p = threadIdx.x; p < w * h; p += blockDim.x)
            val[p] = obs[p];
        __syncthreads();
        float bx, by;
        ok = winBarycenter(val, ix, w * h, P, (int) lroundf(row[8]), peak, frac, w, (float) x0, (float) y0, &bx, &by);
        slopeX = bx - row[0];
        slopeY = by - row[1];
    } else if (ok) {
        const float *t = refImages + (size_t) k * refW * refH;
        float ts = 0.f;
        for (int p = threadIdx.x; p < w * h; p += blockDim.x) {
            tpl[p] = t[(p / w) * refW + p % w];
            ts += tpl[p];
        }
        const bool norm = method == WIN_CORRELATION_NORMALIZED;
        float tVar = 0.f;
        if (norm) {                                        /* the template centred, and its spread */
            const float tMean = blockSum(ts) / (w * h);
            float tv = 0.f;
            for (int p = threadIdx.x; p < w * h; p += blockDim.x) {
                tpl[p] -= tMean;
                tv += tpl[p] * tpl[p];
            }
            tVar = blockSum(tv);
        }
        __syncthreads();
        const int nsx = 2 * rx + 1, ns = nsx * (2 * ry + 1);
        for (int q = threadIdx.x; q < ns; q += blockDim.x) {
            int dx = q % nsx, dy = q / nsx;                /* offsets into obs: shift + search */
            float s = 0.f;
            if (!norm) {
                for (int i = 0; i < h; i++)
                    for (int j = 0; j < w; j++)
                        s += obs[(i + dy) * W + j + dx] * tpl[i * w + j];
            } else {
                float si = 0.f;
                for (int i = 0; i < h; i++)
                    for (int j = 0; j < w; j++)
                        si += obs[(i + dy) * W + j + dx];
                const float mean = si / (w * h);
                float sit = 0.f, sii = 0.f;
                for (int i = 0; i < h; i++)
                    for (int j = 0; j < w; j++) {
                        float o = obs[(i + dy) * W + j + dx] - mean;
                        sit += o * tpl[i * w + j];
                        sii += o * o;
                    }
                s = sii > 0.f && tVar > 0.f ? sit / sqrtf(sii * tVar) : 0.f;
            }
            val[q] = s;
        }
        __syncthreads();
        if (peak == WIN_PEAK_MAX || peak == WIN_PEAK_PARABOLA) {
            /* the CPU's coarse-to-fine choice, replayed on the map; thread 0 */
            __shared__ float sxy[2];
            __shared__ int okShared;
            if (threadIdx.x == 0) {
#define MAP(dx_, dy_) val[((dy_) + ry) * nsx + (dx_) + rx]
                float pk = -INFINITY;
                int bx = 0, by = 0, fy0 = -ry, fy1 = ry, fx0 = -rx, fx1 = rx;
                if (rx > CORR_COARSE_STRIDE || ry > CORR_COARSE_STRIDE) {
                    for (int dy = -ry; dy <= ry; dy += CORR_COARSE_STRIDE)
                        for (int dx = -rx; dx <= rx; dx += CORR_COARSE_STRIDE)
                            if (MAP(dx, dy) > pk) { pk = MAP(dx, dy); bx = dx; by = dy; }
                    fy0 = max(by - CORR_COARSE_STRIDE, -ry); fy1 = min(by + CORR_COARSE_STRIDE, ry);
                    fx0 = max(bx - CORR_COARSE_STRIDE, -rx); fx1 = min(bx + CORR_COARSE_STRIDE, rx);
                }
                for (int dy = fy0; dy <= fy1; dy++)
                    for (int dx = fx0; dx <= fx1; dx++)
                        if (MAP(dx, dy) > pk) { pk = MAP(dx, dy); bx = dx; by = dy; }
                float subx = 0.f, suby = 0.f;
                if (peak == WIN_PEAK_PARABOLA) {
                    if (bx > -rx && bx < rx) {
                        float l = MAP(bx - 1, by), r = MAP(bx + 1, by), d = l - 2.f * pk + r;
                        if (fabsf(d) > 1e-12f)
                            subx = 0.5f * (l - r) / d;
                    }
                    if (by > -ry && by < ry) {
                        float l = MAP(bx, by - 1), r = MAP(bx, by + 1), d = l - 2.f * pk + r;
                        if (fabsf(d) > 1e-12f)
                            suby = 0.5f * (l - r) / d;
                    }
                }
#undef MAP
                sxy[0] = (float) bx + subx;
                sxy[1] = (float) by + suby;
                okShared = pk > 0.f;                       /* no light: a flat correlation */
            }
            __syncthreads();
            ok = okShared;
            slopeX = sxy[0];
            slopeY = sxy[1];
        } else {
            float m = -INFINITY;
            for (int q = threadIdx.x; q < ns; q += blockDim.x)
                m = fmaxf(m, val[q]);
            m = blockMax(m);
            float bx = 0.f, by = 0.f;
            ok = m > 0.f && winBarycenter(val, ix, ns, P, (int) lroundf(row[8]), peak, frac, nsx, (float) -rx,
                                          (float) -ry, &bx, &by);
            slopeX = bx;
            slopeY = by;
        }
    }
    if (threadIdx.x == 0) {
        out[k] = ok ? slopeX - row[6] : 0.f;
        out[nWin + k] = ok ? slopeY - row[7] : 0.f;
        out[2 * nWin + k] = flux;
    }
}

struct WinStage {
    daoGpuStage base;
    Param table, refImages, thr, minFlux, peakThr;
    int nWin, refW, refH, imW, imH, method, peak, hasRef, hasMinFlux, hasPeakThr;
    int maxRegion, maxTpl, P;
    size_t shmem, shmemMax;
};

/* the shared memory the table's largest window needs; 0 and the reason when a window does not fit */
static int winLayout(WinStage *c)
{
    const float *t = c->table.im->array.F;
    int maxRegion = 1, maxTpl = 1, maxN = 1, bad = 0;
    for (int k = 0; k < c->nWin; k++) {
        int x0, y0, w, h, rx, ry;
        if (!winGeometry(t + (size_t) k * WIN_COLS, c->imW, c->imH, c->refW, c->refH, c->method, &x0, &y0, &w, &h,
                         &rx, &ry)) {
            if (bad++ < 5)
                daoError("centroidWindows: window %d (x %g, y %g, %g x %g, search %g x %g) does not fit the %d x %d "
                         "image or the %d x %d reference stack: its slopes are 0\n", k, t[k * WIN_COLS],
                         t[k * WIN_COLS + 1], t[k * WIN_COLS + 2], t[k * WIN_COLS + 3], t[k * WIN_COLS + 4],
                         t[k * WIN_COLS + 5], c->imW, c->imH, c->refW, c->refH);
            continue;
        }
        maxRegion = max(maxRegion, (w + 2 * rx) * (h + 2 * ry));
        maxTpl = max(maxTpl, w * h);
        maxN = max(maxN, c->method == WIN_COG ? w * h : (2 * rx + 1) * (2 * ry + 1));
    }
    int P = 2;
    while (P < maxN + 1)                                   /* one more: the (N+1)-th value */
        P <<= 1;
    c->maxRegion = maxRegion;
    c->maxTpl = maxTpl;
    c->P = P;
    c->shmem = ((size_t) maxRegion + maxTpl + P) * sizeof(float) + (size_t) P * sizeof(int);
    if (c->shmem > c->shmemMax) {
        daoError("centroidWindows: windows need %zu bytes of shared memory, the GPU has %zu\n", c->shmem, c->shmemMax);
        return 0;
    }
    if (c->shmem > 48 * 1024)
        cudaFuncSetAttribute(windowsKernel, cudaFuncAttributeMaxDynamicSharedMemorySize, (int) c->shmem);
    return 1;
}

static int winUpdate(daoGpuStage *b, cudaStream_t)
{
    WinStage *c = (WinStage *) b;
    int r1 = paramSync(&c->table), r2 = c->hasRef ? paramSync(&c->refImages) : 0, r3 = paramSync(&c->thr);
    int r4 = c->hasMinFlux ? paramSync(&c->minFlux) : 0, r5 = c->hasPeakThr ? paramSync(&c->peakThr) : 0;
    if (r1 < 0 || r2 < 0 || r3 < 0 || r4 < 0 || r5 < 0)
        return -1;
    if (r1 > 0) {                                          /* new windows: new sizes, maybe new shared memory */
        size_t before = c->shmem;
        if (!winLayout(c))
            return -1;
        daoInfo("centroidWindows: %d windows (re)loaded from %s\n", c->nWin, c->table.im->name);
        if (c->shmem != before)
            return DAO_GPU_RECAPTURE;
    }
    return r1 | r2 | r3 | r4 | r5;
}

static int winRun(daoGpuStage *b, cudaStream_t st)
{
    WinStage *c = (WinStage *) b;
    windowsKernel<<<c->nWin, 256, c->shmem, st>>>((const float *) b->in->d, nelem(b->in), c->imW, c->imH,
                                                  (const float *) c->table.d,
                                                  c->hasRef ? (const float *) c->refImages.d : NULL, c->refW,
                                                  c->refH, (const float *) c->thr.d,
                                                  c->hasPeakThr ? (const float *) c->peakThr.d : NULL,
                                                  c->hasMinFlux ? (const float *) c->minFlux.d : NULL, c->method,
                                                  c->peak, c->maxRegion, c->maxTpl, c->P, c->nWin,
                                                  (float *) b->out->d);
    return cudaGetLastError() == cudaSuccess;
}

static void winDestroy(daoGpuStage *b)
{
    WinStage *c = (WinStage *) b;
    paramFree(&c->table);
    if (c->hasRef)
        paramFree(&c->refImages);
    paramFree(&c->thr);
    if (c->hasMinFlux)
        paramFree(&c->minFlux);
    if (c->hasPeakThr)
        paramFree(&c->peakThr);
    free(c);
}

extern "C" daoGpuStage *daoGpuCentroidWindowsCreate(daoGpuPort *in, IMAGE *table, IMAGE *refImages, IMAGE *threshold,
                                                    IMAGE *peakThreshold, IMAGE *minFlux, int method, int peak,
                                                    daoGpuPort *out)
{
    const long nWin = isFloat(table) ? nelem(table) / WIN_COLS : 0;
    if (!isFloat(in) || !isFloat(out) || !isFloat(threshold) || nWin < 1 || nelem(table) % WIN_COLS
        || nelem(out) < 3 * nWin || (minFlux && (!isFloat(minFlux) || nelem(minFlux) < 1))
        || (peakThreshold && (!isFloat(peakThreshold) || nelem(peakThreshold) < nWin))
        || (refImages && (!isFloat(refImages) || refImages->md[0].size[0] % nWin))) {
        daoError("centroidWindows: float SHMs expected: a table of %d values per window, reference images "
                 "(windows x height) x width, peak thresholds 1 per window, output 3 x windows\n", WIN_COLS);
        return NULL;
    }
    if (method != WIN_CORRELATION && method != WIN_CORRELATION_NORMALIZED && method != WIN_COG) {
        daoError("centroidWindows: method %d unknown\n", method);
        return NULL;
    }
    if (peak < WIN_PEAK_MAX || peak > WIN_PEAK_BARY_THRESHOLD_FRACTION
        || (method == WIN_COG && peak < WIN_PEAK_BARY)) {
        daoError("centroidWindows: estimator %d does not apply (a centre of gravity takes a barycentre)\n", peak);
        return NULL;
    }
    if (peak == WIN_PEAK_BARY_THRESHOLD_FRACTION && !peakThreshold) {
        daoError("centroidWindows: barycenterThresholdFraction needs the peak thresholds (1 per window)\n");
        return NULL;
    }
    if (method != WIN_COG && !refImages) {
        daoError("centroidWindows: a correlation needs the reference images\n");
        return NULL;
    }
    int dev;
    cudaDeviceProp prop;
    cudaGetDevice(&dev);
    cudaGetDeviceProperties(&prop, dev);
    WinStage *c = (WinStage *) calloc(1, sizeof *c);
    c->base.name = "centroidWindows";
    c->base.in = in;
    c->base.out = out;
    c->base.cnt2FromIn = 1;
    c->base.update = winUpdate;
    c->base.run = winRun;
    c->base.destroy = winDestroy;
    c->nWin = (int) nWin;
    c->method = method;
    c->peak = peak;
    c->imW = in->shm->md[0].size[1];
    c->imH = in->shm->md[0].size[0];
    c->hasRef = refImages != NULL;
    c->refW = refImages ? refImages->md[0].size[1] : 0;
    c->refH = refImages ? (int) (refImages->md[0].size[0] / nWin) : 0;
    c->hasMinFlux = minFlux != NULL;
    c->hasPeakThr = peakThreshold != NULL;
    c->shmemMax = prop.sharedMemPerBlockOptin;
    if (!paramInit(&c->table, table, (size_t) nWin * WIN_COLS * sizeof(float))
        || (refImages && !paramInit(&c->refImages, refImages, (size_t) nelem(refImages) * sizeof(float)))
        || !paramInit(&c->thr, threshold, sizeof(float))
        || (minFlux && !paramInit(&c->minFlux, minFlux, sizeof(float)))
        || (peakThreshold && !paramInit(&c->peakThr, peakThreshold, (size_t) nWin * sizeof(float))) || !winLayout(c)) {
        winDestroy(&c->base);
        return NULL;
    }
    daoInfo("centroidWindows: %d windows, %s, peak %d, on %s -> %s\n", c->nWin,
            method == WIN_COG ? "centre of gravity" : method == WIN_CORRELATION ? "correlation" : "normalised correlation",
            peak, in->shm->name, out->shm->name);
    return &c->base;
}
