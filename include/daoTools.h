/**
 * @file    daoTools.h
 * @brief   Durham AO RTC library
 *
 * Durham AO RTC Tools library description file.
 *
 * @author  S. Cetre
 * @date    28/10/2022
 *
 *
 */

#ifndef _DAOTOOLS_H
#define _DAOTOOLS_H
#include "dao.h"
#include "daoThread.h"   /* threads, CPU pinning, real-time priority, mutexes, waits (daoBase) */

#define RES_MAX_VAL 8192
#define FILTER_ORDER 3

 /**
  * RES filter structure to store precalc, cmd and residual
  */
typedef struct {
    float precal[RES_MAX_VAL];
    float dlCmd[FILTER_ORDER][RES_MAX_VAL];
    float dlRes[FILTER_ORDER][RES_MAX_VAL];
    int step;
} daoFilterHistory;

#include <stddef.h>
#include <time.h>

#ifdef __cplusplus
extern "C"
{
#endif

int daoToolsLocalName(const char* shmPath, char* localName, int* len);

uint32_t daoComputeChecksum(const void* data, size_t length_bytes);

unsigned daoToolsIp2Int(const char* ip);
void daoToolsInsertShmNamePrefix(const char* base_string,
                                 const char* prefix,
                                 char* final_string);

/* SHM name buffers are DAO_SHM_NAME_LEN bytes (dao.h); dao.h before the GPU SHM
 * release does not define it: use the size of its name field. */
#ifndef DAO_SHM_NAME_LEN
#define DAO_SHM_NAME_LEN sizeof(((IMAGE *) 0)->name)
#endif

/**
 * @brief daoToolsInsertShmNamePrefix writing at most `size` bytes.
 * @return DAO_SUCCESS, or DAO_ERROR if the name is invalid or does not fit.
 */
int daoToolsInsertShmNamePrefixN(const char* base_string, const char* prefix,
                                 char* final_string, size_t size);

/**
 * @brief Copy a command-line SHM name into a buffer of `size` bytes.
 * Exits with an error if it does not fit, rather than overflowing the buffer.
 */
void daoToolsArgName(char* dst, size_t size, const char* arg);

/**
 * @brief daoShmOpen, exiting with an error if the SHM cannot be opened, rather
 * than letting the tool run on an unopened IMAGE.
 */
void daoToolsShmOpen(const char* name, IMAGE* image);

/**
 * @brief 1 if arg asks for the help ("-h" or "--help"), 0 otherwise (NULL included).
 */
int daoToolsIsHelp(const char *arg);

/**
 * @brief 1 if any of argv[1..argc-1] is "-h" or "--help": main checks it first, so
 * `prog -h` prints the help and exits before any RT priority, SHM or semaphore.
 */
int daoToolsHelpRequested(int argc, char **argv);

/*
 * Command line of the apps. In DecodeArgs, `while (argc-- > 0) { str = *argv++; ...`,
 * an option takes its values with these: each takes the next argument, or exits
 * (status 2) with an error naming the option when it is missing or malformed.
 */
const char *daoToolsArgValue(int *argc, char ***argv, const char *opt);          /**< the next argument  */
long daoToolsArgInt(int *argc, char ***argv, const char *opt);            /**< a whole number     */
double daoToolsArgDouble(int *argc, char ***argv, const char *opt);         /**< a number           */

/** daoShmCombine, then clipped: sum = the sum of the channels, out = sum within +-clip (NaN kept).
 *  sum and out: float host SHMs of nbVal values; sum gets the frame number (cnt2) of out and is published first. */
int_fast8_t daoToolsShmCombineClip(IMAGE **channels, IMAGE *sum, IMAGE *out, int nbChannel, int nbVal, float clip);
void daoToolsArgNameNext(int *argc, char ***argv, const char *opt,
    char *dst, size_t size);                        /**< an SHM name        */

/**
 * @brief Call handler on SIGINT, SIGTERM and SIGHUP (Ctrl+C, kill, tmux kill-session):
 * the loop ends and the app releases its SHMs.
 */
void daoToolsOnExitSignals(void (*handler)(int));

/**
 * @brief daoShmClose an SHM opened with daoToolsShmOpen (or created) into a malloc'd
 * IMAGE, free the IMAGE and set the pointer to NULL. NULL is harmless.
 */
void daoToolsShmRelease(IMAGE **image);

/**
 * Loop status, printed once per second on one terminal line (no write per frame):
 * the computation time of the frames (mean, max) and their rate over the last second.
 *
 *     daoToolsLoopStatus st;
 *     daoToolsLoopStatusInit(&st);
 *     while (!end) {
 *         if (wait for a frame == DAO_SUCCESS) {
 *             daoToolsLoopStatusStart(&st);
 *             ... compute, publish ...
 *             daoToolsLoopStatusEnd(&st, NULL);         // or a format for more: " n=%d", n
 *         } else
 *             daoToolsLoopStatusWait(&st);              // the wait timed out
 *     }
 */
typedef struct
{
    struct timespec tPrint;   /**< start of the current reporting second */
    struct timespec tStart;   /**< start of the frame's computation      */
    double sumUs;             /**< computation time of the frames [us]   */
    double maxUs;
    long frames;
    long waits;             /**< waits in a row without a frame        */
} daoToolsLoopStatus;

/**
 * @brief Wait for the next frame of shm, for at most `seconds`: DAO_SUCCESS, or
 * DAO_TIMEOUT (also when a signal interrupts the wait). Exits with an error if it
 * cannot wait (no semaphore of its own left): the loop never runs on stale data.
 * semNb: DAO_SEM_AUTO (this handle's own semaphore) or a fixed one.
 */
int daoToolsWait(IMAGE *shm, int semNb, double seconds);

/**
 * Reading an input written in parts (daoShmSetDataPart, with a packet table:
 * daoShmSetPartLayout), to process a frame while it is still being written:
 *
 *     daoToolsPartReader pr;
 *     if (daoToolsPartReaderInit(&pr, inShm, spinNs) != DAO_SUCCESS) -> no packet table: whole frames
 *     while (!end) {
 *         if (daoToolsPartFrame(&pr, 1.0) != DAO_SUCCESS) continue;     // first packet of the next frame
 *         while ((r = daoToolsPartNext(&pr, 1.0, &id, &pos, &nb, &frame)) == DAO_SUCCESS) {
 *             ... process elements pos .. pos + nb - 1 of frame, announce packet id of the output ...
 *         }
 *         if (r == DAOTOOLS_PART_DONE) ... publish the output (daoShmSetDataPartFinalize) ...
 *         // else DAO_OVERWRITE / DAO_TIMEOUT: the frame was lost, its output not published
 *     }
 */
#define DAOTOOLS_PART_DONE 2   /**< daoToolsPartNext: every packet of the frame was given */

typedef struct
{
    IMAGE   *shm;         /**< the input                                              */
    int64_t  spinNs;      /**< how to wait (daoShmWaitPart): 0 sleep, -1 spin, N both  */
    uint64_t frame;       /**< frame being read (daoToolsPartFrame)                    */
    uint64_t lastFrame;   /**< last frame started                                     */
    uint32_t next;        /**< lowest packet id of the frame not given yet            */
    uint32_t first;       /**< first packet id with elements                          */
    uint32_t left;        /**< packets of the frame not given yet                     */
    uint8_t  pending[DAO_PART_MAX];   /**< 1: packet id of the frame not given yet     */
} daoToolsPartReader;

/**
 * @brief Start reading shm by parts. DAO_SUCCESS, or DAO_NOTREADY when it has no
 * packet table (then read whole frames). The frame being written now is skipped.
 */
int daoToolsPartReaderInit(daoToolsPartReader *r, IMAGE *shm, int64_t spinNs);

/**
 * @brief Wait, at most `seconds`, for the first packet of a frame after the last one
 * started: DAO_SUCCESS (r->frame is its number) or DAO_TIMEOUT. Frames skipped by a
 * slow reader are skipped here too.
 */
int daoToolsPartFrame(daoToolsPartReader *r, double seconds);

/**
 * @brief The next packet of r->frame, in the order they arrive (the first of the
 * packets not given yet that is there; empty ids skipped), waiting for one at most
 * `seconds`: DAO_SUCCESS (id, its elements pos .. pos + nb - 1 in *frame, the
 * input frame holding it), DAOTOOLS_PART_DONE (no packet left), DAO_OVERWRITE (a later
 * frame replaced it: this frame is lost) or DAO_TIMEOUT.
 */
int daoToolsPartNext(daoToolsPartReader *r, double seconds, uint16_t *id, uint32_t *pos, uint32_t *nb,
                     void **frame);

/**
 * @brief Give out the packet table of in (same number of elements): the output of a
 * pixel-wise stage has its input's packets. Cheap when unchanged (call it every frame).
 */
void daoToolsPartCopyLayout(IMAGE *out, IMAGE *in);

/**
 * A real-time stage that can work on its input packet by packet (-P), with its
 * whole-frame computation as it was otherwise. daoToolsPartRun runs the loop: packet
 * by packet while -P is given and the input has a packet table (it may get one, or
 * lose it, while the loop runs), whole frames otherwise.
 */
typedef struct
{
    IMAGE      *in;           /**< the input                                                     */
    int         semNb;        /**< whole frames: semaphore to wait on (DAO_SEM_AUTO)             */
    int         part;         /**< -P given                                                      */
    int64_t     spinNs;       /**< -P <spin_ns>: 0 sleep, -1 spin, N spin then sleep             */
    void       *ctx;          /**< the stage's own data, given to the callbacks                  */
    /** packet mode starts (or the input's table changed): plan, give the outputs their
     *  tables. Not DAO_SUCCESS: whole frames */
    int  (*setup)(void *ctx);
    /** a frame starts (frame: its number). Not DAO_SUCCESS: setup again */
    int  (*frameStart)(void *ctx, uint64_t frame);
    /** packet id of frame `frame` is there: elements pos .. pos + nb - 1 of inFrame */
    void (*packet)(void *ctx, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *inFrame);
    /** every packet of the frame was given: finish and publish the outputs */
    void (*frameEnd)(void *ctx, uint64_t frame);
    /** whole frames: a new frame of the input is there (the computation without -P) */
    void (*whole)(void *ctx);
    /** optional: extra text of the status line */
    const char *(*status)(void *ctx);
} daoToolsPartStage;

/** @brief The -P lines of a program's help (after its own options) */
void daoToolsPartHelp(void);

/**
 * @brief Extract elements pos .. pos + nb - 1 of in by a mask (mask[k] == 1), into out
 * from element outPos on, in order; esize: bytes per element (in and out of the same
 * type). Returns the number of elements written.
 */
uint32_t daoToolsExtractRange(const void *in, size_t esize, const uint32_t *mask, void *out, uint32_t pos,
                              uint32_t nb, uint32_t outPos);

/**
 * @brief daoToolsShmSubstractExtract on elements pos .. pos + nb - 1: out = A - B over
 * the mask (mask[k] == 1), in order from outPos on; float and double divided by norm[0]
 * when normalize. a, b, out: frames of type atype; norm: the norm SHM's values. Returns
 * the number of elements written.
 */
uint32_t daoToolsSubstractExtractRange(const void *a, const void *b, int atype, const uint32_t *mask, void *out,
                                       uint32_t pos, uint32_t nb, uint32_t outPos, int normalize,
                                       const void *norm);

/**
 * Sums over packets in element order: a packet's elements are added once every packet
 * before it was added, so the sum is the one of a loop over the whole frame, bit for
 * bit, whatever the order the packets arrive in.
 */
typedef struct
{
    uint32_t count;           /**< input packets                                  */
    uint32_t next;            /**< first packet not added yet                     */
    uint8_t  done[DAO_PART_MAX];   /**< 1: packet there, not added yet             */
} daoToolsPartInOrder;

/** @brief A frame of in (with a packet table) starts: nothing added */
void daoToolsPartInOrderStart(daoToolsPartInOrder *o, IMAGE *in);
/**
 * @brief Packet id is there: returns in *from, *to the packets to add now, in order
 * ([from, to[, possibly empty; empty ids among them add nothing)
 */
void daoToolsPartInOrderAdd(daoToolsPartInOrder *o, uint16_t id, uint32_t *from, uint32_t *to);

/**
 * @brief daoToolsShmCalibratePws on elements pos .. pos + nb - 1: cal[mask[k]] = in[k] * ff[k]
 * - bg[k] over the mask (mask[k] != -1); daoToolsCalibratePwsFlux adds them to *flux, in order.
 */
void daoToolsCalibratePwsRange(const void *in, int inType, const float *ff, const float *bg, const int32_t *mask,
                               float *cal, uint32_t pos, uint32_t nb);
void daoToolsCalibratePwsFlux(const float *cal, const int32_t *mask, uint32_t pos, uint32_t nb, float *flux);

/** @brief Bytes per element of a _DATATYPE_* type (0: unknown) */
size_t daoToolsTypeSize(int atype);

/**
 * @brief Run the real-time loop of a stage until *end: packet by packet (-P) or by
 * whole frames, as above. Prints the status line once per second.
 */
void daoToolsPartRun(daoToolsPartStage *st, int *end);

/**
 * @brief The packets of an input mapped on an output by a mask (extraction): output
 * element j is input element k for the k-th mask element set (mask == 1, uint32
 * masks), in order. outStart[id] is the first output element of input packet id.
 */
typedef struct
{
    uint32_t  count;          /**< input packets                                  */
    uint32_t *outStart;       /**< count + 1 output offsets                        */
    uint32_t  nOut;           /**< output elements                                 */
} daoToolsPartMaskPlan;

int  daoToolsPartMaskPlanInit(daoToolsPartMaskPlan *p, IMAGE *in, const uint32_t *mask);
void daoToolsPartMaskPlanFree(daoToolsPartMaskPlan *p);
/** @brief Give out a packet table: output packet id = input packet id */
int  daoToolsPartMaskLayout(const daoToolsPartMaskPlan *p, IMAGE *out);

/**
 * Subapertures computed in parts: each one as soon as the input packet holding its
 * last pixel is there, and its outputs announced by groups (packets of the output).
 * A subaperture of nComp outputs stored by component ([x of all][y of all][...]):
 * output packet c * nGroups + g is component c of group g, contiguous.
 */
typedef struct
{
    int       nSuba;
    int       nComp;        /**< outputs per subaperture (x, y, flux: 3)                  */
    uint32_t  nIn;          /**< packets of the input table                               */
    uint32_t *subaStart;    /**< input packet k: subapertures suba[subaStart[k] .. k+1[    */
    int      *suba;
    int       nGroups;      /**< output groups: subapertures groupFirst[g] .. [g+1]-1       */
    int      *groupFirst;
    uint32_t *groupStart;   /**< input packet k completes groups group[groupStart[k] .. k+1[ */
    int      *group;
} daoToolsPartSubaPlan;

/**
 * @brief Plan the subapertures of an input with a packet table: lastPixel[s] is the
 * largest element index subaperture s reads. DAO_SUCCESS or DAO_NOTREADY (no table).
 */
int daoToolsPartSubaPlanInit(daoToolsPartSubaPlan *p, IMAGE *in, const uint64_t *lastPixel, int nSuba,
                             int nComp);
void daoToolsPartSubaPlanFree(daoToolsPartSubaPlan *p);

/** @brief Give the output its packet table (nComp packets per group) */
int daoToolsPartSubaLayout(const daoToolsPartSubaPlan *p, IMAGE *out);

/** @brief Announce the output packets of the groups input packet inPacket completes */
void daoToolsPartSubaAnnounce(const daoToolsPartSubaPlan *p, IMAGE *out, uint32_t inPacket, uint64_t frame);

/**
 * @brief Check an SHM before the loop: its data type (atype, or -1 for any) and that it
 * holds at least minValues values. Exits with an error naming the SHM otherwise, rather
 * than letting the loop read or write past it.
 */
void daoToolsShmCheck(IMAGE *shm, const char *name, int atype, long minValues);

/** @brief The number of values of an SHM (size[0] x size[1] x size[2], unused axes 1). */
long daoToolsShmValues(IMAGE *shm);

void daoToolsLoopStatusInit(daoToolsLoopStatus *st);
void daoToolsLoopStatusStart(daoToolsLoopStatus *st);
void daoToolsLoopStatusEnd(daoToolsLoopStatus *st, const char *fmt, ...);
void daoToolsLoopStatusWait(daoToolsLoopStatus *st);

/**
 * @brief Deprecated: daoThreadSetRtPriority(NULL, priority) (daoThread.h, daoBase), which this
 * calls. Real-time priority for the calling thread; the highest allowed, with a warning, when
 * this user's rtprio limit is below priority. Kept for the programs still calling it.
 */
void daoToolsSetRtPriority(int priority);

/**
 * @brief Append one line to a log file, in
 * "<UTC ISO8601 with milliseconds>Z <errorId> <message>" format, with
 * per-tag throttling and size-capped rotation.
 *
 * Throttling: at most one line is actually written per `errorId` per
 * second. Calls arriving inside that 1-second window only increment an
 * in-memory suppressed-count for that tag; when the window closes and a
 * line is finally written, a trailing " (x<N> suppressed)" is appended to
 * the message if any calls were suppressed while waiting. `errorId` is
 * the throttle key, so callers must pass a stable, unique-per-call-site
 * tag (e.g. "DMRX001", "WFSRXHRT016" -- the established hab convention)
 * rather than a dynamically formatted string -- a dynamic tag creates a
 * new throttle-table entry every call and defeats throttling entirely.
 *
 * The throttle table holds 256 entries; if a process somehow exceeds
 * that many distinct tags, further unknown tags are logged unthrottled
 * (fail open) rather than dropped or crashing.
 *
 * Rotation: before writing, if the target file is already larger than
 * 20MB, it is renamed to "<path>.old" (replacing any previous .old) so a
 * fresh file is started. One old generation is kept; there is no
 * unbounded growth. This applies per file path, so every path passed
 * through this function gets it.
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
int_fast8_t daoLogToFile(const char *fileName, const char *errorId, const char *fmt, ...);

int_fast8_t daoToolsShmCalibrate(IMAGE *inShm,
                                 IMAGE *ffShm,
                                 IMAGE *bgShm,
                                 IMAGE *calShm);

/**
 * @brief Calibrate elements pos .. pos + nb - 1 of a frame: out = (in - bg) * ff, as
 * daoToolsShmCalibrate (float output, bg and ff float) or daoToolsShmCalibrate64 (double
 * output, bg and ff double). in: input frame of type inType (_DATATYPE_*); out: output
 * frame (daoShmWriteFrame) of type outType (_DATATYPE_FLOAT or _DATATYPE_DOUBLE). Publishes
 * nothing.
 */
int_fast8_t daoToolsCalibrateRange(const void *in, int inType, IMAGE *ffShm, IMAGE *bgShm,
                                   void *out, int outType, uint32_t pos, uint32_t nb);

int_fast8_t daoToolsShmCalibrate64(IMAGE *inShm,
                                    IMAGE *ffShm,
                                    IMAGE *bgShm,
                                    IMAGE *calShm);

int_fast8_t daoToolsShmCalibratePws(IMAGE *inShm, 
                                    IMAGE *ffShm,
                                    IMAGE *bgShm, 
                                    IMAGE *maskShm, 
                                    IMAGE *calShm, 
                                    IMAGE *fluxShm);

int_fast8_t daoToolCog(float *img,
                       int height,
                       int width,
                       float *centX,
                       float *centY);
int_fast8_t daoToolsCommandFilter(float *command,
                                  int nbVal,
                                  daoFilterHistory *filterHistory,
                                  float *servoFilter,
                                  float *commandOffset,
                                  float *filteredCommand);
int_fast8_t daoToolsLeakyIntegrator(float *command,
                                     int nbVal,
                                     float leaky,
                                     float gain,
                                     float *commandOffset,
                                     float *filteredCommand);
int_fast8_t daoToolsLeakyIntegratorDouble(double *command,
                                           int nbVal,
                                           double leaky,
                                           double gain,
                                           double *commandOffset,
                                           double *filteredCommand);
int_fast8_t daoToolsLeakyModalIntegrator(float *command,
                                         int nbVal,
                                         float *leaky,
                                         float *gain,
                                         float *commandOffset,
                                         float *filteredCommand);
int_fast8_t daoToolsLeakyModalIntegratorDouble(double *command,
                                              int nbVal,
                                              double *leaky,
                                              double *gain,
                                              double *commandOffset,
                                              double *filteredCommand);

/*
 * OMGI (optimized modal gain integrator): the integrator is daoToolsLeakyModalIntegrator,
 * its gains are fitted on the pseudo open loop, what the sensor would see with the DM flat:
 *
 *     pol(t) = residual(t) - command(t - delay)
 *
 * command(t) is the integrator's output computed from residual(t), applied by the DM
 * `delay` frames later (delay >= 1).
 */
typedef struct
{
    int nbVal;
    int delay;
    long frames;        /**< commands pushed so far        */
    float *command;     /**< the last delay+1 commands, a ring of (delay+1) x nbVal */
} daoToolsPolHistory;

/** @brief Allocate the command history: DAO_SUCCESS, or DAO_ERROR (delay < 1, no memory). */
int_fast8_t daoToolsPolInit(daoToolsPolHistory *h, int nbVal, int delay);
void daoToolsPolFree(daoToolsPolHistory *h);
/**
 * @brief Push command(t) and compute pol(t) from residual(t). Returns 1 when pol was
 * written, 0 for the first `delay` frames (no command old enough yet).
 */
int daoToolsPseudoOpenLoop(daoToolsPolHistory *h, const float *residual,
                           const float *command, float *pol);
/**
 * @brief Replay, on the pseudo open loop pol (nbFrames x nbModes, frame after frame), a
 * leaky integrator with the loop delay, mode by mode:
 *
 *     command(t + delay) = leak * command(t + delay - 1) + gain * (pol(t) - command(t))
 *
 * cost[m]: the mean of (pol(t) - command(t))^2 over t >= skip, the residual it would have
 * left; +INFINITY when the replay diverges. gain: per mode; leak: per mode, NULL for 1.
 * skip is at most nbFrames / 3.
 */
int_fast8_t daoToolsModalGainCost(const float *pol, int nbModes, int nbFrames, int delay,
                                  const float *leak, const float *gain, int skip,
                                  double *cost);
/**
 * @brief The best gain of each mode among gains[nbGains]: the one whose replay
 * (daoToolsModalGainCost) leaves the smallest residual. bestCost (NULL: not wanted) is
 * that residual; when every gain diverged it is +INFINITY and bestGain[m] is left as it was.
 */
int_fast8_t daoToolsModalGainFit(const float *pol, int nbModes, int nbFrames, int delay,
                                 const float *leak, const float *gains, int nbGains,
                                 int skip, float *bestGain, double *bestCost);
/* The centroiders below share two rules, for a subaperture without light:
 *  - no light (nothing above the threshold): its centroid is (0, 0);
 *  - minFlux > 0: a subaperture whose flux (sum of its raw pixels) is below it
 *    gets (0, 0) too -- no information, rather than noise. minFlux <= 0: off.
 * The third output row is that flux, for every centroider. */
int_fast8_t daoCentroidSpots(float * image,
                             int imageSize,
                             float * ref,
                             int boxSize,
                             int nSuba,
                             float threshold,
                             float minFlux,
                             float * cent);
int_fast8_t daoCentroidSpotsList(const float *image, int imageSize, const float *ref, int boxSize, int nSuba,
                                 float threshold, float minFlux, float *cent, const int *list, int n);
int_fast8_t daoCentroidSpotsRelative(float *image,
                                     int imageSizeX,
                                     int imageSizeY,
                                     float *ref,
                                     int boxSize,
                                     int nSuba,
                                     float threshold,
                                     float minFlux,
                                     float *cent);

/* Same arguments and outputs as daoCentroidSpotsRelative, bit for bit, faster */
int_fast8_t daoCentroidSpotsRelativeFast(float *image,
                                         int imageSizeX,
                                         int imageSizeY,
                                         float *ref,
                                         int boxSize,
                                         int nSuba,
                                         float threshold,
                                         float minFlux,
                                         float *cent);

int_fast8_t daoCentroidSpotsRelativeRef(float *image,
                                     int imageSizeX,
                                     int imageSizeY,
                                     float *subApCentre,
                                     float *ref,
                                     int boxSize,
                                     int nSuba,
                                     float threshold,
                                     float minFlux,
                                     float *cent);

/* Largest searchRange daoCentroidSpotsCorrelation accepts: a sanity bound on
 * worst-case real-time compute cost (the function itself never allocates,
 * so this is not a buffer-sizing limit). */
#define DAO_CENTROID_CORR_MAX_SEARCH_RANGE 8

int_fast8_t daoCentroidSpotsCorrelation(float *image,
                                        int imageSizeX,
                                        int imageSizeY,
                                        float *ref,
                                        float *refImage,
                                        int boxSize,
                                        int nSuba,
                                        int searchRange,
                                        float threshold,
                                        float minFlux,
                                        float *cent);

/* ---- Slopes in analysis windows (daoToolsWindows.c): Shack-Hartmann on an extended
 * object, in one direction (a window per sub-aperture) or several (several per
 * sub-aperture, each on another part of the field).
 *
 * The windows are a table, one row of DAO_WINDOW_COLS floats per window: */
#define DAO_WINDOW_X           0   /* centre in the image, pixels (pixel index = coordinate) */
#define DAO_WINDOW_Y           1
#define DAO_WINDOW_WIDTH       2   /* pixels: from round(x) - width/2, round(y) - height/2 */
#define DAO_WINDOW_HEIGHT      3
#define DAO_WINDOW_SEARCH_X    4   /* correlation: shifts tried, -search..+search pixels */
#define DAO_WINDOW_SEARCH_Y    5   /*   (<= DAO_CENTROID_CORR_MAX_SEARCH_RANGE) */
#define DAO_WINDOW_REF_SLOPE_X 6   /* pixels: subtracted from the measured slope */
#define DAO_WINDOW_REF_SLOPE_Y 7
#define DAO_WINDOW_N           8   /* barycentres: the number of values kept (<= 0: all) */
#define DAO_WINDOW_COLS        9
#define DAO_WINDOW_MAX_PIXELS  4096 /* width x height (64 x 64) */

/* how a window's slope is measured */
#define DAO_WINDOWS_CORRELATION            0 /* correlation with its reference image (sum of the
                                                 products: for spots, as daoCentroidSpotsCorrelation),
                                                 then a peak estimator */
#define DAO_WINDOWS_COG                       1 /* centre of gravity of its pixels, relative to its centre */
#define DAO_WINDOWS_CORRELATION_NORMALIZED    2 /* zero-mean normalised correlation (in [-1, 1]): for an
                                                 extended object, where the product peaks towards the
                                                 bright parts of the scene */
/* the peak estimator: of the correlation map, or (COG) of the pixels */
#define DAO_PEAK_MAX                           0 /* correlation: the integer shift of the maximum */
#define DAO_PEAK_PARABOLA                      1 /* correlation: maximum + 3-point parabola per axis */
#define DAO_PEAK_BARYCENTER                    2 /* every value, weighted by itself */
#define DAO_PEAK_BARYCENTER_THRESHOLD          3 /* the N largest values, weighted by themselves */
#define DAO_PEAK_BARYCENTER_THRESHOLD_WEIGHTED 4 /* the N largest, weighted by value minus the
                                                    (N+1)-th largest */
#define DAO_PEAK_BARYCENTER_THRESHOLD_HISTOGRAM 5 /* every value above t, weighted by value - t, with
                                                    t = max - (floor(max - min) - floor(v - min)),
                                                    v the (N+1)-th largest: the threshold of an
                                                    IDL histogram() of unit bins from the
                                                    minimum, counted from the top to N+1;
                                                    ill-conditioned on integer-valued maps:
                                                    see daoToolsWindows.c barycenter() */
#define DAO_PEAK_BARYCENTER_THRESHOLD_FRACTION 6 /* every value, weighted by max(value - t, 0),
                                                    t = f * max, f the window's peak threshold
                                                    (a fraction of the maximum, e.g. 0.9; N
                                                    unused) */

/* Check a window table against the image and the reference stack (refW x refH per
 * window): DAO_ERROR with the reason when a window does not fit (its slopes would be
 * 0) or the estimator does not apply. Call it when the table changes. */
/* The last pixel (index in the image) each window reads, with its search margin: to compute
 * the windows as the packets of a frame come (0 for a window that does not fit) */
void daoCentroidWindowsLastPixel(const float *table, int nWin, int imageSizeX, int imageSizeY, int refW,
                                 int refH, int method, uint64_t *last);
int_fast8_t daoCentroidWindowsCheck(const float *table, int nWin, int imageSizeX, int imageSizeY,
                                    int refW, int refH, int method, int peak);

/* Slopes of nWin windows. refImages: one refW x refH image per window, stacked (window
 * k's rows k*refH ..), its template in the top-left width x height corner (correlation
 * only). Image pixels below threshold count as 0. peakThreshold: one value per window, f of
 * DAO_PEAK_BARYCENTER_THRESHOLD_FRACTION (NULL with another estimator; with it: DAO_ERROR).
 * out (3 * nWin): slope x, slope y (pixels,
 * minus the reference slope), flux (sum of the window's raw pixels). A window with less
 * flux than minFlux (> 0), no light, or that does not fit: slopes 0. The correlation and
 * its maximum / parabola are those of daoCentroidSpotsCorrelation. */
int_fast8_t daoCentroidWindows(const float *image, int imageSizeX, int imageSizeY,
                               const float *table, int nWin, const float *refImages, int refW, int refH,
                               int method, int peak, float threshold, const float *peakThreshold,
                               float minFlux, float *out);

/* The centroiders above for a list of their subapertures / windows only (n of them), the
 * others left as they are: to compute a frame by parts (daoToolsPartSubaPlan) */
int_fast8_t daoCentroidSpotsRelativeList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n);
int_fast8_t daoCentroidSpotsRelativeRefList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* subApCentre,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n);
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
    float* cent, const int *list, int n);
int_fast8_t daoCentroidSpotsRelativeFastList(float* image,
    int imageSizeX,
    int imageSizeY,
    float* ref,
    int boxSize,
    int nSuba,
    float threshold,
    float minFlux,
    float* cent, const int *list, int n);
int_fast8_t daoCentroidWindowsList(const float *image, int imageSizeX, int imageSizeY,
                               const float *table, int nWin, const float *refImages, int refW, int refH,
                               int method, int peak, float threshold, const float *peakThreshold,
                               float minFlux, float *out, const int *list, int n);


/**
 * Blend a centroid-aligned observed window into a persisted reference
 * template stack (exponential moving average), in place. Intended to be
 * called once per frame, *after* this frame's centroids have already been
 * computed and published (by daoCentroidSpotsCorrelation or
 * daoCentroidSpotsCorrelationFFT) -- not on the real-time critical path,
 * since it only affects the *next* frame's reference. alpha <= 0 is a no-op.
 * minFlux > 0: subapertures whose flux (cent's third row) is below it keep
 * their reference (a dark subaperture must not fade its template).
 * See the .c file for the full rationale and the alignment convention used.
 */
void daoCentroidSpotsUpdateReference(const float *image,
                                     int imageSizeX,
                                     int imageSizeY,
                                     const float *ref,
                                     const float *cent,
                                     int boxSize,
                                     int nSuba,
                                     float threshold,
                                     float alpha,
                                     float minFlux,
                                     float *refImageInOut);

void daoCentroidSpotsUpdateReferenceDouble(const double *image,
                                           int imageSizeX,
                                           int imageSizeY,
                                           const double *ref,
                                           const double *cent,
                                           int boxSize,
                                           int nSuba,
                                           double threshold,
                                           double alpha,
                                           double minFlux,
                                           double *refImageInOut);

int_fast8_t daoCentroidPws(float *im, float *slopes,
                           float *slopesRef, int *wfsPixId, int *wfsPixIdMap,
                           float *flux, int nbPix,
                           int imSize, int pupSize);

/* daoCentroidPws in two steps, to compute a frame by parts: d[id], d[pupSize + id] the
 * differences of the 4 quadrants of pupil pixel id (for the ids of list, or all of them
 * when list is NULL); then the slopes from them, the flux known */
void daoCentroidPwsDiff(const float *im, const int *pixId, const int *pixIdMap, int imSize, int pupSize,
                        const int *list, int n, float *d);
void daoCentroidPwsSlopes(const float *d, const int *pixId, int pupSize, const float *flux, int nbPix,
                          const float *slopesRef, float *slopes);

void daoDescrambleOcam2Image(uint8_t img[], int imgRows, int imgCols, uint16_t *img16[],
                             int descrambler[], int descramblerSize, uint16_t output[]);

int_fast8_t daoToolsShmExtract(IMAGE *inShm,
                               IMAGE *maskShm,
                               IMAGE *outShm);

int_fast8_t daoToolsShmSubstractExtractFinalize(IMAGE *inAShm,
                                IMAGE *inBShm,
                                IMAGE *maskShm,
                                IMAGE *outShm,
                                IMAGE *normShm,
                                int normalize);

int_fast8_t daoToolsShmSubstractExtract(IMAGE *inAShm,
                                IMAGE *inBShm,
                                IMAGE *maskShm,
                                IMAGE *outShm,
                                IMAGE *normShm,
                                int normalize);

int_fast8_t daoToolsShmSubstractExtractNorm(IMAGE* inAShm,
                                            IMAGE* inBShm,
                                            IMAGE* maskShm,
                                            IMAGE* outShm);

int_fast8_t daoToolsShmSubstractExtractNormImage(IMAGE* inAShm,
                                            IMAGE* inBShm,
                                            IMAGE* maskShm,
                                            IMAGE* outShm);

/* daoCalIntensityNorm / daoCalIntensity, one frame: calibrate (bg/ff), extract the n
 * valid pixels (lut: their indices in the image, ascending) and normalize, into out[n].
 * The apps and daoCpuPipeline call these: the same results, bit for bit.
 *
 * daoCalIntensityNorm: pack once (again when ff, bg, ref or illumPix change):
 *   w = ff > 0 ? ff : 0 (0 outside illumPix), bgp = bg, refTerm = ref * illum / sum(ref * illum)
 * (sumRef: that sum), then each frame
 *   out = (raw - bgp) * w / sum((raw - bgp) * w) - refTerm
 * using rawf and cal (n floats each) as scratch; returns the sum. */
void daoCalIntensityNormPack(IMAGE *ffShm, IMAGE *bgShm, IMAGE *refShm, IMAGE *illumPixShm,
                             const int *lut, int n, float *w, float *bgp, float *refTerm, float *sumRef);
float daoCalIntensityNormFrame(IMAGE *rawShm, const int *lut, int n, const float *w, const float *bgp,
                               const float *refTerm, float *rawf, float *cal, float *out);
/* daoCalIntensity: out = (cal - ref) / sum(cal * illum) * illum, cal = ff > 0 ? (raw - bg) * ff : 0,
 * the maps read in place; cal and refBuf: n floats of scratch. Returns the sum. */
float daoCalIntensityFrame(IMAGE *rawShm, IMAGE *ffShm, IMAGE *bgShm, IMAGE *refShm, IMAGE *illumPixShm,
                           const int *lut, int n, float *cal, float *refBuf, float *out);

/* The two frames above in steps, to compute a frame by parts: the calibration of the valid
 * pixels lut[k0 .. k1-1] (raw: a frame of type rawType; rawf: scratch, n floats), their sum
 * (strict, in order: by packets in order as on the whole frame), then the normalized outputs */
void daoCalIntensityNormRange(const void *raw, int rawType, const int *lut, int k0, int k1, const float *w,
                              const float *bgp, float *rawf, float *cal);
void daoCalIntensityRange(const void *raw, int rawType, const float *ff, const float *bg, const float *ref,
                          const int *lut, int k0, int k1, float *rawf, float *cal, float *refBuf);
float daoCalIntensitySum(const float *v, const int *lut, const uint32_t *illum, int k0, int k1, float sum);
void daoCalIntensityNormOut(const float *cal, int n, float sum, const float *refTerm, float *out);
void daoCalIntensityOut(const float *cal, const float *refBuf, const int *lut, const uint32_t *illum, int n,
                        float sum, float *out);

/* Enable flush-to-zero / denormals-are-zero on the calling thread. Call once at
 * RT app start-up to avoid subnormal-FP microcode stalls in the hot loop. */
void daoToolsEnableFTZ(void);

int_fast8_t daoToolsShmSubstractExtractDualNorm(IMAGE *inAShm,
                                IMAGE *inBShm,
                                IMAGE *maskShm,
                                IMAGE *outShm,
                                IMAGE *normAShm,
                                IMAGE *normBShm,
                                int normalize);

int_fast8_t daoToolsShmSubstractExtractDualNormFinalize(IMAGE *inAShm,
                                IMAGE *inBShm,
                                IMAGE *maskShm,
                                IMAGE *outShm,
                                IMAGE *normAShm,
                                IMAGE *normBShm,
                                int normalize);

int_fast8_t daoToolsShmSubstractExtractNormA(IMAGE *inAShm,
                                IMAGE *inBShm,
                                IMAGE *maskShm,
                                IMAGE *outShm,
                                IMAGE *normAShm,
                                int normalize);

int_fast8_t daoToolsShmSubstractExtractNormAFinalize(IMAGE *inAShm,
                                IMAGE *inBShm,
                                IMAGE *maskShm,
                                IMAGE *outShm,
                                IMAGE *normAShm,
                                int normalize);

int_fast8_t daoToolsImgNormalize(IMAGE *img);

int_fast8_t daoToolsHighPassFilter(float *H,           
                                   const float *C,  
                                   const float *CPrev,
                                   const float *HPrev,
                                   float fCutoff, 
                                   float fLoop,
                                   int size);

int_fast8_t daoToolsHighPassFilterDouble(double *H,           
                                         const double *C,  
                                         const double *CPrev,
                                         const double *HPrev,
                                         double fCutoff, 
                                         double fLoop,
                                         int size);

int_fast8_t daoDmCombine(IMAGE **imageCube, IMAGE *image, int nbChannel, int nbVal, int removePiston, double clipping);
int_fast8_t daoShmCopyToPosition(IMAGE *imageIn, IMAGE *imageOut, int nbVal, int position, int finalize);

#ifdef __APPLE__

/* Deprecated stand-ins for Linux calls macOS lacks, kept for the programs (other repositories)
 * still calling clock_nanosleep / sched_setscheduler directly. New code: daoThread.h
 * (daoSleepUntilNs, daoThreadSetRtPriority), which needs none of them. */

#include <semaphore.h>
#include <time.h>
#include <unistd.h>

// Define missing constants
#ifndef TIMER_ABSTIME
#define TIMER_ABSTIME 1
#endif

// Fallback for clock_nanosleep
int clock_nanosleep(clockid_t clock_id, int flags, const struct timespec* request, struct timespec* remain);

// Fallback for sched_
#include <sched.h>  // needed for struct sched_param

int sched_setscheduler(pid_t pid, int policy, const struct sched_param* param);

#endif // __APPLE__

/** A real-time program's start: daoProcessRtSetup(rt_priority) (daoThread.h: memory locked,
 *  the calling thread at rt_priority) and denormals flushed to zero (daoToolsEnableFTZ). */
void daoRtSetup(int rt_priority);

#ifdef __cplusplus
}
#endif

#endif
