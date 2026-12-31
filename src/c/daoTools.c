/*****************************************************************************
  DAO project
  RTC library tools
  S.Cetre
 *****************************************************************************/

 /*==========================================================================*/
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <string.h>
#include <unistd.h>
#include <stdarg.h>
#include <fcntl.h>
#include <time.h>
#include <sys/stat.h>
#include <signal.h>
#if defined(__x86_64__) || defined(__i386__)
#include <xmmintrin.h>
#include <pmmintrin.h>
#endif
#include "daoTools.h"

/* Strict IEEE floating point for a region of functions, whatever the flags of
 * the library (-Ofast / -ffast-math): no reassociation, no reciprocal, no fused
 * multiply-add, so the results follow the source order exactly and are the same
 * on every CPU (amd64, arm64). Used by daoCentroidSpotsRelative and
 * daoCentroidSpotsRelativeFast, which must give identical results. */
#if defined(__clang__)
#define DAO_STRICT_FP_BEGIN _Pragma("float_control(precise, on, push)") _Pragma("STDC FP_CONTRACT OFF")
#define DAO_STRICT_FP_END   _Pragma("float_control(pop)")
#elif defined(__GNUC__)
#define DAO_STRICT_FP_BEGIN _Pragma("GCC push_options") _Pragma("GCC optimize(\"no-fast-math\", \"fp-contract=off\", \"no-trapping-math\", \"no-math-errno\")")
#define DAO_STRICT_FP_END   _Pragma("GCC pop_options")
#else
#define DAO_STRICT_FP_BEGIN
#define DAO_STRICT_FP_END
#endif

/* @brief Extracts the local name from a shared memory absolute path
 * (format: '/.../<localName>.im.shm'). Pass NULL for 'localName' with
 * valid 'len' to query required buffer size; then re-invoke with a
 * correctly-sized buffer and NULL for 'len'.
 *
 * @shmPath Shared memory absolute path.
 * @localName Output buffer for the local name (or NULL to query size).
 * @len Output for required buffer length (or NULL when writing result).
*/
int daoToolsLocalName(const char* shmPath, char* localName, int* len) {
    const char* pathEnd = strrchr(shmPath, '/');
    const char* nameEnd = strchr(shmPath, '.');
    if (!pathEnd || !nameEnd) {
        return DAO_ERROR;
    }

    int nCharsCopy = nameEnd - pathEnd; // note: extra char for null-terminator.

    if (!localName && len) {
        *len = nCharsCopy;
    }
    else if (localName && !len) {
        memcpy(localName, pathEnd + 1, nCharsCopy - 1);
        localName[nCharsCopy - 1] = '\0';
    }
    else {
        return DAO_ERROR;
    }

    return DAO_SUCCESS;
}

/** Compute 32-bit XOR checksum over buffer
 */
uint32_t daoComputeChecksum(const void* data, size_t length_bytes) {
    const uint32_t* words = (const uint32_t*)data;
    size_t num_words = length_bytes / 4;
    uint32_t checksum = 0;

    // XOR each 32-bit word
    for (size_t i = 0; i < num_words; ++i) {
        checksum ^= words[i];
    }

    return checksum;
}

/**
 * @brief convert IP address (AAA.BBB.CCC.DDD) to integer
 *
 * @param ip
 * @return unsigned
 */
unsigned daoToolsIp2Int(const char* ip) {
    daoTrace("\n");
    /* The return value. */
    unsigned v = 0;
    /* The count of the number of bytes processed. */
    int i;
    /* A pointer to the next digit to process. */
    const char* start;

    start = ip;
    for (i = 0; i < 4; i++) {
        /* The digit being processed. */
        char c;
        /* The value of this byte. */
        int n = 0;
        while (1) {
            c = *start;
            start++;
            if (c >= '0' && c <= '9') {
                n *= 10;
                n += c - '0';
            }
            /* We insist on stopping at "." if we are still parsing
               the first, second, or third numbers. If we have reached
               the end of the numbers, we will allow any character. */
            else if ((i < 3 && c == '.') || i == 3) {
                break;
            }
            else {
                return DAO_ERROR;
            }
        }
        if (n >= 256) {
            return DAO_ERROR;
        }
        v *= 256;
        v += n;
    }
    return v;
}

/**
 * @brief Insert a prefix before the `.im.shm` suffix of a shared-memory name.
 *
 * @param base_string Base shared-memory object name.
 * @param prefix String inserted before the fixed `.im.shm` suffix.
 * @param final_string Output buffer receiving the rewritten name.
 */
void daoToolsInsertShmNamePrefix(const char* base_string, const char* prefix, char* final_string) {
    daoTrace("\n");
    daoToolsInsertShmNamePrefixN(base_string, prefix, final_string, 128);
}

int daoToolsInsertShmNamePrefixN(const char* base_string, const char* prefix,
                                 char* final_string, size_t size) {
    daoTrace("\n");
    const char* suffix = ".im.shm";
    size_t suffix_length = strlen(suffix);
    size_t base_string_length = strlen(base_string);

    if (base_string_length <= suffix_length) {
        printf("Invalid string format.\n");
        return DAO_ERROR;
    }

    size_t prefix_index = base_string_length - suffix_length;

    int n = snprintf(final_string, size, "%.*s%s%s", (int)prefix_index, base_string, prefix, suffix);
    if (n < 0 || (size_t)n >= size) {
        daoError("SHM name %.*s%s%s is too long (max %zu characters)\n",
                 (int)prefix_index, base_string, prefix, suffix, size - 1);
        return DAO_ERROR;
    }
    return DAO_SUCCESS;
}

void daoToolsArgName(char* dst, size_t size, const char* arg) {
    if (strlen(arg) >= size) {
        daoError("Name %s is too long (max %zu characters)\n", arg, size - 1);
        exit(EXIT_FAILURE);
    }
    strcpy(dst, arg);
}

void daoToolsShmOpen(const char* name, IMAGE* image) {
    if (name == NULL || name[0] == '\0')
    {
        daoError("no SHM given (see -S and -h)\n");
        exit(EXIT_FAILURE);
    }
    if (daoShmOpen(name, image) != DAO_SUCCESS) {
        DAO_SHM_INFO info;
        int_fast8_t why = daoShmInfo(name, &info);
        if (why == DAO_NOTREADY)
        {
            daoError("Cannot open SHM %s: the file is missing or not ready (still being created?)\n", name);
        }
        else if (why == DAO_ERROR)
        {
            daoError("Cannot open SHM %s: not a dao SHM of this layout (made by another dao version?)\n", name);
        }
        else
        {
            daoError("Cannot open SHM %s\n", name);
        }
        exit(EXIT_FAILURE);
    }
}

/* 1 if arg is "-h" or "--help" */
int daoToolsIsHelp(const char* arg)
{
    if (arg == NULL)
    {
        return 0;
    }
    return strcmp(arg, "-h") == 0 || strcmp(arg, "--help") == 0;
}

/* 1 if any argument after the program name is "-h" or "--help" */
int daoToolsHelpRequested(int argc, char** argv)
{
    int i;
    for (i = 1; i < argc; i++)
    {
        if (daoToolsIsHelp(argv[i]))
        {
            return 1;
        }
    }
    return 0;
}

const char* daoToolsArgValue(int* argc, char*** argv, const char* opt)
{
    if (*argc <= 0 || **argv == NULL)
    {
        daoError("%s needs a value (see -h)\n", opt);
        exit(2);
    }
    const char* value = **argv;
    (*argv)++;
    (*argc)--;
    return value;
}

long daoToolsArgInt(int* argc, char*** argv, const char* opt)
{
    const char* value = daoToolsArgValue(argc, argv, opt);
    char* end;
    errno = 0;
    long x = strtol(value, &end, 10);
    if (end == value || *end != '\0' || errno != 0)
    {
        daoError("%s: '%s' is not a whole number\n", opt, value);
        exit(2);
    }
    return x;
}

double daoToolsArgDouble(int* argc, char*** argv, const char* opt)
{
    const char* value = daoToolsArgValue(argc, argv, opt);
    char* end;
    errno = 0;
    double x = strtod(value, &end);
    if (end == value || *end != '\0' || errno != 0)
    {
        daoError("%s: '%s' is not a number\n", opt, value);
        exit(2);
    }
    return x;
}

int_fast8_t daoToolsShmCombineClip(IMAGE **channels, IMAGE *sum, IMAGE *out, int nbChannel, int nbVal, float clip)
{
    float clipped[nbVal];

    if (sum->md[0].atype != _DATATYPE_FLOAT || out->md[0].atype != _DATATYPE_FLOAT)
    {
        daoError("%s, %s: float SHMs expected\n", sum->name, out->name);
        return DAO_ERROR;
    }
    sum->md[0].cnt2 = out->md[0].cnt2;
    if (daoShmCombine(channels, sum, nbChannel, nbVal) == DAO_ERROR)
        return DAO_ERROR;
    const float *v = sum->array.F + sum->md[0].nelement * (uint64_t) sum->md[0].fifo_last_written;
    for (int i = 0; i < nbVal; i++)
        clipped[i] = v[i] > clip ? clip : v[i] < -clip ? -clip : v[i];
    return daoShmSetData(out, clipped, nbVal);
}

void daoToolsArgNameNext(int* argc, char*** argv, const char* opt, char* dst, size_t size)
{
    daoToolsArgName(dst, size, daoToolsArgValue(argc, argv, opt));
}

void daoToolsOnExitSignals(void (*handler)(int))
{
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = handler;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_RESTART;          /* as signal(): the waits of the loop still return */
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
}

void daoToolsShmRelease(IMAGE** image)
{
    if (image == NULL || *image == NULL)
    {
        return;
    }
    daoShmClose(*image);
    free(*image);
    *image = NULL;
}

static double daoToolsElapsed(const struct timespec* from, const struct timespec* to)
{
    return (double)(to->tv_sec - from->tv_sec) + (double)(to->tv_nsec - from->tv_nsec) * 1e-9;
}

int daoToolsWait(IMAGE* shm, int semNb, double seconds)
{
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    long ns = until.tv_nsec + (long)((seconds - (long)seconds) * 1e9);
    until.tv_sec += (time_t)seconds + ns / 1000000000L;
    until.tv_nsec = ns % 1000000000L;
    int r = daoShmWaitSemTimeout(shm, semNb, &until);
    if (r == DAO_SUCCESS || r == DAO_TIMEOUT)
    {
        return r;
    }
    daoError("cannot wait for the frames of %s (see above)\n", shm->md ? shm->md[0].name : "?");
    exit(EXIT_FAILURE);
}

/* ----------------------------------------------------------------------
 * Reading an input written in parts (see daoTools.h)
 * ---------------------------------------------------------------------- */

/** @brief Absolute CLOCK_REALTIME deadline `seconds` from now */
static struct timespec daoToolsDeadline(double seconds)
{
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    long ns = until.tv_nsec + (long)((seconds - (long)seconds) * 1e9);
    until.tv_sec += (time_t)seconds + ns / 1000000000L;
    until.tv_nsec = ns % 1000000000L;
    return until;
}

/** @brief Newest frame number announced for packet id (being written or the last one written) */
static uint64_t daoToolsPartEntry(IMAGE *shm, uint32_t id)
{
    volatile IMAGE_METADATA *md = (volatile IMAGE_METADATA *)shm->md;
    uint32_t n = md[0].fifo_size ? md[0].fifo_size : 1;
    uint32_t lw = md[0].fifo_last_written % n;
    uint32_t w = (lw + 1) % n;
    uint64_t a = md[w].lastNbArray[id] & ~DAO_PART_WAITER;
    uint64_t b = md[lw].lastNbArray[id] & ~DAO_PART_WAITER;
    return (int64_t)((a - b) << 1) >= 0 ? a : b;
}

int daoToolsPartReaderInit(daoToolsPartReader *r, IMAGE *shm, int64_t spinNs)
{
    uint32_t pos, nb, id;

    memset(r, 0, sizeof(*r));
    r->shm = shm;
    r->spinNs = spinNs;
    uint32_t count = shm->md[0].partCount;
    if (count == 0)
    {
        return DAO_NOTREADY;
    }
    for (id = 0; id < count; id++)
    {
        if (daoShmGetPartRange(shm, (uint16_t)id, &pos, &nb) == DAO_SUCCESS && nb > 0)
        {
            break;
        }
    }
    if (id == count)
    {
        return DAO_NOTREADY;    // a table with no element
    }
    r->first = id;
    r->lastFrame = daoToolsPartEntry(shm, id);    // the frame being written now is skipped
    return DAO_SUCCESS;
}

/* The frame starts: every packet id with elements is pending */
static void daoToolsPartStart(daoToolsPartReader *r, uint64_t frame)
{
    uint32_t count = r->shm->md[0].partCount, k, pos, nb;
    r->frame = r->lastFrame = frame;
    r->next = r->first;
    r->left = 0;
    for (k = 0; k < count && k < DAO_PART_MAX; k++)
    {
        r->pending[k] = daoShmGetPartRange(r->shm, (uint16_t)k, &pos, &nb) == DAO_SUCCESS && nb > 0;
        r->left += r->pending[k];
    }
}

int daoToolsPartFrame(daoToolsPartReader *r, double seconds)
{
    struct timespec until = daoToolsDeadline(seconds);
    struct timespec now;

    for (;;)
    {
        uint64_t v = daoToolsPartEntry(r->shm, r->first);
        if (v != 0 && v != r->lastFrame)
        {
            daoToolsPartStart(r, v);
            return DAO_SUCCESS;
        }
        // the next frame number; another one (frames skipped, writer restarted) is
        // seen above once the entry changed
        int w = daoShmWaitPart(r->shm, r->lastFrame + 1, (uint16_t)r->first, &until, r->spinNs, NULL);
        if (w == DAO_SUCCESS)
        {
            daoToolsPartStart(r, r->lastFrame + 1);
            return DAO_SUCCESS;
        }
        if (w == DAO_ERROR)
        {
            return DAO_ERROR;
        }
        clock_gettime(CLOCK_REALTIME, &now);
        if (now.tv_sec > until.tv_sec || (now.tv_sec == until.tv_sec && now.tv_nsec >= until.tv_nsec))
        {
            v = daoToolsPartEntry(r->shm, r->first);
            if (v != 0 && v != r->lastFrame)
            {
                continue;
            }
            return DAO_TIMEOUT;
        }
    }
}

/* Give packet k: DAO_SUCCESS with its range, or DAO_ERROR if the table changed */
static int daoToolsPartGive(daoToolsPartReader *r, uint32_t k, uint16_t *id, uint32_t *pos, uint32_t *nb)
{
    r->pending[k] = 0;
    r->left--;
    while (r->next < DAO_PART_MAX && r->next < r->shm->md[0].partCount && !r->pending[r->next])
    {
        r->next++;
    }
    *id = (uint16_t)k;
    return daoShmGetPartRange(r->shm, (uint16_t)k, pos, nb) == DAO_SUCCESS ? DAO_SUCCESS : DAO_ERROR;
}

int daoToolsPartNext(daoToolsPartReader *r, double seconds, uint16_t *id, uint32_t *pos, uint32_t *nb,
                     void **frame)
{
    struct timespec until = daoToolsDeadline(seconds);
    int64_t spinEnd = 0;
    uint32_t count = r->shm->md[0].partCount;

    if (count > DAO_PART_MAX)
    {
        count = DAO_PART_MAX;
    }
    for (;;)
    {
        if (r->left == 0)
        {
            return DAOTOOLS_PART_DONE;
        }
        // the first pending packet that is there
        for (uint32_t k = r->next; k < count; k++)
        {
            if (!r->pending[k])
            {
                continue;
            }
            int c = daoShmCheckPart(r->shm, r->frame, (uint16_t)k, frame);
            if (c == DAO_SUCCESS)
            {
                return daoToolsPartGive(r, k, id, pos, nb);
            }
            if (c != DAO_NOTREADY)
            {
                return c;                           // DAO_OVERWRITE: this frame is lost
            }
        }
        // none: spin (spinNs), then sleep on the lowest pending one, by slices of 100 us
        // so that another one arriving first is not missed for long
        struct timespec now;
        clock_gettime(CLOCK_REALTIME, &now);
        int64_t t = (int64_t)now.tv_sec * 1000000000LL + now.tv_nsec;
        int64_t end = (int64_t)until.tv_sec * 1000000000LL + until.tv_nsec;
        if (t >= end)
        {
            return DAO_TIMEOUT;
        }
        if (r->spinNs != 0)
        {
            if (spinEnd == 0)
            {
                spinEnd = r->spinNs < 0 ? INT64_MAX : t + r->spinNs;
            }
            if (t < spinEnd)
            {
                continue;                           // spin: look again
            }
        }
        int64_t slice = end - t < 100000 ? end - t : 100000;
        struct timespec u = { (time_t)((t + slice) / 1000000000LL), (long)((t + slice) % 1000000000LL) };
        int w = daoShmWaitPart(r->shm, r->frame, (uint16_t)r->next, &u, 0, frame);
        if (w == DAO_SUCCESS)
        {
            return daoToolsPartGive(r, r->next, id, pos, nb);
        }
        if (w != DAO_TIMEOUT)
        {
            return w;
        }
    }
}

void daoToolsPartCopyLayout(IMAGE *out, IMAGE *in)
{
    uint32_t count = in->md[0].partCount;
    if (out->md[0].nelement != in->md[0].nelement)
    {
        return;
    }
    if (out->md[0].partCount == count
        && memcmp((const void *)out->md[0].partStart, (const void *)in->md[0].partStart,
                  (count + 1) * sizeof(uint32_t)) == 0)
    {
        return;
    }
    daoShmSetPartLayout(out, (const uint32_t *)in->md[0].partStart, count);
}

/* ----------------------------------------------------------------------
 * The loop of a stage working by packets or by whole frames (see daoTools.h)
 * ---------------------------------------------------------------------- */

void daoToolsPartHelp(void)
{
    printf("   -P <spin_ns>     process the input packet by packet while it is written, when it has a\n");
    printf("                    packet table (daoShmSetPartLayout; whole frames until then): each part\n");
    printf("                    as soon as it is there, the output published at the end of the frame.\n");
    printf("                    spin_ns: 0 sleep while waiting, -1 spin, N spin N ns then sleep\n");
}

size_t daoToolsTypeSize(int atype)
{
    switch (atype)
    {
        case _DATATYPE_UINT8: case _DATATYPE_INT8: return 1;
        case _DATATYPE_UINT16: case _DATATYPE_INT16: return 2;
        case _DATATYPE_UINT32: case _DATATYPE_INT32: case _DATATYPE_FLOAT: return 4;
        case _DATATYPE_UINT64: case _DATATYPE_INT64: case _DATATYPE_DOUBLE: return 8;
        case _DATATYPE_COMPLEX_FLOAT: return 8;
        case _DATATYPE_COMPLEX_DOUBLE: return 16;
        default: return 0;
    }
}

uint32_t daoToolsExtractRange(const void *in, size_t esize, const uint32_t *mask, void *out, uint32_t pos,
                              uint32_t nb, uint32_t outPos)
{
    uint32_t o = outPos, end = pos + nb, k;
#define DAO_EXTRACT_RANGE(T)                                                            \
    do                                                                                  \
    {                                                                                   \
        const T *src = (const T *)in;                                                   \
        T *dst = (T *)out;                                                              \
        for (k = pos; k < end; k++)                                                     \
        {                                                                               \
            if (mask[k] == 1)                                                           \
            {                                                                           \
                dst[o++] = src[k];                                                      \
            }                                                                           \
        }                                                                               \
    } while (0)
    switch (esize)
    {
        case 1: DAO_EXTRACT_RANGE(uint8_t); break;
        case 2: DAO_EXTRACT_RANGE(uint16_t); break;
        case 4: DAO_EXTRACT_RANGE(uint32_t); break;
        case 8: DAO_EXTRACT_RANGE(uint64_t); break;
        default:
            for (k = pos; k < end; k++)
            {
                if (mask[k] == 1)
                {
                    memcpy((char *)out + (size_t)o++ * esize, (const char *)in + (size_t)k * esize, esize);
                }
            }
    }
#undef DAO_EXTRACT_RANGE
    return o - outPos;
}

uint32_t daoToolsSubstractExtractRange(const void *a, const void *b, int atype, const uint32_t *mask, void *out,
                                       uint32_t pos, uint32_t nb, uint32_t outPos, int normalize,
                                       const void *norm)
{
    uint32_t o = outPos, end = pos + nb, k;
#define DAO_SUBEXT_RANGE(T)                                                             \
    do                                                                                  \
    {                                                                                   \
        const T *A = (const T *)a, *B = (const T *)b;                                   \
        T *O = (T *)out;                                                                \
        for (k = pos; k < end; k++)                                                     \
            if (mask[k] == 1)                                                           \
                O[o++] = A[k] - B[k];                                                   \
    } while (0)
#define DAO_SUBEXT_RANGE_NORM(T)                                                        \
    do                                                                                  \
    {                                                                                   \
        const T *A = (const T *)a, *B = (const T *)b, n = ((const T *)norm)[0];          \
        T *O = (T *)out;                                                                \
        for (k = pos; k < end; k++)                                                     \
            if (mask[k] == 1)                                                           \
                O[o++] = (A[k] - B[k]) / n;                                             \
    } while (0)
    switch (atype)
    {
        case _DATATYPE_UINT8:  DAO_SUBEXT_RANGE(uint8_t); break;
        case _DATATYPE_INT8:   DAO_SUBEXT_RANGE(int8_t); break;
        case _DATATYPE_UINT16: DAO_SUBEXT_RANGE(uint16_t); break;
        case _DATATYPE_INT16:  DAO_SUBEXT_RANGE(int16_t); break;
        case _DATATYPE_UINT32: DAO_SUBEXT_RANGE(uint32_t); break;
        case _DATATYPE_INT32:  DAO_SUBEXT_RANGE(int32_t); break;
        case _DATATYPE_UINT64: DAO_SUBEXT_RANGE(uint64_t); break;
        case _DATATYPE_INT64:  DAO_SUBEXT_RANGE(int64_t); break;
        case _DATATYPE_FLOAT:
            if (normalize) DAO_SUBEXT_RANGE_NORM(float); else DAO_SUBEXT_RANGE(float);
            break;
        case _DATATYPE_DOUBLE:
            if (normalize) DAO_SUBEXT_RANGE_NORM(double); else DAO_SUBEXT_RANGE(double);
            break;
        default: break;
    }
#undef DAO_SUBEXT_RANGE
#undef DAO_SUBEXT_RANGE_NORM
    return o - outPos;
}

void daoToolsPartInOrderStart(daoToolsPartInOrder *o, IMAGE *in)
{
    uint32_t pos, nb;
    o->count = in->md[0].partCount < DAO_PART_MAX ? in->md[0].partCount : DAO_PART_MAX;
    o->next = 0;
    for (uint32_t k = 0; k < o->count; k++)
    {
        /* empty ids are never given: as if there */
        o->done[k] = daoShmGetPartRange(in, (uint16_t)k, &pos, &nb) != DAO_SUCCESS || nb == 0;
    }
}

void daoToolsPartInOrderAdd(daoToolsPartInOrder *o, uint16_t id, uint32_t *from, uint32_t *to)
{
    if (id < o->count)
    {
        o->done[id] = 1;
    }
    *from = o->next;
    while (o->next < o->count && o->done[o->next])
    {
        o->next++;
    }
    *to = o->next;
}

void daoToolsPartRun(daoToolsPartStage *st, int *end)
{
    daoToolsPartReader *pr = malloc(sizeof(daoToolsPartReader));
    daoToolsLoopStatus status;
    long lost = 0;
    int warned = 0;
    char extra[256];

    daoToolsLoopStatusInit(&status);
    while (!*end)
    {
        if (st->part && daoToolsPartReaderInit(pr, st->in, st->spinNs) == DAO_SUCCESS
            && (!st->setup || st->setup(st->ctx) == DAO_SUCCESS))
        {
            daoInfo("%s: packet by packet\n", st->in->md[0].name);
            warned = 0;
            while (!*end)
            {
                int f = daoToolsPartFrame(pr, 1.0);
                if (f == DAO_ERROR || st->in->md[0].partCount == 0)
                {
                    break;                          // the table was removed: whole frames
                }
                if (f != DAO_SUCCESS)
                {
                    daoToolsLoopStatusWait(&status);
                    continue;
                }
                daoToolsLoopStatusStart(&status);
                if (st->frameStart && st->frameStart(st->ctx, pr->frame) != DAO_SUCCESS)
                {
                    break;                          // set up again
                }
                uint16_t id;
                uint32_t pos, nb;
                void *in;
                int r;
                while ((r = daoToolsPartNext(pr, 1.0, &id, &pos, &nb, &in)) == DAO_SUCCESS)
                {
                    st->packet(st->ctx, pr->frame, id, pos, nb, in);
                }
                if (r == DAOTOOLS_PART_DONE)
                {
                    st->frameEnd(st->ctx, pr->frame);
                    const char *x = st->status ? st->status(st->ctx) : NULL;
                    snprintf(extra, sizeof extra, "%s", x ? x : "");
                    if (lost)
                    {
                        daoToolsLoopStatusEnd(&status, "%s lost=%ld", extra, lost);
                    }
                    else
                    {
                        daoToolsLoopStatusEnd(&status, extra[0] ? "%s" : NULL, extra);
                    }
                }
                else if (r == DAO_ERROR)
                {
                    break;                          // the table changed
                }
                else
                {
                    lost++;                         // late (DAO_OVERWRITE) or stalled: not published
                }
            }
            continue;
        }
        if (st->part && !warned)
        {
            daoWarning("%s has no packet table (daoShmSetPartLayout): whole frames until it has one\n",
                       st->in->md[0].name);
            warned = 1;
        }
        if (st->part)
        {
            // posts of the frames already done packet by packet: not frames to do again
            while (daoToolsWait(st->in, st->semNb, 0.0) == DAO_SUCCESS)
            {
            }
        }
        while (!*end)
        {
            if (st->part && st->in->md[0].partCount > 0)
            {
                break;                              // the input has a packet table now
            }
            if (daoToolsWait(st->in, st->semNb, 1.0) == DAO_SUCCESS)
            {
                daoToolsLoopStatusStart(&status);
                st->whole(st->ctx);
                const char *x = st->status ? st->status(st->ctx) : NULL;
                daoToolsLoopStatusEnd(&status, x ? "%s" : NULL, x);
            }
            else
            {
                daoToolsLoopStatusWait(&status);
            }
        }
    }
    free(pr);
}

int daoToolsPartMaskPlanInit(daoToolsPartMaskPlan *p, IMAGE *in, const uint32_t *mask)
{
    uint32_t count = in->md[0].partCount;
    memset(p, 0, sizeof(*p));
    if (count == 0)
    {
        return DAO_NOTREADY;
    }
    p->count = count;
    p->outStart = malloc(sizeof(uint32_t) * (count + 1));
    uint32_t n = 0, id = 0;
    uint32_t total = in->md[0].partStart[count];
    for (uint32_t k = 0; k <= total; k++)
    {
        while (id <= count && in->md[0].partStart[id] == k)
        {
            p->outStart[id++] = n;              // the outputs before input element k
        }
        if (k < total && mask[k] == 1)
        {
            n++;
        }
    }
    while (id <= count)
    {
        p->outStart[id++] = n;
    }
    p->nOut = n;
    return DAO_SUCCESS;
}

void daoToolsPartMaskPlanFree(daoToolsPartMaskPlan *p)
{
    free(p->outStart);
    memset(p, 0, sizeof(*p));
}

int daoToolsPartMaskLayout(const daoToolsPartMaskPlan *p, IMAGE *out)
{
    if (p->nOut > out->md[0].nelement)
    {
        return DAO_ERROR;
    }
    return daoShmSetPartLayout(out, p->outStart, p->count);
}

/**
 * @brief Calibrate elements pos .. pos + nb - 1 (see daoTools.h)
 */
int_fast8_t daoToolsCalibrateRange(const void *in, int inType, IMAGE *ffShm, IMAGE *bgShm,
                                   void *out, int outType, uint32_t pos, uint32_t nb)
{
    uint32_t k, end = pos + nb;

/* out[k] = (in[k] - bg[k]) * ff[k] for the elements of the packet, in of type T, out of type OT */
#define DAO_CAL_RANGE(T, OT)                                                            \
    do                                                                                  \
    {                                                                                   \
        const T *src = (const T *)in;                                                   \
        for (k = pos; k < end; k++)                                                     \
        {                                                                               \
            o[k] = (OT)(((OT)src[k] - bg[k]) * ff[k]);                                  \
        }                                                                               \
    } while (0)

    if (outType == _DATATYPE_FLOAT)
    {
        float *o = (float *)out;
        const float *bg = bgShm->array.F, *ff = ffShm->array.F;
        switch (inType)
        {
            case _DATATYPE_UINT8:  DAO_CAL_RANGE(uint8_t, float); break;
            case _DATATYPE_INT8:   DAO_CAL_RANGE(int8_t, float); break;
            case _DATATYPE_UINT16: DAO_CAL_RANGE(uint16_t, float); break;
            case _DATATYPE_INT16:  DAO_CAL_RANGE(int16_t, float); break;
            case _DATATYPE_UINT32: DAO_CAL_RANGE(uint32_t, float); break;
            case _DATATYPE_INT32:  DAO_CAL_RANGE(int32_t, float); break;
            case _DATATYPE_UINT64: DAO_CAL_RANGE(uint64_t, float); break;
            case _DATATYPE_INT64:  DAO_CAL_RANGE(int64_t, float); break;
            case _DATATYPE_FLOAT:  DAO_CAL_RANGE(float, float); break;
            case _DATATYPE_DOUBLE: DAO_CAL_RANGE(double, float); break;
            default: return DAO_ERROR;
        }
    }
    else if (outType == _DATATYPE_DOUBLE)
    {
        double *o = (double *)out;
        const double *bg = bgShm->array.D, *ff = ffShm->array.D;
        switch (inType)
        {
            case _DATATYPE_UINT8:  DAO_CAL_RANGE(uint8_t, double); break;
            case _DATATYPE_INT8:   DAO_CAL_RANGE(int8_t, double); break;
            case _DATATYPE_UINT16: DAO_CAL_RANGE(uint16_t, double); break;
            case _DATATYPE_INT16:  DAO_CAL_RANGE(int16_t, double); break;
            case _DATATYPE_UINT32: DAO_CAL_RANGE(uint32_t, double); break;
            case _DATATYPE_INT32:  DAO_CAL_RANGE(int32_t, double); break;
            case _DATATYPE_UINT64: DAO_CAL_RANGE(uint64_t, double); break;
            case _DATATYPE_INT64:  DAO_CAL_RANGE(int64_t, double); break;
            case _DATATYPE_FLOAT:  DAO_CAL_RANGE(float, double); break;
            case _DATATYPE_DOUBLE: DAO_CAL_RANGE(double, double); break;
            default: return DAO_ERROR;
        }
    }
    else
    {
        return DAO_ERROR;
    }
#undef DAO_CAL_RANGE
    return DAO_SUCCESS;
}

long daoToolsShmValues(IMAGE* shm)
{
    return (long)shm->md[0].nelement;
}

void daoToolsShmCheck(IMAGE* shm, const char* name, int atype, long minValues)
{
    if (atype >= 0 && shm->md[0].atype != atype)
    {
        daoError("%s: data type %d, %d expected\n", name, shm->md[0].atype, atype);
        exit(EXIT_FAILURE);
    }
    if (daoToolsShmValues(shm) < minValues)
    {
        daoError("%s: %ld values, at least %ld needed\n", name, daoToolsShmValues(shm), minValues);
        exit(EXIT_FAILURE);
    }
}

void daoToolsLoopStatusInit(daoToolsLoopStatus* st)
{
    memset(st, 0, sizeof *st);
    clock_gettime(CLOCK_MONOTONIC, &st->tPrint);
}

void daoToolsLoopStatusStart(daoToolsLoopStatus* st)
{
    clock_gettime(CLOCK_MONOTONIC, &st->tStart);
    if (st->waits > 0)
    {                 /* the frames come back: count from here */
        st->waits = 0;
        st->tPrint = st->tStart;
    }
}

void daoToolsLoopStatusEnd(daoToolsLoopStatus* st, const char* fmt, ...)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    double us = daoToolsElapsed(&st->tStart, &now) * 1e6;
    st->sumUs += us;
    if (us > st->maxUs)
    {
        st->maxUs = us;
    }
    st->frames++;
    double since = daoToolsElapsed(&st->tPrint, &now);
    if (since < 1.0)
    {
        return;
    }
    char extra[256] = "";
    if (fmt != NULL)
    {
        va_list args;
        va_start(args, fmt);
        vsnprintf(extra, sizeof extra, fmt, args);
        va_end(args);
    }
    printf("\rcomp %8.2f us (max %8.2f us), %9.1f Hz%s    ",
        st->sumUs / st->frames, st->maxUs, st->frames / since, extra);
    fflush(stdout);
    st->sumUs = st->maxUs = 0.0;
    st->frames = 0;
    st->tPrint = now;
}

void daoToolsLoopStatusWait(daoToolsLoopStatus* st)
{
    st->waits++;
    printf("\rwaiting for data (%ld s)                                                  ", st->waits);
    fflush(stdout);
    st->sumUs = st->maxUs = 0.0;
    st->frames = 0;
    clock_gettime(CLOCK_MONOTONIC, &st->tPrint);
}

/* Deprecated: daoThreadSetRtPriority (daoThread.h, daoBase) does it, the same on every platform
 * (the fallback to this user's rtprio limit and the warnings included). */
void daoToolsSetRtPriority(int priority)
{
    daoThreadSetRtPriority(NULL, priority);
}

#define DAO_LOG_TAG_LEN            32
#define DAO_LOG_MAX_TAGS           256
#define DAO_LOG_THROTTLE_SECONDS   1
#define DAO_LOG_MAX_FILE_BYTES     (20L * 1024 * 1024)

typedef struct {
    unsigned long pathHash;
    char tag[DAO_LOG_TAG_LEN];
    time_t lastWrite;
    unsigned long suppressed;
} DaoLogThrottleEntry;

static DaoLogThrottleEntry gDaoLogThrottleTable[DAO_LOG_MAX_TAGS];
static int gDaoLogThrottleCount = 0;
static daoMutex gDaoLogThrottleMutex = DAO_MUTEX_INIT;

/* djb2 hash, used only to distinguish which file a tag's throttle state
   belongs to (see daoLogToFile()) -- collisions just mean two different
   paths occasionally share a throttle window, not a correctness issue. */
static unsigned long daoLogHashPath(const char *s) {
    unsigned long h = 5381;
    int c;
    while ((c = *s++)) h = ((h << 5) + h) + (unsigned long)c;
    return h;
}

/**
 * @brief Append one line to a log file, in
 * "<UTC ISO8601 with milliseconds>Z <errorId> <message>" format, with
 * per-tag throttling and size-capped rotation.
 *
 * Throttling: at most one line is actually written per (fileName, errorId)
 * pair per DAO_LOG_THROTTLE_SECONDS second(s) -- the same tag written to
 * two different files (e.g. a habLogTech()/habLogUser() pair sharing one
 * tag) throttles independently per file, they don't suppress each other.
 * Calls arriving inside that window only increment an in-memory
 * suppressed-count for that (file, tag); when the window closes and a
 * line is finally written, a trailing " (x<N> suppressed)" is appended to
 * the message if any calls were suppressed while waiting. `errorId` is
 * part of the throttle key, so callers must pass a stable, unique-per-
 * call-site tag (e.g. "DMRX001") rather than a dynamically formatted
 * string -- a dynamic tag creates a new throttle-table entry every call
 * and defeats throttling entirely.
 *
 * The throttle table holds DAO_LOG_MAX_TAGS entries; if a process
 * somehow exceeds that many distinct tags, further unknown tags are
 * logged unthrottled (fail open) rather than dropped or crashing.
 *
 * Rotation: before writing, if the target file is already larger than
 * DAO_LOG_MAX_FILE_BYTES (20MB), it is renamed to "<path>.old"
 * (replacing any previous .old) so a fresh file is started. One old
 * generation is kept; there is no unbounded growth. This applies per
 * file path, so every path passed through this function gets it.
 *
 * A single write() on an O_APPEND fd is atomic on a local filesystem, so
 * any number of processes can share the same log file without interleaving lines.
 *
 * Note for callers: errorId/fmt content should match the audience of the
 * file being written to -- a path meant as an operator-facing error log
 * should get short, plain-language messages (no errno/hex/byte-counts),
 * while a path meant as a technical/diagnostic log should carry that
 * detail. This function has no way to know which log a given path is, so
 * this is a convention for callers to follow, not something enforced here.
 *
 * @param fileName Path to the log file, or NULL/empty to use "$HOME/dao.log"
 *                 (falls back to "./dao.log" if $HOME is not set).
 * @param errorId Short identifier for the logged event; also the throttle key.
 * @param fmt printf-style format string for the message.
 *
 * @return DAO_SUCCESS on success (including throttled/suppressed calls),
 *         DAO_ERROR if the file could not be opened or written.
 */
int_fast8_t daoLogToFile(const char *fileName, const char *errorId, const char *fmt, ...) {
    /* Resolve the real target path up front (before the throttle check),
       so the default-path fallback participates in the per-file throttle
       key consistently. */
    char defaultPath[256];
    if (fileName == NULL || fileName[0] == '\0') {
        const char *home = getenv("HOME");
        snprintf(defaultPath, sizeof(defaultPath), "%s/dao.log", home ? home : ".");
        fileName = defaultPath;
    }

    const char *tagSrc = errorId ? errorId : "";
    char tagKey[DAO_LOG_TAG_LEN];
    size_t tagLen = strlen(tagSrc);
    if (tagLen >= sizeof(tagKey)) tagLen = sizeof(tagKey) - 1;
    memcpy(tagKey, tagSrc, tagLen);
    tagKey[tagLen] = '\0';

    unsigned long pathHash = daoLogHashPath(fileName);

    time_t nowSec = time(NULL);
    int shouldWrite = 0;
    unsigned long suppressedCount = 0;

    daoMutexLock(&gDaoLogThrottleMutex);
    DaoLogThrottleEntry *entry = NULL;
    for (int i = 0; i < gDaoLogThrottleCount; i++) {
        if (gDaoLogThrottleTable[i].pathHash == pathHash &&
            strcmp(gDaoLogThrottleTable[i].tag, tagKey) == 0) {
            entry = &gDaoLogThrottleTable[i];
            break;
        }
    }
    if (entry == NULL && gDaoLogThrottleCount < DAO_LOG_MAX_TAGS) {
        entry = &gDaoLogThrottleTable[gDaoLogThrottleCount++];
        entry->pathHash = pathHash;
        memcpy(entry->tag, tagKey, tagLen + 1);
        entry->lastWrite = 0;
        entry->suppressed = 0;
    }

    if (entry == NULL) {
        // Table full and tag never seen before: fail open rather than drop.
        shouldWrite = 1;
    } else if (nowSec - entry->lastWrite >= DAO_LOG_THROTTLE_SECONDS) {
        shouldWrite = 1;
        suppressedCount = entry->suppressed;
        entry->suppressed = 0;
        entry->lastWrite = nowSec;
    } else {
        entry->suppressed++;
    }
    daoMutexUnlock(&gDaoLogThrottleMutex);

    va_list args;
    va_start(args, fmt);
    if (!shouldWrite) {
        va_end(args);
        return DAO_SUCCESS;
    }

    char msg[400];
    vsnprintf(msg, sizeof(msg), fmt, args);
    va_end(args);

    for (char *p = msg; *p != '\0'; p++) {
        if (*p == '\n' || *p == '\r') *p = ' ';
    }

    if (suppressedCount > 0) {
        size_t msgLen = strnlen(msg, sizeof(msg));
        snprintf(msg + msgLen, sizeof(msg) - msgLen, " (x%lu suppressed)", suppressedCount);
    }

    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    struct tm tmUtc;
    gmtime_r(&now.tv_sec, &tmUtc);
    char ts[32];
    size_t tsLen = strftime(ts, sizeof(ts), "%Y-%m-%dT%H:%M:%S", &tmUtc);
    snprintf(ts + tsLen, sizeof(ts) - tsLen, ".%03ldZ", now.tv_nsec / 1000000);

    char line[512];
    int n = snprintf(line, sizeof(line), "%s %s %s\n", ts, errorId, msg);
    if (n <= 0) return DAO_ERROR;
    if ((size_t)n >= sizeof(line)) n = sizeof(line) - 1;

    struct stat st;
    if (stat(fileName, &st) == 0 && st.st_size > DAO_LOG_MAX_FILE_BYTES) {
        char oldPath[280];
        snprintf(oldPath, sizeof(oldPath), "%s.old", fileName);
        rename(fileName, oldPath);
    }

    int fd = open(fileName, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) return DAO_ERROR;
    if (write(fd, line, (size_t)n) < 0) {
        daoError("Failed to write log %s: %s\n", fileName, strerror(errno));
        close(fd);
        return DAO_ERROR;
    }
    close(fd);
    return DAO_SUCCESS;
}

/**
 * @brief Calibrate an image by applying flatfield and background
 *
 * @param inShm raw image
 * @param ffShm flat field
 * @param bgShm background
 * @param calShm output calibrated image
 * @return int_fast8_t
 */
int_fast8_t daoToolsShmCalibrate(IMAGE* inShm, IMAGE* ffShm, IMAGE* bgShm, IMAGE* calShm) {
    daoTrace("\n");
    int k;
    int calSize = calShm[0].md[0].size[0] * calShm[0].md[0].size[1];
    calShm[0].md[0].cnt2 = inShm[0].md[0].cnt2;
    if (inShm[0].md[0].atype == _DATATYPE_UINT8) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.UI8[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT8) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.SI8[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT16) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.UI16[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT16) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.SI16[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT32) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.UI32[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT32) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.SI32[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT64) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.UI64[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT64) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.SI64[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_FLOAT) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.F[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_DOUBLE) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.F[k] = ((float)inShm[0].array.D[k] - bgShm[0].array.F[k]) * ffShm[0].array.F[k];
        }
    }
    daoShmSetDataPartFinalize(&calShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Calibrate an image by applying flatfield and background to DOUBLE precision
 *
 * @param inShm raw image
 * @param ffShm flat field
 * @param bgShm background
 * @param calShm output calibrated image
 * @return int_fast8_t
 */
int_fast8_t daoToolsShmCalibrate64(IMAGE* inShm, IMAGE* ffShm, IMAGE* bgShm, IMAGE* calShm) {
    daoTrace("\n");
    int k;
    int calSize = calShm[0].md[0].size[0] * calShm[0].md[0].size[1];
    calShm[0].md[0].cnt2 = inShm[0].md[0].cnt2;
    // Formula matches daoToolsShmCalibrate (float path): (in - bg) * ff,
    // i.e. dark-subtract before flat-fielding. This used to be
    // (in * ff) - bg here, a different (incorrect) calibration order, and
    // the _DATATYPE_FLOAT branch read inShm[0].array.D (double) on a float
    // image and ffShm[0].array.F (float) instead of .D - both fixed below.
    if (inShm[0].md[0].atype == _DATATYPE_UINT8) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.UI8[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT8) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.SI8[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT16) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.UI16[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT16) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.SI16[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT32) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.UI32[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT32) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.SI32[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT64) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.UI64[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT64) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.SI64[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_FLOAT) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.F[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_DOUBLE) {
        for (k = 0; k < calSize; k++) {
            calShm[0].array.D[k] = ((double)inShm[0].array.D[k] - bgShm[0].array.D[k]) * ffShm[0].array.D[k];
        }
    }
    daoShmSetDataPartFinalize(&calShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Calibrate an image by applying flatfield and background
 *
 * @param inShm raw image
 * @param ffShm flat field
 * @param bgShm background
 * @param maskShm mask for the calibrated image
 * @param calShm output calibrated image
 * @return int_fast8_t
 */
/* cal[mask[k]] = in[k] * ff[k] - bg[k] for the elements k of pos .. pos + nb - 1 in the mask
 * (mask[k] != -1); the code of daoToolsShmCalibratePws, by packet or on the whole frame */
void daoToolsCalibratePwsRange(const void *in, int inType, const float *ff, const float *bg, const int32_t *mask,
                               float *cal, uint32_t pos, uint32_t nb)
{
    uint32_t k, end = pos + nb;
#define DAO_CALPWS_RANGE(T)                                                             \
    do                                                                                  \
    {                                                                                   \
        const T *src = (const T *)in;                                                   \
        for (k = pos; k < end; k++)                                                     \
            if (mask[k] != -1)                                                          \
                cal[mask[k]] = ((float)src[k] * ff[k]) - bg[k];                         \
    } while (0)
    switch (inType)
    {
        case _DATATYPE_UINT8:  DAO_CALPWS_RANGE(uint8_t); break;
        case _DATATYPE_INT8:   DAO_CALPWS_RANGE(int8_t); break;
        case _DATATYPE_UINT16: DAO_CALPWS_RANGE(uint16_t); break;
        case _DATATYPE_INT16:  DAO_CALPWS_RANGE(int16_t); break;
        case _DATATYPE_UINT32: DAO_CALPWS_RANGE(uint32_t); break;
        case _DATATYPE_INT32:  DAO_CALPWS_RANGE(int32_t); break;
        case _DATATYPE_UINT64: DAO_CALPWS_RANGE(uint64_t); break;
        case _DATATYPE_INT64:  DAO_CALPWS_RANGE(int64_t); break;
        case _DATATYPE_FLOAT:  DAO_CALPWS_RANGE(float); break;
        case _DATATYPE_DOUBLE: DAO_CALPWS_RANGE(double); break;
        default: break;
    }
#undef DAO_CALPWS_RANGE
}

DAO_STRICT_FP_BEGIN
/* *flux += cal[mask[k]] for the elements k of pos .. pos + nb - 1 in the mask, one after
 * the other (strict floating point: the same sum by packets in order as on the whole frame) */
void daoToolsCalibratePwsFlux(const float *cal, const int32_t *mask, uint32_t pos, uint32_t nb, float *flux)
{
    float f = *flux;
    for (uint32_t k = pos; k < pos + nb; k++)
    {
        if (mask[k] != -1)
        {
            f += cal[mask[k]];
        }
    }
    *flux = f;
}
DAO_STRICT_FP_END

/**
 * @brief Calibrate an image of a pyramid by applying flatfield and background: cal[mask[k]]
 * = in[k] * ff[k] - bg[k] over the mask (mask[k] != -1), and add the calibrated pixels to
 * flux[0] (which is not reset: the caller does it if wanted)
 *
 * @param inShm raw image
 * @param ffShm flat field
 * @param bgShm background
 * @param maskShm index in the calibrated image of each pixel, -1: not in it (int32)
 * @param calShm output calibrated image
 * @param fluxShm flux[0] += the calibrated pixels
 * @return int_fast8_t
 */
int_fast8_t daoToolsShmCalibratePws(IMAGE* inShm, IMAGE* ffShm, IMAGE* bgShm, IMAGE* maskShm, IMAGE* calShm, IMAGE* fluxShm) {
    daoTrace("\n");
    uint32_t inSize = inShm[0].md[0].size[0] * inShm[0].md[0].size[1];
    calShm[0].md[0].cnt2 = inShm[0].md[0].cnt2;
    daoToolsCalibratePwsRange(inShm[0].array.V, inShm[0].md[0].atype, ffShm[0].array.F, bgShm[0].array.F,
                              maskShm[0].array.SI32, calShm[0].array.F, 0, inSize);
    daoToolsCalibratePwsFlux(calShm[0].array.F, maskShm[0].array.SI32, 0, inSize, &fluxShm[0].array.F[0]);
    daoShmSetDataPartFinalize(&calShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief compute centroif of an image
 *
 * @param img
 * @param height
 * @param width
 * @return int_fast8_t
 */
int_fast8_t daoToolCog(float* img, int height, int width, float* centX, float* centY) {
    daoTrace("\n");
    float sumX = 0;
    float sumY = 0;
    float sumPix = 0;
    float A;
    int x, y;

    for (y = 0; y < height; y++) {
        for (x = 0; x < width; x++) {
            A = img[x * width + y];
            sumPix += A;
            sumX += (x * A);
            sumY += (y * A);
        }
    }
    if (sumPix != 0) {
        *centX = sumX / sumPix;
        *centY = sumY / sumPix;
        daoDebug("Center X: %d  Centroid X: %f\n", width / 2, sumX / sumPix);
        daoDebug("Center Y: %d  Centroid Y: %f\n", height / 2, sumY / sumPix);
    }
    else {
        daoError("Not enought flux to compute centroid");
        return DAO_ERROR;
    }

    return DAO_SUCCESS;
}

/**
 * @brief Apply the servo filter history to a command vector.
 *
 * The function removes the command offset, protects against NaN inputs, updates
 * the delayed command and residual history, and computes the next precomputed
 * filter term used by subsequent calls.
 *
 * @param command Input command vector.
 * @param nbVal Number of command elements.
 * @param filterHistory Persistent filter state and history buffers.
 * @param servoFilter Servo filter coefficients.
 * @param commandOffset Per-element offset removed before filtering.
 * @param filteredCommand Output filtered command vector.
 *
 * @return DAO_SUCCESS on success.
 */
int_fast8_t daoToolsCommandFilter(float* command, int nbVal, daoFilterHistory* filterHistory, float* servoFilter, float* commandOffset, float* filteredCommand) {
    daoTrace("\n");
    // 
    float commandMoff[nbVal];
    int c = 0;
    int pp;
    for (pp = 0; pp < nbVal; pp++) {
        // Check that values to filter are
        // number... safety check to stop propagating nan
        if (isnan(command[pp])) {
            command[pp] = 0.0;
        }
        // Substract command offset
        commandMoff[c] = command[c] - commandOffset[pp];
        filterHistory->dlCmd[filterHistory->step][c] = filteredCommand[pp] = (filterHistory->precal[c] - servoFilter[0] * commandMoff[c]); // * mixingFactor;
        filterHistory->precal[c] = 0.0;
        c += 1;
    }
    memcpy(filterHistory->dlRes[filterHistory->step], commandMoff, nbVal);

    filterHistory->step++;
    if (filterHistory->step == FILTER_ORDER) {
        filterHistory->step = 0;
    }
    // precomputation of servo loop filter for next filterHistory->step
    int i1, i2, i;
    for (i = 0;i < nbVal;i++) {
        i2 = 2 * FILTER_ORDER;
        for (i1 = filterHistory->step; i1 < FILTER_ORDER; i1++, i2--) {
            filterHistory->precal[i] -= servoFilter[i2] * filterHistory->dlCmd[i1][i];
        }
        for (i1 = 0; i1 < filterHistory->step; i1++, i2--) {
            filterHistory->precal[i] -= servoFilter[i2] * filterHistory->dlCmd[i1][i];
        }
        for (i1 = filterHistory->step; i1 < FILTER_ORDER; i1++, i2--) {
            filterHistory->precal[i] += servoFilter[i2] * filterHistory->dlRes[i1][i];
        }
        for (i1 = 0; i1 < filterHistory->step; i1++, i2--) {
            filterHistory->precal[i] += servoFilter[i2] * filterHistory->dlRes[i1][i];
        }
    }

    return DAO_SUCCESS;
}

/**
 * @brief Apply a scalar leaky integrator to a single-precision command vector.
 *
 * @param command Input command vector.
 * @param nbVal Number of command elements.
 * @param leaky Leak factor applied to the previous output.
 * @param gain Integrator gain applied to the offset-corrected input.
 * @param commandOffset Per-element offset removed before integration.
 * @param filteredCommand In-place filtered output vector.
 *
 * @return DAO_SUCCESS on success.
 */
int_fast8_t daoToolsLeakyIntegrator(float* command, int nbVal, float leaky, float gain, float* commandOffset, float* filteredCommand) {
    daoTrace("\n");
    // 
    float commandMoff[nbVal];
    int pp;
    for (pp = 0; pp < nbVal; pp++) {
        // Check that values to filter are
        // number... safety check to stop propagating nan
        if (isnan(command[pp])) {
            command[pp] = 0.0;
        }
        // Substract command offset
        commandMoff[pp] = command[pp] - commandOffset[pp];
        filteredCommand[pp] = leaky * filteredCommand[pp] - gain * commandMoff[pp]; // * mixingFactor;
    }

    return DAO_SUCCESS;
}

/**
 * @brief Apply a scalar leaky integrator to a double-precision command vector.
 *
 * @param command Input command vector.
 * @param nbVal Number of command elements.
 * @param leaky Leak factor applied to the previous output.
 * @param gain Integrator gain applied to the offset-corrected input.
 * @param commandOffset Per-element offset removed before integration.
 * @param filteredCommand In-place filtered output vector.
 *
 * @return DAO_SUCCESS on success.
 */
 int_fast8_t daoToolsLeakyIntegratorDouble(double *command, int nbVal, double leaky, double gain, double *commandOffset, double *filteredCommand)
 {
     daoTrace("\n");
     // 
     double commandMoff[nbVal];
     int pp;
     for(pp = 0; pp < nbVal; pp++)
     {
         // Check that values to filter are
         // number... safety check to stop propagating nan
         if (isnan(command[pp]))
         {
             command[pp] = 0.0;
         }
         // Substract command offset
         commandMoff[pp] = command[pp] - commandOffset[pp];
         filteredCommand[pp] = leaky * filteredCommand[pp] - gain * commandMoff[pp]; // * mixingFactor;
     }
 
     return DAO_SUCCESS;
 }
/**
 * @brief Apply a per-mode leaky integrator to a single-precision vector.
 *
 * @param command Input modal command vector.
 * @param nbVal Number of modes.
 * @param leaky Per-mode leak factors.
 * @param gain Per-mode integrator gains.
 * @param commandOffset Per-mode offset removed before integration.
 * @param filteredCommand In-place filtered output vector.
 *
 * @return DAO_SUCCESS on success.
 */
int_fast8_t daoToolsLeakyModalIntegrator(float* command, int nbVal, float* leaky, float* gain, float* commandOffset, float* filteredCommand) {
    daoTrace("\n");
    // 
    float commandMoff[nbVal];
    int pp;
    for (pp = 0; pp < nbVal; pp++) {
        // Check that values to filter are
        // number... safety check to stop propagating nan
        if (isnan(command[pp])) {
            command[pp] = 0.0;
        }
        // Substract command offset
        commandMoff[pp] = command[pp] - commandOffset[pp];
        filteredCommand[pp] = leaky[pp] * filteredCommand[pp] - gain[pp] * commandMoff[pp]; // * mixingFactor;
    }

    return DAO_SUCCESS;
}

/**
 * @brief Apply a per-mode leaky integrator to a double-precision vector.
 *
 * @param command Input modal command vector.
 * @param nbVal Number of modes.
 * @param leaky Per-mode leak factors.
 * @param gain Per-mode integrator gains.
 * @param commandOffset Per-mode offset removed before integration.
 * @param filteredCommand In-place filtered output vector.
 *
 * @return DAO_SUCCESS on success.
 */
int_fast8_t daoToolsLeakyModalIntegratorDouble(double* command, int nbVal, double* leaky, double* gain, double* commandOffset, double* filteredCommand) {
    daoTrace("\n");
    // 
    double commandMoff[nbVal];
    int pp;
    for (pp = 0; pp < nbVal; pp++) {
        // Check that values to filter are
        // number... safety check to stop propagating nan
        if (isnan(command[pp])) {
            command[pp] = 0.0;
        }
        // Substract command offset
        commandMoff[pp] = command[pp] - commandOffset[pp];
        filteredCommand[pp] = leaky[pp] * filteredCommand[pp] - gain[pp] * commandMoff[pp]; // * mixingFactor;
    }

    return DAO_SUCCESS;
}

int_fast8_t daoToolsPolInit(daoToolsPolHistory* h, int nbVal, int delay) {
    memset(h, 0, sizeof *h);
    if (delay < 1 || nbVal < 1) {
        daoError("pseudo open loop: delay %d and %d values, at least 1 each\n", delay, nbVal);
        return DAO_ERROR;
    }
    h->command = calloc((size_t)(delay + 1) * nbVal, sizeof(float));
    if (h->command == NULL) {
        return DAO_ERROR;
    }
    h->nbVal = nbVal;
    h->delay = delay;
    return DAO_SUCCESS;
}

void daoToolsPolFree(daoToolsPolHistory* h) {
    free(h->command);
    h->command = NULL;
}

int daoToolsPseudoOpenLoop(daoToolsPolHistory* h, const float* residual, const float* command, float* pol) {
    int ring = h->delay + 1;
    memcpy(h->command + (h->frames % ring) * h->nbVal, command, h->nbVal * sizeof(float));
    h->frames++;
    if (h->frames <= h->delay) {
        return 0;
    }
    // command(t - delay): the slot after the one just written
    const float* applied = h->command + (h->frames % ring) * h->nbVal;
    int pp;
    for (pp = 0; pp < h->nbVal; pp++) {
        pol[pp] = residual[pp] - applied[pp];
    }
    return 1;
}

/* The replay of one mode: polMode[nbFrames] contiguous, ring[delay+1] scratch.
 * command is the opposite of daoToolsLeakyModalIntegrator's output (the turbulence's sign). */
static double modalGainReplay(const float* polMode, int nbFrames, int delay, double leak, double gain,
                              int skip, double* ring) {
    int ringLen = delay + 1;
    int t;
    double cost = 0.0;
    memset(ring, 0, ringLen * sizeof(double));
    for (t = 0; t < nbFrames; t++) {
        double residual = polMode[t] - ring[t % ringLen];
        double next = leak * ring[(t + delay - 1) % ringLen] + gain * residual;
        if (!(fabs(next) < 1e30)) {    // diverged (or NaN in pol)
            return INFINITY;
        }
        ring[(t + delay) % ringLen] = next;
        if (t >= skip) {
            cost += residual * residual;
        }
    }
    return cost / (nbFrames - skip);
}

/* Copy mode m of pol (frame after frame) into polMode, contiguous. */
static void modalGainColumn(const float* pol, int nbModes, int nbFrames, int m, float* polMode) {
    int t;
    for (t = 0; t < nbFrames; t++) {
        polMode[t] = pol[(long)t * nbModes + m];
    }
}

int_fast8_t daoToolsModalGainCost(const float* pol, int nbModes, int nbFrames, int delay,
                                  const float* leak, const float* gain, int skip, double* cost) {
    if (delay < 1 || nbFrames < 3) {
        return DAO_ERROR;
    }
    if (skip > nbFrames / 3) {
        skip = nbFrames / 3;
    }
    float* polMode = malloc(nbFrames * sizeof(float));
    double* ring = malloc((delay + 1) * sizeof(double));
    if (polMode == NULL || ring == NULL) {
        free(polMode);
        free(ring);
        return DAO_ERROR;
    }
    int m;
    for (m = 0; m < nbModes; m++) {
        modalGainColumn(pol, nbModes, nbFrames, m, polMode);
        cost[m] = modalGainReplay(polMode, nbFrames, delay, leak ? leak[m] : 1.0, gain[m], skip, ring);
    }
    free(polMode);
    free(ring);
    return DAO_SUCCESS;
}

int_fast8_t daoToolsModalGainFit(const float* pol, int nbModes, int nbFrames, int delay,
                                 const float* leak, const float* gains, int nbGains,
                                 int skip, float* bestGain, double* bestCost) {
    if (delay < 1 || nbFrames < 3 || nbGains < 1) {
        return DAO_ERROR;
    }
    if (skip > nbFrames / 3) {
        skip = nbFrames / 3;
    }
    float* polMode = malloc(nbFrames * sizeof(float));
    double* ring = malloc((delay + 1) * sizeof(double));
    if (polMode == NULL || ring == NULL) {
        free(polMode);
        free(ring);
        return DAO_ERROR;
    }
    int m, g;
    for (m = 0; m < nbModes; m++) {
        modalGainColumn(pol, nbModes, nbFrames, m, polMode);
        double best = INFINITY;
        for (g = 0; g < nbGains; g++) {
            double c = modalGainReplay(polMode, nbFrames, delay, leak ? leak[m] : 1.0, gains[g], skip, ring);
            if (c < best) {
                best = c;
                bestGain[m] = gains[g];
            }
        }
        if (bestCost != NULL) {
            bestCost[m] = best;
        }
    }
    free(polMode);
    free(ring);
    return DAO_SUCCESS;
}

/**
 * @brief Compute spot centroids using center-of-mass with thresholding.
 *
 * This function computes relative centroids for multiple subapertures
 * in a square image. For each subaperture, a square box centered on the
 * reference position is extracted and a center-of-mass is computed
 * after discarding pixels below a fixed threshold.
 *
 * Reference positions and output centroids use a Structure-of-Arrays
 * (SoA) layout for improved cache locality and easier interoperability
 * with vectorized and GPU-based pipelines.
 *
 * ### Reference layout (SoA)
 * The reference array @p ref must contain `2 * nSuba` elements arranged as:
 *
 * - `ref[0 .. nSuba-1]`         : Reference X positions
 * - `ref[nSuba .. 2*nSuba-1]`   : Reference Y positions
 *
 * ### Output layout (SoA)
 * The output array @p cent must contain at least `3 * nSuba` elements:
 *
 * - `cent[0 .. nSuba-1]`           : X centroids (cx), relative to ref X
 * - `cent[nSuba .. 2*nSuba-1]`     : Y centroids (cy), relative to ref Y
 * - `cent[2*nSuba .. 3*nSuba-1]`   : Flux = sum of the raw pixels of the subaperture
 *                                    (no threshold): the light in it
 *
 * ### Notes
 * - Pixel coordinates are treated as integer indices.
 * - Subaperture bounds are closed intervals `[x1..x2]` and `[y1..y2]`.
 * - No light (no pixel above @p threshold), or a flux below @p minFlux: the
 *   centroid is `(0, 0)` -- no information, rather than noise.
 * - No bounds checking is performed on image edges.
 *
 * @param[in]  image      Pointer to the input image (row-major, float)
 * @param[in]  imageSize  Width and height of the square image (pixels)
 * @param[in]  ref        Reference positions in SoA layout (size `2*nSuba`)
 * @param[in]  boxSize    Size of the square subaperture (pixels)
 * @param[in]  nSuba      Number of subapertures
 * @param[in]  threshold  Absolute pixel intensity threshold
 * @param[in]  minFlux    Minimum flux of a subaperture (sum of its raw pixels) to
 *                        compute its centroid; below it, `(0, 0)`. <= 0: no minimum
 * @param[out] cent       Output centroid array (size >= `3*nSuba`)
 *
 * @return DAO_SUCCESS on success
 */
/* One subaperture of daoCentroidSpots (the same computation, in the same order) */
static inline void daoCentroidSpot(const float *image, int imageSize, const float *ref, int boxSize, int nSuba,
                                   float threshold, float minFlux, float *cent, int s)
{
    const float rx = ref[s];
    const float ry = ref[nSuba + s];
    float xNumerator = 0.0f;
    float yNumerator = 0.0f;
    float denominator = 0.0f;
    float flux = 0.0f;
    float pixel;
    int x, y;

    /* Compute subaperture bounds around reference position */
    int x1 = (unsigned int)roundf(rx) - boxSize / 2;
    int x2 = (unsigned int)roundf(rx) + boxSize / 2;
    int y1 = (unsigned int)roundf(ry) - boxSize / 2;
    int y2 = (unsigned int)roundf(ry) + boxSize / 2;

    /* Accumulate pixel intensities and first moments */
    for (x = x1; x <= x2; x++) {
        for (y = y1; y <= y2; y++) {
            pixel = (float)image[y * imageSize + x];
            flux += pixel;

            /* Apply absolute threshold */
            if (pixel < threshold) {
                pixel = 0.0f;
            }

            denominator += pixel;
            xNumerator += pixel * (float)x;
            yNumerator += pixel * (float)y;
        }
    }

    /* Relative centroid, if the subaperture has light enough */
    if (denominator != 0.0f && !(minFlux > 0.0f && flux < minFlux)) {
        cent[s] = xNumerator / denominator - rx;
        cent[nSuba + s] = yNumerator / denominator - ry;
    }
    else {
        cent[s] = 0.0f;
        cent[nSuba + s] = 0.0f;
    }

    /* Store flux */
    cent[2 * nSuba + s] = flux;
}

int_fast8_t daoCentroidSpots(float* image,
    int imageSize,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent) {
    daoTrace("\n");

    /* Iterate over all subapertures */
    for (int s = 0; s < nSuba; ++s) {
        daoCentroidSpot(image, imageSize, ref, boxSize, nSuba, threshold, minFlux, cent, s);
    }

    return DAO_SUCCESS;
}

/**
 * @brief daoCentroidSpots for the subapertures of list only (n of them): the others
 * are left as they are. To compute a frame in parts (daoToolsPartSubaPlan).
 */
int_fast8_t daoCentroidSpotsList(const float *image, int imageSize, const float *ref, int boxSize, int nSuba,
                                 float threshold, float minFlux, float *cent, const int *list, int n)
{
    for (int i = 0; i < n; i++) {
        daoCentroidSpot(image, imageSize, ref, boxSize, nSuba, threshold, minFlux, cent, list[i]);
    }
    return DAO_SUCCESS;
}

/* ----------------------------------------------------------------------
 * Subapertures computed in parts (see daoTools.h)
 * ---------------------------------------------------------------------- */

/* The packet of element i (the last one starting at or before it) */
static uint32_t daoToolsPartOf(IMAGE *in, uint32_t count, uint64_t i)
{
    uint32_t lo = 0, hi = count;      /* partStart[lo] <= i < partStart[hi] */
    while (hi - lo > 1)
    {
        uint32_t mid = (lo + hi) / 2;
        if (in->md[0].partStart[mid] <= i)
            lo = mid;
        else
            hi = mid;
    }
    while (lo + 1 < count && in->md[0].partStart[lo + 1] == in->md[0].partStart[lo] && in->md[0].partStart[lo] <= i)
        lo++;                          /* skip empty ids */
    return lo;
}

int daoToolsPartSubaPlanInit(daoToolsPartSubaPlan *p, IMAGE *in, const uint64_t *lastPixel, int nSuba,
                             int nComp)
{
    uint32_t count = in->md[0].partCount;
    int s, g, k;

    memset(p, 0, sizeof(*p));
    if (count == 0 || nSuba <= 0 || nComp <= 0)
    {
        return DAO_NOTREADY;
    }
    p->nSuba = nSuba;
    p->nComp = nComp;
    p->nIn = count;
    uint32_t *ready = malloc(sizeof(uint32_t) * nSuba);
    for (s = 0; s < nSuba; s++)
    {
        ready[s] = lastPixel[s] >= in->md[0].partStart[count] ? count - 1 : daoToolsPartOf(in, count, lastPixel[s]);
    }

    /* subapertures by input packet */
    p->subaStart = calloc(count + 1, sizeof(uint32_t));
    p->suba = malloc(sizeof(int) * nSuba);
    for (s = 0; s < nSuba; s++)
        p->subaStart[ready[s] + 1]++;
    for (k = 0; k < (int)count; k++)
        p->subaStart[k + 1] += p->subaStart[k];
    uint32_t *fill = malloc(sizeof(uint32_t) * count);
    memcpy(fill, p->subaStart, sizeof(uint32_t) * count);
    for (s = 0; s < nSuba; s++)
        p->suba[fill[ready[s]]++] = s;

    /* output groups: runs of subapertures (in index order) ready with the same packet;
       nComp output packets per group, so at most DAO_PART_MAX / nComp groups: fixed
       size groups beyond, each announced with its last subaperture */
    int maxGroups = DAO_PART_MAX / nComp;
    int runs = 1;
    for (s = 1; s < nSuba; s++)
        runs += ready[s] != ready[s - 1];
    p->groupFirst = malloc(sizeof(int) * ((runs < maxGroups ? runs : maxGroups) + 1));
    p->nGroups = 0;
    if (runs <= maxGroups)
    {
        for (s = 0; s < nSuba; s++)
            if (s == 0 || ready[s] != ready[s - 1])
                p->groupFirst[p->nGroups++] = s;
    }
    else
    {
        int size = (nSuba + maxGroups - 1) / maxGroups;
        for (s = 0; s < nSuba; s += size)
            p->groupFirst[p->nGroups++] = s;
    }
    p->groupFirst[p->nGroups] = nSuba;

    /* groups by the input packet that completes them (their last ready one) */
    uint32_t *gReady = malloc(sizeof(uint32_t) * p->nGroups);
    for (g = 0; g < p->nGroups; g++)
    {
        gReady[g] = 0;
        for (s = p->groupFirst[g]; s < p->groupFirst[g + 1]; s++)
            if (ready[s] > gReady[g])
                gReady[g] = ready[s];
    }
    p->groupStart = calloc(count + 1, sizeof(uint32_t));
    p->group = malloc(sizeof(int) * p->nGroups);
    for (g = 0; g < p->nGroups; g++)
        p->groupStart[gReady[g] + 1]++;
    for (k = 0; k < (int)count; k++)
        p->groupStart[k + 1] += p->groupStart[k];
    memcpy(fill, p->groupStart, sizeof(uint32_t) * count);
    for (g = 0; g < p->nGroups; g++)
        p->group[fill[gReady[g]]++] = g;

    free(gReady);
    free(fill);
    free(ready);
    return DAO_SUCCESS;
}

void daoToolsPartSubaPlanFree(daoToolsPartSubaPlan *p)
{
    free(p->subaStart);
    free(p->suba);
    free(p->groupFirst);
    free(p->groupStart);
    free(p->group);
    memset(p, 0, sizeof(*p));
}

int daoToolsPartSubaLayout(const daoToolsPartSubaPlan *p, IMAGE *out)
{
    uint32_t n = (uint32_t)(p->nGroups * p->nComp);
    uint32_t *start = malloc(sizeof(uint32_t) * (n + 1));
    int g, c;

    /* packet c * nGroups + g: component c of group g, [c * nSuba + first, c * nSuba + last) */
    for (c = 0; c < p->nComp; c++)
        for (g = 0; g < p->nGroups; g++)
            start[c * p->nGroups + g] = (uint32_t)(c * p->nSuba + p->groupFirst[g]);
    start[n] = (uint32_t)(p->nComp * p->nSuba);
    int r = daoShmSetPartLayout(out, start, n);
    free(start);
    return r;
}

void daoToolsPartSubaAnnounce(const daoToolsPartSubaPlan *p, IMAGE *out, uint32_t inPacket, uint64_t frame)
{
    for (uint32_t i = p->groupStart[inPacket]; i < p->groupStart[inPacket + 1]; i++)
        for (int c = 0; c < p->nComp; c++)
            daoShmAnnouncePart(out, (uint16_t)(c * p->nGroups + p->group[i]), frame);
}

/**
 * @brief Compute centroids relative to reference positions using a *relative* threshold.
 *
 * For each subaperture, this function:
 * 1) extracts a square box centered on the reference position,
 * 2) finds the local maximum within that box,
 * 3) builds a relative threshold = (threshold * localMax),
 * 4) subtracts that threshold from pixels above it (zeros pixels below),
 * 5) computes a center-of-mass from the thresholded pixels,
 * 6) returns centroid values *relative* to the reference positions.
 *
 * Both reference positions and outputs use Structure-of-Arrays (SoA) layout.
 *
 * ### Reference layout (SoA)
 * The reference array @p ref must contain `2 * nSuba` elements arranged as:
 * - `ref[0 .. nSuba-1]`         : Reference X positions
 * - `ref[nSuba .. 2*nSuba-1]`   : Reference Y positions
 *
 * ### Output layout (SoA)
 * The output array @p cent must contain at least `4 * nSuba` elements arranged as:
 * - `cent[0 .. nSuba-1]`           : X centroids (cx), relative to ref X
 * - `cent[nSuba .. 2*nSuba-1]`     : Y centroids (cy), relative to ref Y
 * - `cent[2*nSuba .. 3*nSuba-1]`   : Flux = sum of raw pixels (no threshold)
 * - `cent[3*nSuba .. 4*nSuba-1]`   : Weight = sum of thresholded pixels (after subtraction)
 *
 * ### Notes
 * - Subaperture bounds are closed intervals `[x1..x2]` and `[y1..y2]`.
 * - If the thresholded weight is zero, or the flux is below @p minFlux, the
 *   centroid is set to `(0, 0)` -- no information, rather than noise. The
 *   threshold is relative to the subaperture's own maximum, so on a dark
 *   subaperture the noise itself passes it: @p minFlux is what rejects it.
 * - No bounds checking is performed on image edges.
 *
 * @param[in]  image      Pointer to the input image (row-major, float)
 * @param[in]  imageSize  Width and height of the square image (pixels)
 * @param[in]  ref        Reference positions in SoA layout (size `2*nSuba`)
 * @param[in]  boxSize    Size of the square subaperture (pixels)
 * @param[in]  nSuba      Number of subapertures
 * @param[in]  threshold  Relative threshold factor in [0..1] typically (multiplied by local max)
 * @param[in]  minFlux    Minimum flux of a subaperture (sum of its raw pixels) to
 *                        compute its centroid; below it, `(0, 0)`. <= 0: no minimum
 * @param[out] cent       Output array (size >= `4*nSuba`, layout described above)
 *
 * @return DAO_SUCCESS on success
 */
DAO_STRICT_FP_BEGIN
static int_fast8_t daoCentroidSpotsRelative_impl(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list_, int nList_)
{
    daoTrace("\n");
    (void)imageSizeY; /* kept for signature symmetry with the other centroiders; box rows never cross imageSizeY */
    int x, y, x1, x2, y1, y2;
    float localMax = 0.0f;
    float relativeThreshold = 0.0f;

    float xNumerator, yNumerator, denominator, pixel, flux, weight;

    /* Reference arrays (SoA layout) */
    float* refX = ref;
    float* refY = ref + nSuba;

    /* Output arrays (SoA layout) */
    float* cxOut = cent;
    float* cyOut = cent + nSuba;
    float* fluxOut = cent + 2 * nSuba;
    float* wOut = cent + 3 * nSuba;

    for (int i_ = 0; i_ < (list_ ? nList_ : nSuba); ++i_) {
        const int s = list_ ? list_[i_] : i_;
        const float rx = refX[s];
        const float ry = refY[s];

        /* Reset accumulators */
        xNumerator = 0.0f;
        yNumerator = 0.0f;
        denominator = 0.0f;
        flux = 0.0f;
        weight = 0.0f;
        localMax = 0.0f;

        /* Compute subaperture bounds around reference position */
        x1 = (unsigned int)roundf(rx) - boxSize / 2;
        x2 = (unsigned int)roundf(rx) + boxSize / 2;
        y1 = (unsigned int)roundf(ry) - boxSize / 2;
        y2 = (unsigned int)roundf(ry) + boxSize / 2;

        /* Compute local max in the subaperture (raw pixels) */
        for (x = x1; x <= x2; x++) {
            for (y = y1; y <= y2; y++) {
                pixel = (float)image[y * imageSizeX + x];
                if (pixel > localMax) {
                    localMax = pixel;
                }
            }
        }

        /* Relative threshold derived from the local maximum */
        relativeThreshold = threshold * localMax;

        /* Accumulate moments from thresholded/subtracted pixels */
        for (x = x1; x <= x2; x++) {
            for (y = y1; y <= y2; y++) {
                pixel = (float)image[y * imageSizeX + x];

                /* Raw flux always accumulates original pixel */
                flux += pixel;

                /* Apply relative threshold with subtraction */
                if (pixel < relativeThreshold) {
                    pixel = 0.0f;
                }
                else {
                    pixel = pixel - relativeThreshold;
                }

                /* Weight/denominator accumulates thresholded pixels */
                weight += pixel;
                denominator += pixel;

                /* First moments */
                xNumerator += pixel * (float)x;
                yNumerator += pixel * (float)y;
            }
        }

        /* Relative centroid, if the subaperture has light enough */
        if (denominator != 0.0f && !(minFlux > 0.0f && flux < minFlux)) {
            cxOut[s] = xNumerator / denominator - rx;
            cyOut[s] = yNumerator / denominator - ry;
        }
        else {
            cxOut[s] = 0.0f;
            cyOut[s] = 0.0f;
        }

        /* Store diagnostics */
        fluxOut[s] = flux;
        wOut[s] = weight;
    }

    return DAO_SUCCESS;
}

int_fast8_t daoCentroidSpotsRelative(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent)
{
    return daoCentroidSpotsRelative_impl(image, imageSizeX, imageSizeY, ref, boxSize, nSuba, threshold, minFlux, cent, NULL, 0);
}

/* daoCentroidSpotsRelative for the subapertures of list only (n of them): the others are left as they are */
int_fast8_t daoCentroidSpotsRelativeList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n)
{
    return daoCentroidSpotsRelative_impl(image, imageSizeX, imageSizeY, ref, boxSize, nSuba, threshold, minFlux, cent, list, n);
}


/**
 * @brief daoCentroidSpotsRelative, faster: same arguments, same outputs, bit for bit.
 *
 * Computes exactly what daoCentroidSpotsRelative computes (same box
 * round(ref) +- boxSize/2, local maximum, relative threshold, moments, minimum
 * flux, outputs and SoA layouts: see it), with the same floating-point
 * operations in the same order for each subaperture (x outer, y inner), so the
 * results are identical to the last bit -- as long as the compiler keeps that
 * order in both functions: both are compiled in a DAO_STRICT_FP region (no
 * reassociation, no reciprocal, no fused multiply-add), whatever the flags of
 * the library (-Ofast), on amd64 and arm64 alike.
 *
 * Faster because it processes DAO_CENTROID_LANES subapertures at a time (8 with
 * AVX, else 4: one vector register): their
 * boxes are copied once into a small tile laid out [pixel][lane], then both
 * passes (local max, moments) run on contiguous lanes, independent of each
 * other, that the compiler vectorises (SSE / AVX / AVX-512 on amd64, NEON / SVE
 * on arm64). Plain portable C, no intrinsics: correct on any CPU, vectorised or
 * not. Boxes larger than DAO_CENTROID_MAX_BOX px use daoCentroidSpotsRelative.
 */
/* lanes = one vector register of floats: 8 with AVX (amd64), 4 otherwise (SSE, arm64 NEON) */
#if defined(__AVX__)
#define DAO_CENTROID_LANES 8
#else
#define DAO_CENTROID_LANES 4
#endif
#define DAO_CENTROID_MAX_BOX 32
static int_fast8_t daoCentroidSpotsRelativeFast_impl(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list_, int nList_)
{
    daoTrace("\n");
    enum { NL = DAO_CENTROID_LANES };
    const int span = 2 * (boxSize / 2);   /* x2 - x1, as daoCentroidSpotsRelative: box of span + 1 px */
    const int w = span + 1;
    if (w > DAO_CENTROID_MAX_BOX)
        return list_ ? daoCentroidSpotsRelativeList(image, imageSizeX, imageSizeY, ref, boxSize, nSuba, threshold,
                                                    minFlux, cent, list_, nList_)
                     : daoCentroidSpotsRelative(image, imageSizeX, imageSizeY, ref, boxSize, nSuba, threshold, minFlux, cent);

    const float* refX = ref;
    const float* refY = ref + nSuba;
    float* cxOut = cent;
    float* cyOut = cent + nSuba;
    float* fluxOut = cent + 2 * nSuba;
    float* wOut = cent + 3 * nSuba;

    /* the boxes of one group, [x offset][y offset][lane] (x outer, y inner: the order of the sums) */
    float tile[DAO_CENTROID_MAX_BOX * DAO_CENTROID_MAX_BOX][NL] __attribute__((aligned(64)));

    /* the subapertures to compute: list_, or all of them; a lane computes one, alone */
    const int total = list_ ? nList_ : nSuba;
#define SIDX(i_) (list_ ? list_[(i_)] : (i_))
    for (int s0 = 0; s0 < total; s0 += NL) {
        const int nl = (total - s0 < NL) ? total - s0 : NL;
        float rx[NL], ry[NL], localMax[NL], relativeThreshold[NL], xf[NL], yf[NL];
        float xNumerator[NL], yNumerator[NL], denominator[NL], flux[NL];
        int x1[NL], y1[NL];

        /* Lanes past the last subaperture repeat the last one (valid memory,
         * results not stored). Bounds computed as in daoCentroidSpotsRelative. */
        for (int l = 0; l < NL; l++) {
            const int s = SIDX(s0 + (l < nl ? l : nl - 1));
            rx[l] = refX[s];
            ry[l] = refY[s];
            x1[l] = (unsigned int)roundf(rx[l]) - boxSize / 2;
            y1[l] = (unsigned int)roundf(ry[l]) - boxSize / 2;
        }
        for (int dx = 0; dx < w; dx++)
            for (int dy = 0; dy < w; dy++)
                for (int l = 0; l < NL; l++)
                    tile[dx * w + dy][l] = image[(y1[l] + dy) * imageSizeX + x1[l] + dx];

#if defined(__GNUC__)
        /* GCC / clang vector extensions (portable C, not intrinsics): AVX on
         * amd64, NEON on arm64, scalar elsewhere. Element-wise IEEE operations
         * only, nothing across lanes: each lane does exactly the sequence below. */
        typedef float vlf __attribute__((vector_size(4 * DAO_CENTROID_LANES)));
        typedef int   vli __attribute__((vector_size(4 * DAO_CENTROID_LANES)));
        vlf lm = { 0 };
        for (int k = 0; k < w * w; k++) {
            vlf px;
            memcpy(&px, tile[k], sizeof(px));
            vli gt = px > lm;                                   /* max: pixel > localMax ? pixel : localMax */
            lm = (vlf)(((vli)px & gt) | ((vli)lm & ~gt));
        }
        const vlf thr = threshold * lm;
        vlf vflux = { 0 }, vden = { 0 }, vxn = { 0 }, vyn = { 0 };
        vli vx1, vy1;
        memcpy(&vx1, x1, sizeof(vx1));
        memcpy(&vy1, y1, sizeof(vy1));
        for (int dx = 0; dx < w; dx++) {
            const vlf vxf = __builtin_convertvector(vx1 + dx, vlf);
            for (int dy = 0; dy < w; dy++) {
                const vlf vyf = __builtin_convertvector(vy1 + dy, vlf);
                vlf px;
                memcpy(&px, tile[dx * w + dy], sizeof(px));
                vflux += px;
                vli below = px < thr;                           /* pixel < thr ? 0 : pixel - thr */
                vlf pt = (vlf)((vli)(px - thr) & ~below);
                vden += pt;
                vxn += pt * vxf;
                vyn += pt * vyf;
            }
        }
        memcpy(flux, &vflux, sizeof(vflux));
        memcpy(denominator, &vden, sizeof(vden));
        memcpy(xNumerator, &vxn, sizeof(vxn));
        memcpy(yNumerator, &vyn, sizeof(vyn));
        (void)localMax; (void)relativeThreshold; (void)xf; (void)yf;
#else
        /* Local max of the raw pixels (the order does not matter for a max) */
        for (int l = 0; l < NL; l++)
            localMax[l] = 0.0f;
        for (int k = 0; k < w * w; k++)
            for (int l = 0; l < NL; l++)
                localMax[l] = (tile[k][l] > localMax[l]) ? tile[k][l] : localMax[l];

        for (int l = 0; l < NL; l++) {
            relativeThreshold[l] = threshold * localMax[l];
            xNumerator[l] = 0.0f;
            yNumerator[l] = 0.0f;
            denominator[l] = 0.0f;
            flux[l] = 0.0f;
        }

        /* Moments: for each lane, the operations of daoCentroidSpotsRelative in
         * its order (x outer, y inner). Its weight and denominator are the same
         * sum of the same values: one accumulator here, stored in both. */
        for (int dx = 0; dx < w; dx++) {
            for (int l = 0; l < NL; l++)
                xf[l] = (float)(x1[l] + dx);
            for (int dy = 0; dy < w; dy++) {
                const float* pix = tile[dx * w + dy];
                for (int l = 0; l < NL; l++) {
                    yf[l] = (float)(y1[l] + dy);
                    float pixel = pix[l];
                    flux[l] += pixel;
                    pixel = (pixel < relativeThreshold[l]) ? 0.0f : pixel - relativeThreshold[l];
                    denominator[l] += pixel;
                    xNumerator[l] += pixel * xf[l];
                    yNumerator[l] += pixel * yf[l];
                }
            }
        }
#endif

        for (int l = 0; l < nl; l++) {
            const int s = SIDX(s0 + l);
            if (denominator[l] != 0.0f && !(minFlux > 0.0f && flux[l] < minFlux)) {
                cxOut[s] = xNumerator[l] / denominator[l] - rx[l];
                cyOut[s] = yNumerator[l] / denominator[l] - ry[l];
            }
            else {
                cxOut[s] = 0.0f;
                cyOut[s] = 0.0f;
            }
            fluxOut[s] = flux[l];
            wOut[s] = denominator[l];
        }
    }

#undef SIDX
    return DAO_SUCCESS;
}

int_fast8_t daoCentroidSpotsRelativeFast(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent)
{
    return daoCentroidSpotsRelativeFast_impl(image, imageSizeX, imageSizeY, ref, boxSize, nSuba, threshold, minFlux, cent, NULL, 0);
}

/* daoCentroidSpotsRelativeFast for the subapertures of list only (n of them): the others are left as they are */
int_fast8_t daoCentroidSpotsRelativeFastList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n)
{
    return daoCentroidSpotsRelativeFast_impl(image, imageSizeX, imageSizeY, ref, boxSize, nSuba, threshold, minFlux, cent, list, n);
}

DAO_STRICT_FP_END

/**
 * @brief Compute centroids relative to reference positions using a *relative* threshold.
 *
 * For each subaperture, this function:
 * 1) extracts a square box centered on the reference position,
 * 2) finds the local maximum within that box,
 * 3) builds a relative threshold = (threshold * localMax),
 * 4) subtracts that threshold from pixels above it (zeros pixels below),
 * 5) computes a center-of-mass from the thresholded pixels,
 * 6) returns centroid values *relative* to the reference positions.
 *
 * Both reference positions and outputs use Structure-of-Arrays (SoA) layout.
 *
 * ### Reference layout (SoA)
 * The reference array @p ref must contain `2 * nSuba` elements arranged as:
 * - `ref[0 .. nSuba-1]`         : Reference X positions
 * - `ref[nSuba .. 2*nSuba-1]`   : Reference Y positions
 *
 * ### Output layout (SoA)
 * The output array @p cent must contain at least `4 * nSuba` elements arranged as:
 * - `cent[0 .. nSuba-1]`           : X centroids (cx), relative to ref X
 * - `cent[nSuba .. 2*nSuba-1]`     : Y centroids (cy), relative to ref Y
 * - `cent[2*nSuba .. 3*nSuba-1]`   : Flux = sum of raw pixels (no threshold)
 * - `cent[3*nSuba .. 4*nSuba-1]`   : Weight = sum of thresholded pixels (after subtraction)
 *
 * ### Notes
 * - Subaperture bounds are closed intervals `[x1..x2]` and `[y1..y2]`.
 * - If the thresholded weight is zero, or the flux is below @p minFlux, the
 *   centroid is set to `(0, 0)` -- no information, rather than noise. The
 *   threshold is relative to the subaperture's own maximum, so on a dark
 *   subaperture the noise itself passes it: @p minFlux is what rejects it.
 * - No bounds checking is performed on image edges.
 *
 * @param[in]  image      Pointer to the input image (row-major, float)
 * @param[in]  imageSize  Width and height of the square image (pixels)
 * @param[in]  ref        Reference positions in SoA layout (size `2*nSuba`)
 * @param[in]  boxSize    Size of the square subaperture (pixels)
 * @param[in]  nSuba      Number of subapertures
 * @param[in]  threshold  Relative threshold factor in [0..1] typically (multiplied by local max)
 * @param[in]  minFlux    Minimum flux of a subaperture (sum of its raw pixels) to
 *                        compute its centroid; below it, `(0, 0)`. <= 0: no minimum
 * @param[out] cent       Output array (size >= `4*nSuba`, layout described above)
 *
 * @return DAO_SUCCESS on success
 */
static int_fast8_t daoCentroidSpotsRelativeRef_impl(float* image,
    int imageSizeX,
    int imageSizeY,
    float* subApCentre,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list_, int nList_)
{
    daoTrace("\n");
    (void)imageSizeY; /* kept for signature symmetry with the other centroiders; box rows never cross imageSizeY */
    int x, y, x1, x2, y1, y2;
    float localMax = 0.0f;
    float relativeThreshold = 0.0f;

    float xNumerator, yNumerator, denominator, pixel, flux, weight;

    /* Reference arrays (SoA layout) */
    float* centreX = subApCentre;
    float* centreY = subApCentre + nSuba;

    float* refX = ref;
    float* refY = ref + nSuba;

    /* Output arrays (SoA layout) */
    float* cxOut = cent;
    float* cyOut = cent + nSuba;
    float* fluxOut = cent + 2 * nSuba;
    float* wOut = cent + 3 * nSuba;

    for (int i_ = 0; i_ < (list_ ? nList_ : nSuba); ++i_) {
        const int s = list_ ? list_[i_] : i_;
        const float cx = centreX[s];
        const float cy = centreY[s];

        /* Reset accumulators */
        xNumerator = 0.0f;
        yNumerator = 0.0f;
        denominator = 0.0f;
        flux = 0.0f;
        weight = 0.0f;
        localMax = 0.0f;

        /* Compute subaperture bounds around reference position */
        x1 = (unsigned int)roundf(cx) - boxSize / 2;
        x2 = (unsigned int)roundf(cx) + boxSize / 2;
        y1 = (unsigned int)roundf(cy) - boxSize / 2;
        y2 = (unsigned int)roundf(cy) + boxSize / 2;

        /* Compute local max in the subaperture (raw pixels) */
        for (x = x1; x <= x2; x++) {
            for (y = y1; y <= y2; y++) {
                pixel = (float)image[y * imageSizeX + x];
                if (pixel > localMax) {
                    localMax = pixel;
                }
            }
        }

        /* Relative threshold derived from the local maximum */
        relativeThreshold = threshold * localMax;

        /* Accumulate moments from thresholded/subtracted pixels */
        for (x = x1; x <= x2; x++) {
            for (y = y1; y <= y2; y++) {
                pixel = (float)image[y * imageSizeX + x];

                /* Raw flux always accumulates original pixel */
                flux += pixel;

                /* Apply relative threshold with subtraction */
                if (pixel < relativeThreshold) {
                    pixel = 0.0f;
                }
                else {
                    pixel = pixel - relativeThreshold;
                }

                /* Weight/denominator accumulates thresholded pixels */
                weight += pixel;
                denominator += pixel;

                /* First moments */
                xNumerator += pixel * (float)x;
                yNumerator += pixel * (float)y;
            }
        }

        /* Relative centroid, if the subaperture has light enough */
        if (denominator != 0.0f && !(minFlux > 0.0f && flux < minFlux)) {
            cxOut[s] = xNumerator / denominator - cx - refX[s];
            cyOut[s] = yNumerator / denominator - cy - refY[s];
        }
        else {
            cxOut[s] = 0.0f;
            cyOut[s] = 0.0f;
        }

        /* Store diagnostics */
        fluxOut[s] = flux;
        wOut[s] = weight;
    }

    return DAO_SUCCESS;
}

int_fast8_t daoCentroidSpotsRelativeRef(float* image,
    int imageSizeX,
    int imageSizeY,
    float* subApCentre,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent)
{
    return daoCentroidSpotsRelativeRef_impl(image, imageSizeX, imageSizeY, subApCentre, ref, boxSize, nSuba, threshold, minFlux, cent, NULL, 0);
}

/* daoCentroidSpotsRelativeRef for the subapertures of list only (n of them): the others are left as they are */
int_fast8_t daoCentroidSpotsRelativeRefList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* subApCentre,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n)
{
    return daoCentroidSpotsRelativeRef_impl(image, imageSizeX, imageSizeY, subApCentre, ref, boxSize, nSuba, threshold, minFlux, cent, list, n);
}


/* Coarse-search grid spacing used by daoCentroidSpotsCorrelation's
 * coarse-to-fine peak search (see below). Only used internally -- not part
 * of the function's calling contract, so it isn't in the header. */
#define DAO_CENTROID_CORR_COARSE_STRIDE 2

/* Cross-correlation sum of the boxSize x boxSize reference template against
 * the observed image at one integer shift (dx, dy) from (x0, y0). Pixels
 * below @p threshold are treated as zero in the observed image only. Shared
 * by the coarse pass, the fine pass, and the on-demand sub-pixel refinement
 * in daoCentroidSpotsCorrelation below. */
static float daoCentroidCorrSum(const float* image, int imageSizeX,
    int x0, int y0, int dx, int dy,
    const float* subRef, int boxSize, float threshold) {
    float sum = 0.0f;
    for (int i = 0; i < boxSize; ++i) {
        const float* imRow  = image + (size_t)(y0 + dy + i) * imageSizeX + (x0 + dx);
        const float* refRow = subRef + (size_t)i * boxSize;
        for (int j = 0; j < boxSize; ++j) {
            float pixel = imRow[j];
            if (pixel < threshold) {
                pixel = 0.0f;
            }
            sum += pixel * refRow[j];
        }
    }
    return sum;
}

/**
 * @brief Compute centroids relative to reference positions using image correlation.
 *
 * For each subaperture, this cross-correlates the observed spot image against
 * a pre-measured reference spot image, instead of computing a center of
 * gravity, and returns the sub-pixel shift that best aligns the two -- the
 * classic "correlation tracker" alternative to a COG. It is more robust to
 * spot asymmetry and partial vignetting than a COG, provided a representative
 * reference spot image is supplied (e.g. a synthetic Gaussian, or a spot
 * measured during calibration).
 *
 * For each subaperture, the `boxSize x boxSize` reference template is
 * cross-correlated against the observed image (pixels below @p threshold are
 * treated as zero in the observed image only; the reference template is used
 * as supplied, unmodified) to find the integer shift `(dx, dy)` in
 * `[-searchRange..searchRange]^2` with the highest correlation, using a
 * two-stage coarse-to-fine search rather than evaluating every shift:
 * 1) a coarse grid at `DAO_CENTROID_CORR_COARSE_STRIDE` spacing covers the
 *    full `[-searchRange..searchRange]^2` range to localise the peak region,
 * 2) a dense search over a window of that same stride around the coarse
 *    peak (clipped to `[-searchRange..searchRange]`) finds the true integer
 *    peak -- the stride-wide margin guarantees the true peak, if it lies
 *    within the search range at all, falls inside this dense window.
 * This covers the *full* `searchRange` at roughly `1/searchRange` of the
 * cost of a flat dense search, so (unlike shrinking `searchRange` itself) it
 * does not reduce the dynamic range the centroider can track.
 *
 * The integer peak is then refined to sub-pixel precision with an
 * independent 3-point parabolic fit along x and y; the up-to-4 neighbouring
 * correlation values it needs are (re)computed on demand rather than assumed
 * already known from the coarse/fine passes, so this refinement is correct
 * regardless of the search geometry above.
 *
 * The resulting `(dx, dy)` is returned relative to the reference position --
 * this is the WFS slope signal. The correlation itself is a plain
 * (non-normalized) cross-correlation, not NCC, so its peak value scales with
 * flux -- useful as a quality/flux diagnostic, not an absolute similarity
 * measure.
 *
 * If the best integer shift lands on the edge of the search range (+-
 * searchRange), the sub-pixel refinement is skipped for that axis and the
 * integer shift is returned as-is, since the parabolic fit would otherwise
 * extrapolate past the computed samples -- i.e. spot motion beyond
 * searchRange is still clamped, same as a flat dense search.
 *
 * Reference positions, the reference image stack, and outputs use a
 * Structure-of-Arrays (SoA) layout.
 *
 * ### Reference position layout (SoA)
 * The reference array @p ref must contain `2 * nSuba` elements arranged as:
 * - `ref[0 .. nSuba-1]`         : Reference X positions
 * - `ref[nSuba .. 2*nSuba-1]`   : Reference Y positions
 *
 * ### Reference image layout
 * @p refImage holds one `boxSize x boxSize` template per subaperture, stacked
 * row-wise: subaperture `s` occupies rows `[s*boxSize .. (s+1)*boxSize - 1]`,
 * all `boxSize` columns (row-major). Its size must be
 * `nSuba * boxSize * boxSize` elements.
 *
 * ### Output layout (SoA)
 * The output array @p cent must contain at least `3 * nSuba` elements:
 * - `cent[0 .. nSuba-1]`           : X centroids (cx), relative to ref X
 * - `cent[nSuba .. 2*nSuba-1]`     : Y centroids (cy), relative to ref Y
 * - `cent[2*nSuba .. 3*nSuba-1]`   : Flux = sum of the raw pixels of the subaperture
 *                                    window (no threshold): the light in it
 *
 * ### No light
 * - No light (no pixel above @p threshold overlaps the template: the
 *   correlation is 0 everywhere), or a flux below @p minFlux: the centroid is
 *   `(0, 0)`. Without this, a flat zero correlation picks the first shift
 *   searched, `(-searchRange, -searchRange)`: a large, constant false slope.
 * - A flux below @p minFlux also skips the search (no cost).
 * - The reference templates are assumed non-negative (spot images).
 *
 * ### Notes
 * - Subaperture bounds are closed intervals; no bounds checking is performed
 *   against the image edges, so `boxSize/2 + searchRange` pixels of margin
 *   are required around every reference position.
 * - @p searchRange must not exceed `DAO_CENTROID_CORR_MAX_SEARCH_RANGE`, a
 *   sanity bound on worst-case real-time compute cost (this function does
 *   not allocate, so it is not a buffer-sizing limit). It should also stay
 *   well below `boxSize/2`, since the parabolic refinement needs correlation
 *   samples on both sides of the peak.
 *
 * @param[in]  image       Pointer to the input image (row-major, float)
 * @param[in]  imageSizeX  Image width (pixels)
 * @param[in]  imageSizeY  Image height (pixels), unused (kept for API symmetry)
 * @param[in]  ref         Reference positions in SoA layout (size `2*nSuba`)
 * @param[in]  refImage    Per-subaperture reference templates (size `nSuba*boxSize*boxSize`)
 * @param[in]  boxSize     Size of the square subaperture / reference template (pixels)
 * @param[in]  nSuba       Number of subapertures
 * @param[in]  searchRange Integer pixel search half-range for the correlation peak
 * @param[in]  threshold   Absolute pixel intensity threshold applied to the observed image
 * @param[in]  minFlux     Minimum flux of a subaperture (sum of its raw pixels) to
 *                         compute its centroid; below it, `(0, 0)`. <= 0: no minimum
 * @param[out] cent        Output array (size >= `3*nSuba`, layout described above)
 *
 * @return DAO_SUCCESS on success, DAO_ERROR if searchRange is out of range
 */
static int_fast8_t daoCentroidSpotsCorrelation_impl(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    float* refImage,
    int boxSize,
    int nSuba,
    int searchRange,
    float threshold,
    float minFlux,
    float* cent, const int *list_, int nList_)
{
    daoTrace("\n");
    (void)imageSizeY; /* kept for signature symmetry with the other centroiders; box rows never cross imageSizeY */

    if (searchRange < 0 || searchRange > DAO_CENTROID_CORR_MAX_SEARCH_RANGE) {
        daoError("daoCentroidSpotsCorrelation: searchRange=%d out of range [0..%d]\n",
                 searchRange, DAO_CENTROID_CORR_MAX_SEARCH_RANGE);
        return DAO_ERROR;
    }

    const int coarseStride = DAO_CENTROID_CORR_COARSE_STRIDE;

    /* Reference position arrays (SoA layout) */
    float* refX = ref;
    float* refY = ref + nSuba;

    /* Output arrays (SoA layout) */
    float* cxOut   = cent;
    float* cyOut   = cent + nSuba;
    float* fluxOut = cent + 2 * nSuba;

    for (int i_ = 0; i_ < (list_ ? nList_ : nSuba); ++i_) {
        const int s = list_ ? list_[i_] : i_;
        const int x0 = (int)roundf(refX[s]) - boxSize / 2;
        const int y0 = (int)roundf(refY[s]) - boxSize / 2;
        const float* subRef = refImage + (size_t)s * boxSize * boxSize;

        /* The light in the subaperture: its raw pixels, at no shift */
        float flux = 0.0f;
        for (int i = 0; i < boxSize; ++i) {
            const float* imRow = image + (size_t)(y0 + i) * imageSizeX + x0;
            for (int j = 0; j < boxSize; ++j) {
                flux += imRow[j];
            }
        }
        fluxOut[s] = flux;
        if (minFlux > 0.0f && flux < minFlux) {
            cxOut[s] = 0.0f;                       /* too little light: no information */
            cyOut[s] = 0.0f;
            continue;
        }

        float peak = -INFINITY;
        int bestDx = 0, bestDy = 0;

        if (searchRange > coarseStride) {
            /* Stage 1: coarse grid over the full search range, to localise
             * the peak region without evaluating every integer shift. */
            for (int dy = -searchRange; dy <= searchRange; dy += coarseStride) {
                for (int dx = -searchRange; dx <= searchRange; dx += coarseStride) {
                    float sum = daoCentroidCorrSum(image, imageSizeX, x0, y0, dx, dy,
                                                    subRef, boxSize, threshold);
                    if (sum > peak) {
                        peak = sum;
                        bestDx = dx;
                        bestDy = dy;
                    }
                }
            }

            /* Stage 2: dense search around the coarse peak, over a window as
             * wide as the coarse spacing (clipped to searchRange) -- wide
             * enough to guarantee the true peak falls inside it. */
            int fy0 = bestDy - coarseStride; if (fy0 < -searchRange) fy0 = -searchRange;
            int fy1 = bestDy + coarseStride; if (fy1 >  searchRange) fy1 =  searchRange;
            int fx0 = bestDx - coarseStride; if (fx0 < -searchRange) fx0 = -searchRange;
            int fx1 = bestDx + coarseStride; if (fx1 >  searchRange) fx1 =  searchRange;
            for (int dy = fy0; dy <= fy1; ++dy) {
                for (int dx = fx0; dx <= fx1; ++dx) {
                    float sum = daoCentroidCorrSum(image, imageSizeX, x0, y0, dx, dy,
                                                    subRef, boxSize, threshold);
                    if (sum > peak) {
                        peak = sum;
                        bestDx = dx;
                        bestDy = dy;
                    }
                }
            }
        }
        else {
            /* Search range too small for coarse-to-fine to pay off: just
             * search it densely (same as before). */
            for (int dy = -searchRange; dy <= searchRange; ++dy) {
                for (int dx = -searchRange; dx <= searchRange; ++dx) {
                    float sum = daoCentroidCorrSum(image, imageSizeX, x0, y0, dx, dy,
                                                    subRef, boxSize, threshold);
                    if (sum > peak) {
                        peak = sum;
                        bestDx = dx;
                        bestDy = dy;
                    }
                }
            }
        }

        /* Sub-pixel refinement: independent 3-point parabolic fit along x and
         * y. Neighbour correlation values are recomputed on demand (up to 4
         * extra boxSize^2 evaluations) rather than assumed cached from the
         * search above, so this stays correct regardless of its geometry. */
        float subDx = 0.0f, subDy = 0.0f;
        if (bestDx > -searchRange && bestDx < searchRange) {
            float cL = daoCentroidCorrSum(image, imageSizeX, x0, y0, bestDx - 1, bestDy,
                                           subRef, boxSize, threshold);
            float cR = daoCentroidCorrSum(image, imageSizeX, x0, y0, bestDx + 1, bestDy,
                                           subRef, boxSize, threshold);
            float denom = cL - 2.0f * peak + cR;
            if (fabsf(denom) > 1e-12f) {
                subDx = 0.5f * (cL - cR) / denom;
            }
        }
        if (bestDy > -searchRange && bestDy < searchRange) {
            float cL = daoCentroidCorrSum(image, imageSizeX, x0, y0, bestDx, bestDy - 1,
                                           subRef, boxSize, threshold);
            float cR = daoCentroidCorrSum(image, imageSizeX, x0, y0, bestDx, bestDy + 1,
                                           subRef, boxSize, threshold);
            float denom = cL - 2.0f * peak + cR;
            if (fabsf(denom) > 1e-12f) {
                subDy = 0.5f * (cL - cR) / denom;
            }
        }

        if (peak <= 0.0f) {
            /* no light anywhere in the search: the correlation is flat (0),
             * its "peak" is only the first shift searched */
            cxOut[s] = 0.0f;
            cyOut[s] = 0.0f;
        }
        else {
            cxOut[s] = (float)bestDx + subDx;
            cyOut[s] = (float)bestDy + subDy;
        }
    }

    return DAO_SUCCESS;
}

int_fast8_t daoCentroidSpotsCorrelation(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    float* refImage,
    int boxSize,
    int nSuba,
    int searchRange,
    float threshold,
    float minFlux,
    float* cent)
{
    return daoCentroidSpotsCorrelation_impl(image, imageSizeX, imageSizeY, ref, refImage, boxSize, nSuba, searchRange, threshold, minFlux, cent, NULL, 0);
}

/* daoCentroidSpotsCorrelation for the subapertures of list only (n of them): the others are left as they are */
int_fast8_t daoCentroidSpotsCorrelationList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    float* refImage,
    int boxSize,
    int nSuba,
    int searchRange,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n)
{
    return daoCentroidSpotsCorrelation_impl(image, imageSizeX, imageSizeY, ref, refImage, boxSize, nSuba, searchRange, threshold, minFlux, cent, list, n);
}


/**
 * @brief Blend a centroid-aligned observed window into a persisted reference
 * template stack, with an exponential moving average (EMA).
 *
 * Intended to be called once per frame, strictly *after* this frame's
 * centroids have already been computed (by daoCentroidSpotsCorrelation or
 * daoCentroidSpotsCorrelationFFT) and published -- it is not on the
 * real-time critical path. @p refImageInOut is updated in place, so only
 * the *next* frame's centroiding sees the refreshed reference; this frame's
 * result is unaffected.
 *
 * This exists because a correlation centroider's accuracy degrades as the
 * observed spot drifts away from the reference template's shape (e.g.
 * seeing changes elongating/splitting a spot); periodically refreshing the
 * reference from live data tracks that drift instead of leaving it fixed at
 * whatever it was calibrated with. See Poyneer, "Scene-based Shack-Hartmann
 * wave-front sensing," Appl. Opt. 42(29), 5808 (2003) sec. 2D, for the
 * analogous tradeoff in a different context (scene content drift rather
 * than spot shape drift): a continuously-updated reference tracks change
 * but adds noise -- she reports 2-3x the variance of a fixed reference when
 * using a *single* new frame as the next reference outright. A slow EMA
 * (small alpha) is a middle ground: it tracks drift while averaging
 * measurement noise down, instead of injecting one full fresh frame's worth
 * of it every step.
 *
 * The observed window is extracted at the reference position shifted by the
 * *rounded* (whole-pixel) part of @p cent's cx/cy, so it stays registered
 * against the reference frame even while the loop is tracking a moving
 * spot; the residual sub-pixel remainder is not corrected (assumed to
 * average toward zero over many updates around a closed-loop null point).
 * That shift is clamped to +-boxSize/4 on each axis: an outlier or garbage
 * centroid (e.g. from an unstable loop, or an already-corrupted reference)
 * must not be allowed to walk the extraction window arbitrarily far from
 * the subaperture -- without this clamp, a single bad measurement can send
 * the window onto unrelated image content (background, a neighbouring
 * spot's wing, a hot pixel), which then becomes the new reference, which
 * then produces another bad measurement: a runaway feedback loop. Pixels
 * below @p threshold are treated as zero, same convention as the
 * centroiding functions -- but note that thresholding here compounds the
 * same way if @p threshold is nonzero: the reference feeds on its own
 * thresholded output every update, and a threshold that clips real signal
 * in the spot's wings will erode the template over successive updates.
 * Passing 0 (no threshold) is recommended unless there is a specific reason
 * not to.
 *
 * @param[in]     image          Same observed image passed to the centroiding call
 * @param[in]     imageSizeX     Image width (pixels)
 * @param[in]     imageSizeY     Image height (pixels), unused (kept for API symmetry)
 * @param[in]     ref            Subaperture reference positions (SoA, size `2*nSuba`)
 * @param[in]     cent           This frame's centroid output: cx/cy (the first
 *                                `2*nSuba` elements, SoA) and the flux (the third
 *                                `nSuba`, with @p minFlux)
 * @param[in]     boxSize        Size of the square subaperture / reference template (pixels)
 * @param[in]     nSuba          Number of subapertures
 * @param[in]     threshold      Absolute pixel intensity threshold applied to the observed window
 * @param[in]     alpha          EMA rate in (0, 1]; new = (1-alpha)*old + alpha*aligned_obs.
 *                                Larger tracks faster but is noisier. alpha <= 0 is a no-op.
 * @param[in]     minFlux        Subapertures whose flux (cent's third row) is below it
 *                                keep their reference: a dark subaperture must not fade
 *                                its template. <= 0: every subaperture is updated
 * @param[in,out] refImageInOut  Reference template stack updated in place (same
 *                                per-subaperture stacked layout as
 *                                daoCentroidSpotsCorrelation's refImage: size `nSuba*boxSize*boxSize`)
 */
void daoCentroidSpotsUpdateReference(const float* image, int imageSizeX, int imageSizeY,
    const float* ref, const float* cent, int boxSize, int nSuba,
    float threshold, float alpha, float minFlux, float* refImageInOut) {
    daoTrace("\n");
    (void)imageSizeY; /* kept for signature symmetry with the other centroiders; box rows never cross imageSizeY */
    if (alpha <= 0.0f) return;

    const float* refX = ref;
    const float* refY = ref + nSuba;
    const float* cxIn = cent;
    const float* cyIn = cent + nSuba;
    const float* fluxIn = cent + 2 * nSuba;
    const int maxShift = boxSize / 4;

    for (int s = 0; s < nSuba; ++s) {
        if (minFlux > 0.0f && fluxIn[s] < minFlux) continue;   /* too dark: keep the reference */
        int shiftX = (int)roundf(cxIn[s]);
        int shiftY = (int)roundf(cyIn[s]);
        if (shiftX >  maxShift) shiftX =  maxShift;
        if (shiftX < -maxShift) shiftX = -maxShift;
        if (shiftY >  maxShift) shiftY =  maxShift;
        if (shiftY < -maxShift) shiftY = -maxShift;
        const int x0 = (int)roundf(refX[s]) - boxSize / 2 + shiftX;
        const int y0 = (int)roundf(refY[s]) - boxSize / 2 + shiftY;
        float* subRef = refImageInOut + (size_t)s * boxSize * boxSize;

        for (int i = 0; i < boxSize; ++i) {
            const float* imRow = image + (size_t)(y0 + i) * imageSizeX + x0;
            float* refRow = subRef + (size_t)i * boxSize;
            for (int j = 0; j < boxSize; ++j) {
                float pixel = imRow[j];
                if (pixel < threshold) pixel = 0.0f;
                refRow[j] = (1.0f - alpha) * refRow[j] + alpha * pixel;
            }
        }
    }
}

/** @brief Double-precision counterpart of daoCentroidSpotsUpdateReference. */
void daoCentroidSpotsUpdateReferenceDouble(const double* image, int imageSizeX, int imageSizeY,
    const double* ref, const double* cent, int boxSize, int nSuba,
    double threshold, double alpha, double minFlux, double* refImageInOut) {
    daoTrace("\n");
    (void)imageSizeY; /* kept for signature symmetry with the other centroiders; box rows never cross imageSizeY */
    if (alpha <= 0.0) return;

    const double* refX = ref;
    const double* refY = ref + nSuba;
    const double* cxIn = cent;
    const double* cyIn = cent + nSuba;
    const double* fluxIn = cent + 2 * nSuba;
    const int maxShift = boxSize / 4;

    for (int s = 0; s < nSuba; ++s) {
        if (minFlux > 0.0 && fluxIn[s] < minFlux) continue;    /* too dark: keep the reference */
        int shiftX = (int)round(cxIn[s]);
        int shiftY = (int)round(cyIn[s]);
        if (shiftX >  maxShift) shiftX =  maxShift;
        if (shiftX < -maxShift) shiftX = -maxShift;
        if (shiftY >  maxShift) shiftY =  maxShift;
        if (shiftY < -maxShift) shiftY = -maxShift;
        const int x0 = (int)round(refX[s]) - boxSize / 2 + shiftX;
        const int y0 = (int)round(refY[s]) - boxSize / 2 + shiftY;
        double* subRef = refImageInOut + (size_t)s * boxSize * boxSize;

        for (int i = 0; i < boxSize; ++i) {
            const double* imRow = image + (size_t)(y0 + i) * imageSizeX + x0;
            double* refRow = subRef + (size_t)i * boxSize;
            for (int j = 0; j < boxSize; ++j) {
                double pixel = imRow[j];
                if (pixel < threshold) pixel = 0.0;
                refRow[j] = (1.0 - alpha) * refRow[j] + alpha * pixel;
            }
        }
    }
}

/**
 * @brief Compute pyramid WFS slopes on the CPU from quadrant samples.
 *
 * @param im Input image buffer.
 * @param slopes Output slopes vector.
 * @param slopesRef Reference slopes subtracted from the measurement.
 * @param wfsPixId Valid slope indices for each pupil sample.
 * @param wfsPixIdMap Image offsets used to fetch the quadrant pixels.
 * @param flux Total flux used for normalization.
 * @param nbPix Number of valid slope measurements.
 * @param imSize Linear image size.
 * @param pupSize Number of pupil samples to inspect.
 *
 * @return DAO_SUCCESS on success.
 */
void daoCentroidPwsDiff(const float *im, const int *pixId, const int *pixIdMap, int imSize, int pupSize,
                        const int *list, int n, float *d)
{
    const int total = list ? n : pupSize;
    for (int i = 0; i < total; i++) {
        const int id = list ? list[i] : i;
        if (pixId[id] == -1)
            continue;
        const float q1 = im[pixIdMap[id]];
        const float q2 = im[pixIdMap[id] + imSize];
        const float q3 = im[pixIdMap[id] + imSize * 2 * imSize];
        const float q4 = im[pixIdMap[id] + imSize * 2 * imSize + imSize];
        d[id] = q1 + q3 - q2 - q4;
        d[pupSize + id] = q1 + q2 - q3 - q4;
    }
}

void daoCentroidPwsSlopes(const float *d, const int *pixId, int pupSize, const float *flux, int nbPix,
                          const float *slopesRef, float *slopes)
{
    const float avg = *flux / (4 * nbPix);
    if (!(*flux > 0))
        return;                                     /* no light: the slopes are left as they are */
    for (int id = 0; id < pupSize; id++) {
        if (pixId[id] != -1) {
            slopes[pixId[id]] = d[id] / avg - slopesRef[pixId[id]];
            slopes[pixId[id] + nbPix] = d[pupSize + id] / avg - slopesRef[pixId[id] + nbPix];
        }
    }
}

int_fast8_t daoCentroidPws(float* im, float* slopes,
    float* slopesRef, int* wfsPixId, int* wfsPixIdMap,
    float* flux, int nbPix,
    int imSize, int pupSize) {
    daoTrace("\n");
    /* the two steps of the packet by packet version: the differences of the quadrants,
     * then the slopes from them (the same values, bit for bit) */
    static float *d = NULL;
    static int dSize = 0;
    if (2 * pupSize > dSize) {
        float *t = realloc(d, sizeof(float) * 2 * pupSize);
        if (!t)
            return DAO_ERROR;
        d = t;
        dSize = 2 * pupSize;
    }
    daoDebug("avg = %.3f\n", *flux / (4 * nbPix));
    if (*flux > 0)
        daoCentroidPwsDiff(im, wfsPixId, wfsPixIdMap, imSize, pupSize, NULL, 0, d);
    daoCentroidPwsSlopes(d, wfsPixId, pupSize, flux, nbPix, slopesRef, slopes);

    return DAO_SUCCESS;
}

/**
 * @brief Descrambles and processes an OCam2 image.
 *
 * This function takes a flattened 8-bit image array (img), converts it to
 * a 16-bit format, and then reorders its pixels according to a descrambler array.
 * The output is a descrambled 16-bit image.
 *
 * @param img A pointer to the flattened 8-bit image array.
 * @param imgRows The number of rows in the image.
 * @param imgCols The number of columns in the image.
 * @param img16 A pointer to a pre-allocated 2D array for intermediate 16-bit image data.
 * @param descrambler An array used for descrambling the image pixels.
 * @param descramblerSize The size of the descrambler array.
 * @param output A pointer to a pre-allocated array where the processed image data will be stored.
 */
void daoDescrambleOcam2Image(uint8_t img[], int imgRows, int imgCols, uint16_t* img16[],
    int descrambler[], int descramblerSize, uint16_t output[]) {
    int img16Cols = imgCols / 2;

    // Convert flattened img to 16-bit img16
    for (int i = 0; i < imgRows; i++) {
        for (int j = 0; j < imgCols; j += 2) \
        {
            // Combine two adjacent 8-bit values into one 16-bit value
            img16[i][j / 2] = (uint16_t)(img[i * imgCols + j + 1] << 8) + img[i * imgCols + j];
        }
    }

    // Use descrambler array to reorder the pixels in the output
    for (int i = 0; i < descramblerSize; i++) {
        int row = descrambler[i] / img16Cols;
        int col = descrambler[i] % img16Cols;
        output[i] = img16[row][col];
    }
}

/**
 * @brief Extract an image by applying mask
 *
 * @param inShm raw image
 * @param maskShm flat field assumes uint32
 * @param outShm output extracted image as vector
 * @return int_fast8_t
 */
int_fast8_t daoToolsShmExtract(IMAGE* inShm, IMAGE* maskShm, IMAGE* outShm) {
    daoTrace("\n");
    int k;
    int inSize = inShm[0].md[0].size[0] * inShm[0].md[0].size[1];
    outShm[0].md[0].cnt2 = inShm[0].md[0].cnt2;
    int cnt = 0;
    if (inShm[0].md[0].atype == _DATATYPE_UINT8) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.UI8[cnt] = inShm[0].array.UI8[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT8) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.SI8[cnt] = inShm[0].array.SI8[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT16) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.UI16[cnt] = inShm[0].array.UI16[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT16) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.SI16[cnt] = inShm[0].array.SI16[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT32) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.SI32[cnt] = inShm[0].array.SI32[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT32) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.UI32[cnt] = inShm[0].array.UI32[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_UINT64) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.UI64[cnt] = inShm[0].array.UI64[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_INT64) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.SI64[cnt] = inShm[0].array.SI64[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_FLOAT) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.F[cnt] = inShm[0].array.F[k];
                cnt++;
            }
        }
    }
    else if (inShm[0].md[0].atype == _DATATYPE_DOUBLE) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                outShm[0].array.D[cnt] = inShm[0].array.D[k];
                cnt++;
            }
        }
    }
    daoShmSetDataPartFinalize(&outShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Subtract and extract an image by applying mask, assume same type for A and B
 *
 * If normalize != 0, output image is normalized in place after extraction.
 *
 * @param inAShm image
 * @param inBShm image to subtract
 * @param maskShm extraction mask, assumes uint32
 * @param outShm output extracted image as vector
 * @param normalize normalize output image if non-zero
 * @return DAO_SUCCESS on success, DAO_ERROR on error
 */
int_fast8_t daoToolsShmSubstractExtractFinalize(IMAGE *inAShm,
                                        IMAGE *inBShm,
                                        IMAGE *maskShm,
                                        IMAGE *outShm,
                                        IMAGE *normShm,
                                        int normalize)
{
    daoTrace("\n");

    if (daoToolsShmSubstractExtract(inAShm, inBShm, maskShm, outShm, normShm, normalize) == DAO_ERROR)
    {
        return DAO_ERROR;
    }
    daoShmSetDataPartFinalize(&outShm[0]);

    return DAO_SUCCESS;
}
/**
 * @brief Subtract and extract an image by applying mask, assume same type for A and B
 *
 * If normalize != 0, output image is normalized in place after extraction.
 *
 * @param inAShm image
 * @param inBShm image to subtract
 * @param maskShm extraction mask, assumes uint32
 * @param outShm output extracted image as vector
 * @param normalize normalize output image if non-zero
 * @return DAO_SUCCESS on success, DAO_ERROR on error
 */
int_fast8_t daoToolsShmSubstractExtract(IMAGE *inAShm,
                                        IMAGE *inBShm,
                                        IMAGE *maskShm,
                                        IMAGE *outShm,
                                        IMAGE *normShm,
                                        int normalize)
{
    daoTrace("\n");

    int k;
    int cnt = 0;
    int inSize;

    if ((inAShm == NULL) || (inBShm == NULL) || (maskShm == NULL) || (outShm == NULL))
    {
        daoError("NULL input pointer\n");
        return DAO_ERROR;
    }

    if ((inAShm[0].md[0].size[0] != inBShm[0].md[0].size[0]) ||
        (inAShm[0].md[0].size[1] != inBShm[0].md[0].size[1]) ||
        (inAShm[0].md[0].size[0] != maskShm[0].md[0].size[0]) ||
        (inAShm[0].md[0].size[1] != maskShm[0].md[0].size[1]))
    {
        daoError("input image sizes do not match\n");
        return DAO_ERROR;
    }

    if (inAShm[0].md[0].atype != inBShm[0].md[0].atype)
    {
        daoError("input A/B datatype mismatch : %d != %d\n",
        inAShm[0].md[0].atype,
        inBShm[0].md[0].atype);
        return DAO_ERROR;
    }

    if (inAShm[0].md[0].atype != outShm[0].md[0].atype)
    {
        daoError("input/output datatype mismatch : %d != %d\n",
        inAShm[0].md[0].atype,
        outShm[0].md[0].atype);
        return DAO_ERROR;
    }

    if (maskShm[0].md[0].atype != _DATATYPE_UINT32)
    {
        daoError("mask datatype must be UINT32, got %d\n", maskShm[0].md[0].atype);
        return DAO_ERROR;
    }

    inSize = inAShm[0].md[0].size[0] * inAShm[0].md[0].size[1];

    outShm[0].md[0].cnt2 = inAShm[0].md[0].cnt2;

    if (daoToolsTypeSize(inAShm[0].md[0].atype) == 0 || inAShm[0].md[0].atype == _DATATYPE_COMPLEX_FLOAT
        || inAShm[0].md[0].atype == _DATATYPE_COMPLEX_DOUBLE)
    {
        daoError("unsupported datatype %d\n", inAShm[0].md[0].atype);
        return DAO_ERROR;
    }
    // the code of the packet by packet version (daoToolsSubstractExtractRange), on the
    // whole frame: both give the same values, bit for bit
    (void)k;
    cnt = (int)daoToolsSubstractExtractRange(inAShm[0].array.V, inBShm[0].array.V, inAShm[0].md[0].atype,
                                             maskShm[0].array.UI32, outShm[0].array.V, 0, (uint32_t)inSize,
                                             0, normalize, normShm ? normShm[0].array.V : NULL);
    (void)cnt;
    return DAO_SUCCESS;
}

/**
 * @brief Subtract and extract an image by applying mask, assume same type for A and B
 *
 * If normalize != 0, inA is divided by normAShm and inB is divided by normBShm
 * before subtracting, i.e. result = inA/normA - inB/normB.
 *
 * @param inAShm image
 * @param inBShm image to subtract
 * @param maskShm extraction mask, assumes uint32
 * @param outShm output extracted image as vector
 * @param normAShm norm applied to inA
 * @param normBShm norm applied to inB
 * @param normalize normalize output image if non-zero
 * @return DAO_SUCCESS on success, DAO_ERROR on error
 */
int_fast8_t daoToolsShmSubstractExtractDualNorm(IMAGE *inAShm,
                                        IMAGE *inBShm,
                                        IMAGE *maskShm,
                                        IMAGE *outShm,
                                        IMAGE *normAShm,
                                        IMAGE *normBShm,
                                        int normalize)
{
    daoTrace("\n");

    int k;
    int cnt = 0;
    int inSize;

    if ((inAShm == NULL) || (inBShm == NULL) || (maskShm == NULL) || (outShm == NULL))
    {
        daoError("NULL input pointer\n");
        return DAO_ERROR;
    }

    if ((inAShm[0].md[0].size[0] != inBShm[0].md[0].size[0]) ||
        (inAShm[0].md[0].size[1] != inBShm[0].md[0].size[1]) ||
        (inAShm[0].md[0].size[0] != maskShm[0].md[0].size[0]) ||
        (inAShm[0].md[0].size[1] != maskShm[0].md[0].size[1]))
    {
        daoError("input image sizes do not match\n");
        return DAO_ERROR;
    }

    if (inAShm[0].md[0].atype != inBShm[0].md[0].atype)
    {
        daoError("input A/B datatype mismatch : %d != %d\n",
        inAShm[0].md[0].atype,
        inBShm[0].md[0].atype);
        return DAO_ERROR;
    }

    if (inAShm[0].md[0].atype != outShm[0].md[0].atype)
    {
        daoError("input/output datatype mismatch : %d != %d\n",
        inAShm[0].md[0].atype,
        outShm[0].md[0].atype);
        return DAO_ERROR;
    }

    if (maskShm[0].md[0].atype != _DATATYPE_UINT32)
    {
        daoError("mask datatype must be UINT32, got %d\n", maskShm[0].md[0].atype);
        return DAO_ERROR;
    }

    inSize = inAShm[0].md[0].size[0] * inAShm[0].md[0].size[1];

    outShm[0].md[0].cnt2 = inAShm[0].md[0].cnt2;

    switch (inAShm[0].md[0].atype)
    {
        case _DATATYPE_UINT8:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.UI8[cnt] = inAShm[0].array.UI8[k] - inBShm[0].array.UI8[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_INT8:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI8[cnt] = inAShm[0].array.SI8[k] - inBShm[0].array.SI8[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_UINT16:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.UI16[cnt] = inAShm[0].array.UI16[k] - inBShm[0].array.UI16[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_INT16:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI16[cnt] = inAShm[0].array.SI16[k] - inBShm[0].array.SI16[k];
                    cnt++;
                }
            }
        break;

        case _DATATYPE_UINT32:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.UI32[cnt] = inAShm[0].array.UI32[k] - inBShm[0].array.UI32[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_INT32:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI32[cnt] = inAShm[0].array.SI32[k] - inBShm[0].array.SI32[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_UINT64:
            for (k = 0; k < inSize; k++)
                {
                    if (maskShm[0].array.UI32[k] == 1)
                    {
                        outShm[0].array.UI64[cnt] = inAShm[0].array.UI64[k] - inBShm[0].array.UI64[k];
                        cnt++;
                    }
            }
            break;

        case _DATATYPE_INT64:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI64[cnt] = inAShm[0].array.SI64[k] - inBShm[0].array.SI64[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_FLOAT:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                    {
                        if (normalize !=0)
                        {
                            outShm[0].array.F[cnt] = (inAShm[0].array.F[k] / normAShm[0].array.F[0]) - (inBShm[0].array.F[k] / normBShm[0].array.F[0]);
                        }
                        else
                        {
                            outShm[0].array.F[cnt] = inAShm[0].array.F[k] - inBShm[0].array.F[k];
                        }
                        cnt++;
                    }
                }
            break;

        case _DATATYPE_DOUBLE:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    if (normalize !=0)
                    {
                        outShm[0].array.D[cnt] = (inAShm[0].array.D[k] / normAShm[0].array.D[0]) - (inBShm[0].array.D[k] / normBShm[0].array.D[0]);
                    }
                    else
                    {
                        outShm[0].array.D[cnt] = inAShm[0].array.D[k] - inBShm[0].array.D[k];
                    }
                    cnt++;
                }
            }
            break;

        default:
            daoError("unsupported datatype %d\n", inAShm[0].md[0].atype);
            return DAO_ERROR;
    }

    return DAO_SUCCESS;
}

int_fast8_t daoToolsShmSubstractExtractDualNormFinalize(IMAGE *inAShm,
                                        IMAGE *inBShm,
                                        IMAGE *maskShm,
                                        IMAGE *outShm,
                                        IMAGE *normAShm,
                                        IMAGE *normBShm,
                                        int normalize)
{
    daoTrace("\n");

    if (daoToolsShmSubstractExtractDualNorm(inAShm, inBShm, maskShm, outShm, normAShm, normBShm, normalize) == DAO_ERROR)
    {
        return DAO_ERROR;
    }
    daoShmSetDataPartFinalize(&outShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Subtract and extract an image by applying mask, assume same type for A and B
 *
 * inB is assumed to already be normalized. If normalize != 0, only inA is divided
 * by normAShm before subtracting, i.e. result = inA/normA - inB.
 *
 * @param inAShm image
 * @param inBShm image to subtract, assumed already normalized
 * @param maskShm extraction mask, assumes uint32
 * @param outShm output extracted image as vector
 * @param normAShm norm applied to inA
 * @param normalize normalize output image if non-zero
 * @return DAO_SUCCESS on success, DAO_ERROR on error
 */
int_fast8_t daoToolsShmSubstractExtractNormA(IMAGE *inAShm,
                                        IMAGE *inBShm,
                                        IMAGE *maskShm,
                                        IMAGE *outShm,
                                        IMAGE *normAShm,
                                        int normalize)
{
    daoTrace("\n");

    int k;
    int cnt = 0;
    int inSize;

    if ((inAShm == NULL) || (inBShm == NULL) || (maskShm == NULL) || (outShm == NULL))
    {
        daoError("NULL input pointer\n");
        return DAO_ERROR;
    }

    if ((inAShm[0].md[0].size[0] != inBShm[0].md[0].size[0]) ||
        (inAShm[0].md[0].size[1] != inBShm[0].md[0].size[1]) ||
        (inAShm[0].md[0].size[0] != maskShm[0].md[0].size[0]) ||
        (inAShm[0].md[0].size[1] != maskShm[0].md[0].size[1]))
    {
        daoError("input image sizes do not match\n");
        return DAO_ERROR;
    }

    if (inAShm[0].md[0].atype != inBShm[0].md[0].atype)
    {
        daoError("input A/B datatype mismatch : %d != %d\n",
        inAShm[0].md[0].atype,
        inBShm[0].md[0].atype);
        return DAO_ERROR;
    }

    if (inAShm[0].md[0].atype != outShm[0].md[0].atype)
    {
        daoError("input/output datatype mismatch : %d != %d\n",
        inAShm[0].md[0].atype,
        outShm[0].md[0].atype);
        return DAO_ERROR;
    }

    if (maskShm[0].md[0].atype != _DATATYPE_UINT32)
    {
        daoError("mask datatype must be UINT32, got %d\n", maskShm[0].md[0].atype);
        return DAO_ERROR;
    }

    inSize = inAShm[0].md[0].size[0] * inAShm[0].md[0].size[1];

    outShm[0].md[0].cnt2 = inAShm[0].md[0].cnt2;

    switch (inAShm[0].md[0].atype)
    {
        case _DATATYPE_UINT8:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.UI8[cnt] = inAShm[0].array.UI8[k] - inBShm[0].array.UI8[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_INT8:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI8[cnt] = inAShm[0].array.SI8[k] - inBShm[0].array.SI8[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_UINT16:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.UI16[cnt] = inAShm[0].array.UI16[k] - inBShm[0].array.UI16[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_INT16:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI16[cnt] = inAShm[0].array.SI16[k] - inBShm[0].array.SI16[k];
                    cnt++;
                }
            }
        break;

        case _DATATYPE_UINT32:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.UI32[cnt] = inAShm[0].array.UI32[k] - inBShm[0].array.UI32[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_INT32:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI32[cnt] = inAShm[0].array.SI32[k] - inBShm[0].array.SI32[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_UINT64:
            for (k = 0; k < inSize; k++)
                {
                    if (maskShm[0].array.UI32[k] == 1)
                    {
                        outShm[0].array.UI64[cnt] = inAShm[0].array.UI64[k] - inBShm[0].array.UI64[k];
                        cnt++;
                    }
            }
            break;

        case _DATATYPE_INT64:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    outShm[0].array.SI64[cnt] = inAShm[0].array.SI64[k] - inBShm[0].array.SI64[k];
                    cnt++;
                }
            }
            break;

        case _DATATYPE_FLOAT:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                    {
                        if (normalize !=0)
                        {
                            outShm[0].array.F[cnt] = (inAShm[0].array.F[k] / normAShm[0].array.F[0]) - inBShm[0].array.F[k];
                        }
                        else
                        {
                            outShm[0].array.F[cnt] = inAShm[0].array.F[k] - inBShm[0].array.F[k];
                        }
                        cnt++;
                    }
                }
            break;

        case _DATATYPE_DOUBLE:
            for (k = 0; k < inSize; k++)
            {
                if (maskShm[0].array.UI32[k] == 1)
                {
                    if (normalize !=0)
                    {
                        outShm[0].array.D[cnt] = (inAShm[0].array.D[k] / normAShm[0].array.D[0]) - inBShm[0].array.D[k];
                    }
                    else
                    {
                        outShm[0].array.D[cnt] = inAShm[0].array.D[k] - inBShm[0].array.D[k];
                    }
                    cnt++;
                }
            }
            break;

        default:
            daoError("unsupported datatype %d\n", inAShm[0].md[0].atype);
            return DAO_ERROR;
    }

    return DAO_SUCCESS;
}

int_fast8_t daoToolsShmSubstractExtractNormAFinalize(IMAGE *inAShm,
                                        IMAGE *inBShm,
                                        IMAGE *maskShm,
                                        IMAGE *outShm,
                                        IMAGE *normAShm,
                                        int normalize)
{
    daoTrace("\n");

    if (daoToolsShmSubstractExtractNormA(inAShm, inBShm, maskShm, outShm, normAShm, normalize) == DAO_ERROR)
    {
        return DAO_ERROR;
    }
    daoShmSetDataPartFinalize(&outShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Enable flush-to-zero / denormals-are-zero on the calling thread.
 *
 * Subnormal FP operands/results trigger a microcode assist on some x86 parts
 * (and hurt divide even on parts that handle add/mul fast). Building with
 * -ffast-math only sets this if it also reaches the link line (crtfastmath.o),
 * so RT apps should call this once at start-up. No-op off x86.
 */
void daoToolsEnableFTZ(void)
{
#if defined(__x86_64__) || defined(__i386__)
    _MM_SET_FLUSH_ZERO_MODE(_MM_FLUSH_ZERO_ON);
    _MM_SET_DENORMALS_ZERO_MODE(_MM_DENORMALS_ZERO_ON);
#endif
}

/**
 * @brief Return the offsets of the valid (mask==1) pixels.
 *
 * The list is cached and only rebuilt when a different mask buffer is passed or
 * the mask SHM is rewritten (md->cnt0 changes), turning the per-frame cost of
 * the masked-extract kernels from a branchy scan of the whole frame into a
 * tight loop over ~nValid indices. Not thread-safe: the RT apps drive the
 * kernels from a single loop thread.
 *
 * @param maskShm mask image, assumed _DATATYPE_UINT32, values 0/1
 * @param inSize  number of pixels in the frame (size[0]*size[1])
 * @param idxOut  receives a pointer to the internal index array
 * @return number of valid pixels (0 on allocation failure)
 */
static int daoToolsValidIdx(IMAGE *maskShm, int inSize, const int **idxOut)
{
    static int         *sIdx     = NULL;
    static int          sCap     = 0;
    static int          sN       = 0;
    static const void  *sMaskPtr = NULL;
    static uint64_t     sMaskCnt = (uint64_t)-1;

    const uint32_t *restrict m = maskShm[0].array.UI32;
    const uint64_t cnt = maskShm[0].md[0].cnt0;

    if (sIdx == NULL || (const void *)m != sMaskPtr || cnt != sMaskCnt) {
        if (inSize > sCap) {
            int *tmp = (int *)realloc(sIdx, (size_t)inSize * sizeof(int));
            if (!tmp) {
                daoError("daoToolsValidIdx: realloc(%d) failed\n", inSize);
                *idxOut = sIdx;
                return 0;
            }
            sIdx = tmp;
            sCap = inSize;
        }
        int n = 0;
        for (int k = 0; k < inSize; k++) {
            if (m[k] == 1) sIdx[n++] = k;
        }
        sN       = n;
        sMaskPtr = (const void *)m;
        sMaskCnt = cnt;
    }
    *idxOut = sIdx;
    return sN;
}

/**
 * @brief Subastract and Extract an image by applying mask with normalization, assume same type for A and B
 *
 * This function subtracts inBShm from inAShm, normalizes the result by the sum of
 * pixels within the mask, and extracts only the masked pixels to a vector.
 *
 * @param inAShm image
 * @param inBShm image  - to substract
 * @param maskShm flat field assumes uint32
 * @param outShm output extracted normalized image as vector
 * @return int_fast8_t
 */
 int_fast8_t daoToolsShmSubstractExtractNorm(IMAGE* inAShm, IMAGE* inBShm, IMAGE* maskShm, IMAGE* outShm) {
    daoTrace("\n");

    /* Fast path: FLOAT frames (the RTC case). Compact valid-pixel list + a
     * single hoisted reciprocal; same semantics as the generic path below
     * (per-pixel diff clamped to >= 1 in the flux sum). */
    if (inAShm[0].md[0].atype == _DATATYPE_FLOAT) {
        const int inSizeF = inAShm[0].md[0].size[0] * inAShm[0].md[0].size[1];
        outShm[0].md[0].cnt2 = inAShm[0].md[0].cnt2;

        const int *idx;
        const int n = daoToolsValidIdx(maskShm, inSizeF, &idx);
        const float *restrict A = inAShm[0].array.F;
        const float *restrict B = inBShm[0].array.F;
        float       *restrict O = outShm[0].array.F;

        double sumF = 0.0;
        for (int i = 0; i < n; i++) {
            const double pv = (double)(A[idx[i]] - B[idx[i]]);
            sumF += (pv < 1.0) ? 1.0 : pv;
        }
        if (sumF != 0.0) {
            const float inv = (float)(1.0 / sumF);
            for (int i = 0; i < n; i++) {
                const int k = idx[i];
                O[i] = (A[k] - B[k]) * inv;
            }
        }
        daoShmSetDataPartFinalize(&outShm[0]);
        return DAO_SUCCESS;
    }

    int k;
    int inSize = inAShm[0].md[0].size[0] * inAShm[0].md[0].size[1];
    outShm[0].md[0].cnt2 = inAShm[0].md[0].cnt2;
    int cnt = 0;
    double sum = 0.0;
    
    if (inAShm[0].md[0].atype == _DATATYPE_UINT8) {
        // First pass: compute sum of subtracted pixels within mask
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.UI8[k] - inBShm[0].array.UI8[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI8[cnt] = (uint8_t)((double)(inAShm[0].array.UI8[k] - inBShm[0].array.UI8[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT8) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.SI8[k] - inBShm[0].array.SI8[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI8[cnt] = (int8_t)((double)(inAShm[0].array.SI8[k] - inBShm[0].array.SI8[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_UINT16) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.UI16[k] - inBShm[0].array.UI16[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI16[cnt] = (uint16_t)((double)(inAShm[0].array.UI16[k] - inBShm[0].array.UI16[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT16) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.SI16[k] - inBShm[0].array.SI16[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI16[cnt] = (int16_t)((double)(inAShm[0].array.SI16[k] - inBShm[0].array.SI16[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT32) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.SI32[k] - inBShm[0].array.SI32[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI32[cnt] = (int32_t)((double)(inAShm[0].array.SI32[k] - inBShm[0].array.SI32[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_UINT32) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.UI32[k] - inBShm[0].array.UI32[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI32[cnt] = (uint32_t)((double)(inAShm[0].array.UI32[k] - inBShm[0].array.UI32[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_UINT64) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.UI64[k] - inBShm[0].array.UI64[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI64[cnt] = (uint64_t)((double)(inAShm[0].array.UI64[k] - inBShm[0].array.UI64[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT64) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.SI64[k] - inBShm[0].array.SI64[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI64[cnt] = (int64_t)((double)(inAShm[0].array.SI64[k] - inBShm[0].array.SI64[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_FLOAT) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = (double)(inAShm[0].array.F[k] - inBShm[0].array.F[k]);
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.F[cnt] = (float)((double)(inAShm[0].array.F[k] - inBShm[0].array.F[k]) / sum);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_DOUBLE) {
        // First pass: compute sum
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                double pixelValue = inAShm[0].array.D[k] - inBShm[0].array.D[k];
                sum += (pixelValue < 1.0) ? 1.0 : pixelValue;
            }
        }
        // Second pass: extract and normalize
        if (sum != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.D[cnt] = (inAShm[0].array.D[k] - inBShm[0].array.D[k]) / sum;
                    cnt++;
                }
            }
        }
    }
    daoShmSetDataPartFinalize(&outShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Subtract and extract an image by applying mask, normalizing A by its own flux
 *
 * This function normalizes inAShm by its own flux (the sum of its pixels
 * within the mask), then subtracts inBShm, and extracts only the masked
 * pixels to a vector: result = inA/flux(inA) - inB.
 * inBShm is assumed to already be normalized.
 *
 * @param inAShm image
 * @param inBShm image, assumed already normalized - to substract
 * @param maskShm flat field assumes uint32
 * @param outShm output extracted normalized image as vector
 * @return int_fast8_t
 */
int_fast8_t daoToolsShmSubstractExtractNormImage(IMAGE* inAShm, IMAGE* inBShm, IMAGE* maskShm, IMAGE* outShm) {
    daoTrace("\n");
    int k;
    int inSize = inAShm[0].md[0].size[0] * inAShm[0].md[0].size[1];
    outShm[0].md[0].cnt2 = inAShm[0].md[0].cnt2;
    int cnt = 0;
    double flux = 0.0;

    /* Fast path: FLOAT frames (the RTC case). result = A/flux(A) - B, extracted
     * over the cached valid-pixel list, reciprocal hoisted out of the loop. */
    if (inAShm[0].md[0].atype == _DATATYPE_FLOAT) {
        const int *idx;
        const int n = daoToolsValidIdx(maskShm, inSize, &idx);
        const float *restrict A = inAShm[0].array.F;
        const float *restrict B = inBShm[0].array.F;
        float       *restrict O = outShm[0].array.F;

        for (int i = 0; i < n; i++) flux += (double)A[idx[i]];

        if (flux != 0.0) {
            const float inv = (float)(1.0 / flux);
            for (int i = 0; i < n; i++) {
                const int j = idx[i];
                O[i] = A[j] * inv - B[j];
            }
        }
        daoShmSetDataPartFinalize(&outShm[0]);
        return DAO_SUCCESS;
    }

    if (inAShm[0].md[0].atype == _DATATYPE_UINT8) {
        // First pass: compute flux of A
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.UI8[k];
            }
        }
        // Second pass: extract A/flux - B
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI8[cnt] = (uint8_t)(((double)inAShm[0].array.UI8[k] / flux) - (double)inBShm[0].array.UI8[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT8) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.SI8[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI8[cnt] = (int8_t)(((double)inAShm[0].array.SI8[k] / flux) - (double)inBShm[0].array.SI8[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_UINT16) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.UI16[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI16[cnt] = (uint16_t)(((double)inAShm[0].array.UI16[k] / flux) - (double)inBShm[0].array.UI16[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT16) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.SI16[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI16[cnt] = (int16_t)(((double)inAShm[0].array.SI16[k] / flux) - (double)inBShm[0].array.SI16[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT32) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.SI32[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI32[cnt] = (int32_t)(((double)inAShm[0].array.SI32[k] / flux) - (double)inBShm[0].array.SI32[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_UINT32) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.UI32[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI32[cnt] = (uint32_t)(((double)inAShm[0].array.UI32[k] / flux) - (double)inBShm[0].array.UI32[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_UINT64) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.UI64[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.UI64[cnt] = (uint64_t)(((double)inAShm[0].array.UI64[k] / flux) - (double)inBShm[0].array.UI64[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_INT64) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.SI64[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.SI64[cnt] = (int64_t)(((double)inAShm[0].array.SI64[k] / flux) - (double)inBShm[0].array.SI64[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_FLOAT) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += (double)inAShm[0].array.F[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.F[cnt] = (float)(((double)inAShm[0].array.F[k] / flux) - (double)inBShm[0].array.F[k]);
                    cnt++;
                }
            }
        }
    }
    else if (inAShm[0].md[0].atype == _DATATYPE_DOUBLE) {
        for (k = 0; k < inSize; k++) {
            if (maskShm[0].array.UI32[k] == 1) {
                flux += inAShm[0].array.D[k];
            }
        }
        if (flux != 0.0) {
            for (k = 0; k < inSize; k++) {
                if (maskShm[0].array.UI32[k] == 1) {
                    outShm[0].array.D[cnt] = (inAShm[0].array.D[k] / flux) - inBShm[0].array.D[k];
                    cnt++;
                }
            }
        }
    }
    else {
        daoError("unsupported datatype %d\n", inAShm[0].md[0].atype);
        return DAO_ERROR;
    }

    daoShmSetDataPartFinalize(&outShm[0]);

    return DAO_SUCCESS;
}

/**
 * @brief Normalize image in place
 *
 * For floating point images:
 *     output = (x - min) / (max - min)          -> [0,1]
 *
 * For integer images:
 *     output = full-scale stretch to datatype range
 *
 * If max == min, image is filled with 0.
 *
 * @param img input/output image
 * @return DAO_SUCCESS on success, DAO_ERROR on error
 */
int_fast8_t daoToolsImgNormalize(IMAGE *img)
{
    daoTrace("\n");

    if (img == NULL)
    {
        daoError("img is NULL\n");
        return DAO_ERROR;
    }

    if (img[0].md == NULL)
    {
        daoError("img metadata is NULL\n");
        return DAO_ERROR;
    }

    uint64_t nelem = img[0].md[0].nelement;
    if (nelem == 0)
    {
        daoError("img has zero element\n");
        return DAO_ERROR;
    }

    switch (img[0].md[0].atype)
    {
        case _DATATYPE_UINT8:
        {
            uint8_t *data = img[0].array.UI8;
            uint8_t minv = data[0];
            uint8_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(uint8_t));
                return DAO_SUCCESS;
            }

            double scale = 255.0 / ((double) maxv - (double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                data[ii] = (uint8_t) (((double) data[ii] - (double) minv) * scale + 0.5);
            }
        }
        break;

        case _DATATYPE_INT8:
        {
            int8_t *data = img[0].array.SI8;
            int8_t minv = data[0];
            int8_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(int8_t));
                return DAO_SUCCESS;
            }

            double scale = 255.0 / ((double) maxv - (double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                double v = (((double) data[ii] - (double) minv) * scale) - 128.0;
                if (v < -128.0) v = -128.0;
                if (v >  127.0) v =  127.0;
                data[ii] = (int8_t) (v + (v >= 0.0 ? 0.5 : -0.5));
            }
        }
        break;

        case _DATATYPE_UINT16:
        {
            uint16_t *data = img[0].array.UI16;
            uint16_t minv = data[0];
            uint16_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(uint16_t));
                return DAO_SUCCESS;
            }

            double scale = 65535.0 / ((double) maxv - (double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                data[ii] = (uint16_t) (((double) data[ii] - (double) minv) * scale + 0.5);
            }
        }
        break;

        case _DATATYPE_INT16:
        {
            int16_t *data = img[0].array.SI16;
            int16_t minv = data[0];
            int16_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(int16_t));
                return DAO_SUCCESS;
            }

            double scale = 65535.0 / ((double) maxv - (double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                double v = (((double) data[ii] - (double) minv) * scale) - 32768.0;
                if (v < -32768.0) v = -32768.0;
                if (v >  32767.0) v =  32767.0;
                data[ii] = (int16_t) (v + (v >= 0.0 ? 0.5 : -0.5));
            }
        }
        break;

        case _DATATYPE_UINT32:
        {
            uint32_t *data = img[0].array.UI32;
            uint32_t minv = data[0];
            uint32_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(uint32_t));
                return DAO_SUCCESS;
            }

            double scale = 4294967295.0 / ((double) maxv - (double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                data[ii] = (uint32_t) (((double) data[ii] - (double) minv) * scale + 0.5);
            }
        }
        break;

        case _DATATYPE_INT32:
        {
            int32_t *data = img[0].array.SI32;
            int32_t minv = data[0];
            int32_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(int32_t));
                return DAO_SUCCESS;
            }

            double scale = 4294967295.0 / ((double) maxv - (double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                double v = (((double) data[ii] - (double) minv) * scale) - 2147483648.0;
                if (v < -2147483648.0) v = -2147483648.0;
                if (v >  2147483647.0) v =  2147483647.0;
                data[ii] = (int32_t) (v + (v >= 0.0 ? 0.5 : -0.5));
            }
        }
        break;

        case _DATATYPE_UINT64:
        {
            uint64_t *data = img[0].array.UI64;
            uint64_t minv = data[0];
            uint64_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(uint64_t));
                return DAO_SUCCESS;
            }

            long double scale = 18446744073709551615.0L / ((long double) maxv - (long double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                data[ii] = (uint64_t) (((long double) data[ii] - (long double) minv) * scale + 0.5L);
            }
        }
        break;

        case _DATATYPE_INT64:
        {
            int64_t *data = img[0].array.SI64;
            int64_t minv = data[0];
            int64_t maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                memset(data, 0, nelem * sizeof(int64_t));
                return DAO_SUCCESS;
            }

            long double scale = 18446744073709551615.0L / ((long double) maxv - (long double) minv);
            for (ii = 0; ii < nelem; ii++)
            {
                long double v = (((long double) data[ii] - (long double) minv) * scale)
                                - 9223372036854775808.0L;

                if (v < -9223372036854775808.0L) v = -9223372036854775808.0L;
                if (v >  9223372036854775807.0L) v =  9223372036854775807.0L;

                data[ii] = (int64_t) (v + (v >= 0.0L ? 0.5L : -0.5L));
            }
        }
        break;

        case _DATATYPE_FLOAT:
        {
            float *data = img[0].array.F;
            float minv = data[0];
            float maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                for (ii = 0; ii < nelem; ii++)
                {
                    data[ii] = 0.0f;
                }
                return DAO_SUCCESS;
            }

            float scale = 1.0f / (maxv - minv);
            for (ii = 0; ii < nelem; ii++)
            {
                data[ii] = (data[ii] - minv) * scale;
            }
        }
        break;

        case _DATATYPE_DOUBLE:
        {
            double *data = img[0].array.D;
            double minv = data[0];
            double maxv = data[0];
            uint64_t ii;

            for (ii = 1; ii < nelem; ii++)
            {
                if (data[ii] < minv) minv = data[ii];
                if (data[ii] > maxv) maxv = data[ii];
            }

            if (maxv == minv)
            {
                for (ii = 0; ii < nelem; ii++)
                {
                    data[ii] = 0.0;
                }
                return DAO_SUCCESS;
            }

            double scale = 1.0 / (maxv - minv);
            for (ii = 0; ii < nelem; ii++)
            {
                data[ii] = (data[ii] - minv) * scale;
            }
        }
        break;

        default:
            daoError("unsupported datatype %d\n", img[0].md[0].atype);
            return DAO_ERROR;
    }

    return DAO_SUCCESS;
}

/**
 * @brief Applies a high-pass filter (HPF) to modal coefficients, Single precision.
 *
 * This function applies a first-order high-pass filter (HPF) to a vector of modal coefficients.
 * It uses the recursive formula:
 *
 * \f[
 *    H_n = \alpha H_{n-1} + \alpha (C_n - C_{n-1})
 * \f]
 * where
 * \f[
 *    \alpha = \exp\left(-2\pi \frac{f_{\text{cutoff}}}{f_{\text{loop}}}\right)
 * \f]
 *
 * @param[out] H        Pointer to the output array of filtered coefficients (size `size`).
 * @param[in]  C        Pointer to the current frame unfiltered coefficients (size `size`).
 * @param[in]  CPrev    Pointer to the previous frame unfiltered coefficients (size `size`).
 * @param[in]  HPrev    Pointer to the previous frame filtered coefficients (size `size`).
 * @param[in]  fCutoff  Cutoff frequency of the high-pass filter (Hz).
 * @param[in]  fLoop    Frame rate (sampling frequency) (Hz).
 * @param[in]  size     Number of coefficients in the vectors.
 *
 * @return DAO_SUCCESS (typically 0) on success.
 *
 * @note It is assumed that all input arrays (`H`, `C`, `CPrev`, `HPrev`) have at least `size` elements.
 * @note Typically `HPrev` and `CPrev` are from the previous frame and need to be updated externally.
 */
int_fast8_t daoToolsHighPassFilter(float* H,
    const float* C,
    const float* CPrev,
    const float* HPrev,
    float fCutoff,
    float fLoop,
    int size) {
    daoTrace("\n");
    float alpha = exp(-2.0 * M_PI * fCutoff / fLoop);
    for (int i = 0; i < size; ++i) {
        H[i] = alpha * HPrev[i] + alpha * (C[i] - CPrev[i]);
    }

    return DAO_SUCCESS;
}

/**
 * @brief Applies a high-pass filter (HPF) to modal coefficients. Double precision
 *
 * This function applies a first-order high-pass filter (HPF) to a vector of modal coefficients.
 * It uses the recursive formula:
 *
 * \f[
 *    H_n = \alpha H_{n-1} + \alpha (C_n - C_{n-1})
 * \f]
 * where
 * \f[
 *    \alpha = \exp\left(-2\pi \frac{f_{\text{cutoff}}}{f_{\text{loop}}}\right)
 * \f]
 *
 * @param[out] H        Pointer to the output array of filtered coefficients (size `size`).
 * @param[in]  C        Pointer to the current frame unfiltered coefficients (size `size`).
 * @param[in]  CPrev    Pointer to the previous frame unfiltered coefficients (size `size`).
 * @param[in]  HPrev    Pointer to the previous frame filtered coefficients (size `size`).
 * @param[in]  fCutoff  Cutoff frequency of the high-pass filter (Hz).
 * @param[in]  fLoop    Frame rate (sampling frequency) (Hz).
 * @param[in]  size     Number of coefficients in the vectors.
 *
 * @return DAO_SUCCESS (typically 0) on success.
 *
 * @note It is assumed that all input arrays (`H`, `C`, `CPrev`, `HPrev`) have at least `size` elements.
 * @note Typically `HPrev` and `CPrev` are from the previous frame and need to be updated externally.
 */
int_fast8_t daoToolsHighPassFilterDouble(double* H,
    const double* C,
    const double* CPrev,
    const double* HPrev,
    double fCutoff,
    double fLoop,
    int size) {
    daoTrace("\n");
    double alpha = exp(-2.0 * M_PI * fCutoff / fLoop);

    for (int i = 0; i < size; ++i) {
        H[i] = alpha * HPrev[i] + alpha * (C[i] - CPrev[i]);
    }

    return DAO_SUCCESS;
}

/**
 * @brief Combine multiple DM channels into a single output image.
 *
 * Each channel value is clipped before accumulation, and an optional piston
 * removal step subtracts the mean value across channels for each element.
 *
 * @param imageCube Input cube of per-channel command images.
 * @param image Output image receiving the combined command.
 * @param nbChannel Number of input channels.
 * @param nbVal Number of values per channel.
 * @param removePiston Non-zero to subtract the mean channel value.
 * @param clipping Symmetric clipping threshold applied before accumulation.
 *
 * @return DAO_SUCCESS on success.
 */
int_fast8_t daoDmCombine(IMAGE **imageCube, IMAGE *image, int nbChannel, int nbVal, int removePiston, double clipping)
{
    daoTrace("\n");
    int pp;
    int k;
    image->md[0].write = 1;
    
    if (image->md[0].atype == _DATATYPE_FLOAT)
    {
        for (pp=0; pp<nbVal; pp++)
        {   
            float sum = 0.0f;
            image[0].array.F[pp] = 0;
            for (k = 0;k < nbChannel;k++) {
                if (imageCube[k][0].array.F[pp] > clipping) {
                    image[0].array.F[pp] = (float)clipping;
                }
                else if (imageCube[k][0].array.F[pp] < -clipping) {
                    image[0].array.F[pp] = -(float)clipping;
                }
                else {
                    image[0].array.F[pp] = imageCube[k][0].array.F[pp];
                }
                sum += image[0].array.F[pp];
            }
            if (removePiston) {
                for (k = 0;k < nbChannel;k++) {
                    image[0].array.F[pp] -= sum / nbChannel;
                }
            }
        }
    }
    else if (image->md[0].atype == _DATATYPE_DOUBLE)
    {
        for (pp=0; pp<nbVal; pp++)
        {   
            double sum = 0.0;
            image[0].array.D[pp] = 0;
            for(k=0;k<nbChannel;k++)
            {
                if (imageCube[k][0].array.D[pp] > clipping)
                {
                    image[0].array.D[pp] = clipping;
                }
                else if (imageCube[k][0].array.D[pp] < -clipping)
                {
                    image[0].array.D[pp] = -clipping;
                }
                else
                {
                    image[0].array.D[pp] = imageCube[k][0].array.D[pp];
                }
                sum += image[0].array.D[pp];
            }
            if (removePiston)
            {
                for(k=0;k<nbChannel;k++) 
                {
                    image[0].array.D[pp] -= sum / nbChannel;
                }
            }
        }
    }

    daoShmSetDataPartFinalize(image);

    return DAO_SUCCESS;
}

/**
 * @brief Copy a contiguous image buffer into a destination image at an offset.
 *
 * The destination shared-memory image is marked writable during the copy and
 * can optionally be finalized once the transfer is complete.
 *
 * @param imageIn Source image.
 * @param imageOut Destination image.
 * @param nbVal Number of scalar values to copy.
 * @param position Destination starting index.
 * @param finalize Set to `1` to finalize the destination SHM image.
 *
 * @return DAO_SUCCESS on success.
 */
int_fast8_t daoShmCopyToPosition(IMAGE *imageIn, IMAGE *imageOut,
                                 int nbVal, int position, int finalize)
{
    daoTrace("\n");

    imageOut->md[0].write = 1;

    if (imageIn->md[0].atype == _DATATYPE_FLOAT) {
        memcpy(&imageOut[0].array.F[position],
            &imageIn[0].array.F[0],
            (size_t)nbVal * sizeof(float));
    }
    else if (imageIn->md[0].atype == _DATATYPE_DOUBLE) {
        memcpy(&imageOut[0].array.D[position],
            &imageIn[0].array.D[0],
            (size_t)nbVal * sizeof(double));
    }

    imageOut->md[0].write = 0;

    if (finalize == 1) {
        daoShmSetDataPartFinalize(imageOut);
    }

    return DAO_SUCCESS;
}

#ifdef __APPLE__

/* Deprecated stand-ins (see daoTools.h), kept for the programs of other repositories still
 * calling these directly; daoTools itself uses daoThread.h. */

#include <errno.h>
#include <stdio.h>
#include <mach/mach_time.h>
#include <sys/time.h>

/**
 * @brief macOS fallback for `sched_setscheduler`.
 *
 * macOS does not expose Linux real-time scheduling policies such as
 * `SCHED_FIFO`, so this implementation behaves as a no-op.
 */
int sched_setscheduler(pid_t pid, int policy, const struct sched_param *param) {
    // macOS does not support real-time policies (SCHED_FIFO, etc.)
    // Just log and return success as a no-op
    (void)pid;
    (void)policy;
    (void)param;
    fprintf(stderr, "Warning: sched_setscheduler is not supported on macOS, ignoring.\n");
    return 0;
}

/**
 * @brief macOS fallback for `sched_getscheduler`.
 *
 * @param pid Process identifier, ignored on macOS.
 *
 * @return `SCHED_OTHER` to indicate non real-time scheduling.
 */
int sched_getscheduler(pid_t pid) {
    (void)pid;
    return SCHED_OTHER;
}

/**
 * @brief macOS fallback for `sched_getparam`.
 *
 * @param pid Process identifier, ignored on macOS.
 * @param param Output scheduling parameter structure.
 *
 * @return 0 on success.
 */
int sched_getparam(pid_t pid, struct sched_param *param) {
    (void)pid;
    if (param != NULL)
    {
        param->sched_priority = 0;
    }
    return 0;
}

/**
 * @brief macOS fallback for `clock_nanosleep`.
 *
 * Absolute deadlines are converted to a relative `nanosleep` delay.
 *
 * @param clock_id Clock used to interpret absolute deadlines.
 * @param flags Sleep mode flags, including `TIMER_ABSTIME`.
 * @param request Requested sleep duration or deadline.
 * @param remain Remaining unslept time if interrupted.
 *
 * @return 0 on success, or the return value from `nanosleep`.
 */
int clock_nanosleep(clockid_t clock_id, int flags, const struct timespec *request, struct timespec *remain) {
    if (flags == TIMER_ABSTIME) {
        // Absolute time mode: wait until the specified time
        struct timespec now;
        clock_gettime(clock_id, &now);

        time_t sec_diff = request->tv_sec - now.tv_sec;
        long nsec_diff = request->tv_nsec - now.tv_nsec;

        if (nsec_diff < 0) {
            sec_diff -= 1;
            nsec_diff += 1000000000L;
        }

        if (sec_diff < 0 || (sec_diff == 0 && nsec_diff <= 0)) {
            return 0; // Already past deadline
        }

        struct timespec delay = { sec_diff, nsec_diff };
        return nanosleep(&delay, remain);
    }
    else {
        // Relative sleep
        return nanosleep(request, remain);
    }
}

#endif // __APPLE__

/**
 * @brief A real-time program's start: memory locked and the calling thread at rt_priority
 * (daoProcessRtSetup, daoThread.h), then denormals flushed to zero (no FP stalls in the loop).
 *
 * @param rt_priority Requested real-time priority.
 */
void daoRtSetup(int rt_priority)
{
    daoProcessRtSetup(rt_priority);
    daoToolsEnableFTZ();
}

/*--------------------------------------------------------------------------*/
/* daoCalIntensityNorm / daoCalIntensity, one frame (see daoTools.h). The code of the
 * apps, moved here so that daoCpuPipeline gives the same results, bit for bit. */

/* Gather the raw pixels lut[k0 .. k1-1] of a frame of type rawType into dst[k0 .. k1-1] (float);
 * the data-type switch is hoisted out of the per-pixel loop so each branch is a tight gather. */
#define DAO_GATHER_RAW(T)                                       \
    do {                                                        \
        const T *r = (const T *)raw;                            \
        for (int k = k0; k < k1; k++)                           \
        {                                                       \
            dst[k] = (float)r[lut[k]];                          \
        }                                                       \
    } while (0)

static void daoCalGatherRaw(float *dst, const void *raw, int rawType, const int *lut, int k0, int k1)
{
    switch (rawType)
    {
        case _DATATYPE_UINT16: DAO_GATHER_RAW(uint16_t); break;
        case _DATATYPE_FLOAT:  DAO_GATHER_RAW(float);    break;
        case _DATATYPE_INT16:  DAO_GATHER_RAW(int16_t);  break;
        case _DATATYPE_UINT8:  DAO_GATHER_RAW(uint8_t);  break;
        case _DATATYPE_INT8:   DAO_GATHER_RAW(int8_t);   break;
        case _DATATYPE_UINT32: DAO_GATHER_RAW(uint32_t); break;
        case _DATATYPE_INT32:  DAO_GATHER_RAW(int32_t);  break;
        case _DATATYPE_UINT64: DAO_GATHER_RAW(uint64_t); break;
        case _DATATYPE_INT64:  DAO_GATHER_RAW(int64_t);  break;
        case _DATATYPE_DOUBLE: DAO_GATHER_RAW(double);   break;
        default:
            for (int k = k0; k < k1; k++)
            {
                dst[k] = 0.0f;
            }
            break;
    }
}

#undef DAO_GATHER_RAW

void daoCalIntensityNormRange(const void *raw, int rawType, const int *lut, int k0, int k1, const float *w,
                              const float *bgp, float *rawf, float *cal)
{
    daoCalGatherRaw(rawf, raw, rawType, lut, k0, k1);
    // w is 0 outside the sub-aperture, so is cal: no branch in the sum
    for (int k = k0; k < k1; k++)
    {
        cal[k] = (rawf[k] - bgp[k]) * w[k];
    }
}

void daoCalIntensityRange(const void *raw, int rawType, const float *ff, const float *bg, const float *ref,
                          const int *lut, int k0, int k1, float *rawf, float *cal, float *refBuf)
{
    daoCalGatherRaw(rawf, raw, rawType, lut, k0, k1);
    for (int k = k0; k < k1; k++)
    {
        int idx  = lut[k];
        float v  = (ff[idx] > 0.0f) ? (rawf[k] - bg[idx]) * ff[idx] : 0.0f;
        cal[k] = v;
        refBuf[k] = ref[idx];
    }
}

DAO_STRICT_FP_BEGIN
/* sum + v[k0] + ... + v[k1-1], one after the other (strict floating point: the same sum by
 * packets in order as on the whole frame); with illum, only the k where illum[lut[k]] == 1 */
float daoCalIntensitySum(const float *v, const int *lut, const uint32_t *illum, int k0, int k1, float sum)
{
    for (int k = k0; k < k1; k++)
    {
        if (!illum || illum[lut[k]] == 1)
        {
            sum += v[k];
        }
    }
    return sum;
}
DAO_STRICT_FP_END

void daoCalIntensityNormOut(const float *cal, int n, float sum, const float *refTerm, float *out)
{
    // normalize, subtract the (self-normalized) reference
    float invSum = (sum > 0.0f) ? 1.0f / sum : 0.0f;
    for (int k = 0; k < n; k++)
    {
        out[k] = cal[k] * invSum - refTerm[k];
    }
}

void daoCalIntensityOut(const float *cal, const float *refBuf, const int *lut, const uint32_t *illum, int n,
                        float sum, float *out)
{
    float invSum = (sum > 0.0f) ? 1.0f / sum : 0.0f;
    for (int k = 0; k < n; k++)
    {
        out[k] = (cal[k] - refBuf[k]) * invSum * (float)illum[lut[k]];
    }
}

void daoCalIntensityNormPack(IMAGE *ffShm, IMAGE *bgShm, IMAGE *refShm, IMAGE *illumPixShm,
                             const int *lut, int n, float *w, float *bgp, float *refTerm, float *sumRef)
{
    float sum = 0.0f;
    for (int k = 0; k < n; k++)
    {
        int   idx = lut[k];
        int   il  = (illumPixShm[0].array.UI32[idx] == 1);
        float ff  = ffShm[0].array.F[idx];
        float ffe = (ff > 0.0f) ? ff : 0.0f;
        bgp[k] = bgShm[0].array.F[idx];
        w[k]   = il ? ffe : 0.0f;
        if (il)
        {
            sum += refShm[0].array.F[idx];
        }
    }
    float invSumRef = (sum > 0.0f) ? 1.0f / sum : 0.0f;
    for (int k = 0; k < n; k++)
    {
        int   idx = lut[k];
        float il  = (float)(illumPixShm[0].array.UI32[idx] == 1);
        refTerm[k] = refShm[0].array.F[idx] * invSumRef * il;
    }
    *sumRef = sum;
}

float daoCalIntensityNormFrame(IMAGE *rawShm, const int *lut, int n, const float *w, const float *bgp,
                               const float *refTerm, float *rawf, float *cal, float *out)
{
    // the steps of the packet by packet version, on the whole frame: the same values
    daoCalIntensityNormRange(rawShm[0].array.V, rawShm[0].md[0].atype, lut, 0, n, w, bgp, rawf, cal);
    float sum = daoCalIntensitySum(cal, lut, NULL, 0, n, 0.0f);
    daoCalIntensityNormOut(cal, n, sum, refTerm, out);
    return sum;
}

float daoCalIntensityFrame(IMAGE *rawShm, IMAGE *ffShm, IMAGE *bgShm, IMAGE *refShm, IMAGE *illumPixShm,
                           const int *lut, int n, float *cal, float *refBuf, float *out)
{
    // the steps of the packet by packet version, on the whole frame: the same values. The
    // raw pixels are gathered into out first (then overwritten by the result)
    daoCalIntensityRange(rawShm[0].array.V, rawShm[0].md[0].atype, ffShm[0].array.F, bgShm[0].array.F,
                         refShm[0].array.F, lut, 0, n, out, cal, refBuf);
    float sum = daoCalIntensitySum(cal, lut, illumPixShm[0].array.UI32, 0, n, 0.0f);
    daoCalIntensityOut(cal, refBuf, lut, illumPixShm[0].array.UI32, n, sum, out);
    return sum;
}

