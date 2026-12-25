/*****************************************************************************
  DAO project
  s.cetre
 *****************************************************************************/

/*==========================================================================*/
#include <stdio.h>
#include <stdarg.h>
#include <stdlib.h>
#include <unistd.h>
#include <string.h>
#include <math.h>
#include <semaphore.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <ctype.h>
#include <time.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <limits.h>
#include <sys/file.h>
#include <errno.h>
#include <semaphore.h>
#include <sys/time.h>

#include "daoTools.h"

/*==========================================================================*/
static int	sExit=0;						/* program exit code */

//Need to install process with setuid.  Then, so you aren't running privileged all the time do this:
uid_t euid_real;
uid_t euid_called;
uid_t suid;

struct timespec tnow;
double tnowdouble;
double tlastupdatedouble;

char ocamRawShmName[DAO_SHM_NAME_LEN];
char ocamShmName[DAO_SHM_NAME_LEN];
char lutShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
int binning = 1; // binning factor, default is 1 (no binning)

static int   		end     = 0;		           // termination flag
static int partMode = 0;         /* -P: packet by packet (daoToolsPartRun) */
static long long partSpinNs = 0; /* -P <spin_ns> */
// termination function for SIGINT callback
static void endme(int _a)
{
    (void)_a;
    end = 1;
}

/*--------------------------------------------------------------------------*/
static char	*sArgv0=NULL;					/* name of executable */

static void ShowHelp(void)
{
    printf("%s of " __DATE__ " at " __TIME__ "\n", sArgv0);
    printf("   arguments:\n");
    printf("   -h, --help       display this message and exit\n");
    printf("   -d <level>       log level: 0 warnings and errors (default), 1 info, 2 debug, 3 trace\n");
    printf("   -S               list of SHM (full path separated by space)\n");
    printf("   -s <semNb>       a fixed semaphore to wait on (default: one of its own)\n");
    printf("   -b               binning\n");
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("   -S <ocamRaw SHM> <ocamShm SHM> <lut SHM> [-s <semNb>] -b <binning> [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/ocamRaw.im.shm /tmp/ocam.im.shm /tmp/ocamLut.im.shm -b 1 -L\n", sArgv0);
    printf("  %s -S /tmp/ocamRaw.im.shm /tmp/ocam.im.shm /tmp/ocamLutBin2.im.shm -b 2 -s 1 -L\n", sArgv0);
    printf("  %s -P 0 -S /tmp/ocamRaw.im.shm /tmp/ocam.im.shm /tmp/ocamLut.im.shm -b 1 -L\n", sArgv0);
}
#define IMG_WIDTH 1056
#define IMG_HEIGHT_BINNED 62
#define HALF_WIDTH (IMG_WIDTH / 2)  // 528
#define BATCH_SIZE (14400 / 2)      // 7200
#define BINNING_OFFSET (57600 - 14400) // 43200
/*--------------------------------------------------------------------------*/
/* -P: each output pixel as soon as the packet holding its raw sample is there, the
 * image published at the end of the frame (daoToolsPartRun, daoToolsPartSubaPlan) */
typedef struct
{
    IMAGE *raw, *out, *lut;
    int binning, n;                 /* n: output pixels (binning 2: pairs) */
    const int *srcOffset;
    daoToolsPartSubaPlan plan;
} OcamCtx;

static int ocamSetup(void *c)
{
    OcamCtx *x = c;
    daoToolsPartSubaPlanFree(&x->plan);
    const int32_t *lut = x->lut[0].array.SI32;
    uint64_t *last = malloc(sizeof(uint64_t) * x->n);
    for (int i = 0; i < x->n; i++)
    {
        /* the last byte of its 16-bit sample(s) */
        if (x->binning == 2)
        {
            uint64_t a = (uint64_t)lut[i * 2] * 2 + 1, b = (uint64_t)lut[i * 2 + BINNING_OFFSET] * 2 + 1;
            last[i] = a > b ? a : b;
        }
        else
        {
            last[i] = (uint64_t)x->srcOffset[i] + 1;
        }
    }
    int r = daoToolsPartSubaPlanInit(&x->plan, x->raw, last, x->n, 1);
    free(last);
    return r;
}

static void ocamPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    OcamCtx *x = c;
    (void)frame; (void)pos; (void)nb;
    if (id >= x->plan.nIn)
    {
        return;
    }
    const uint8_t *src = (const uint8_t *)in;
    uint16_t *dst = (uint16_t *)daoShmWriteFrame(x->out);
    const int *list = x->plan.suba + x->plan.subaStart[id];
    const int n = (int)(x->plan.subaStart[id + 1] - x->plan.subaStart[id]);
    if (x->binning == 2)
    {
        const int32_t *lut = x->lut[0].array.SI32;
        for (int j = 0; j < n; j++)
        {
            const int i = list[j];
            int idxA = lut[i * 2] * 2;
            int idxB = lut[i * 2 + BINNING_OFFSET] * 2;
            dst[i] = (src[idxA + 1] << 8) | src[idxA];
            dst[BATCH_SIZE + i] = (src[idxB + 1] << 8) | src[idxB];
        }
    }
    else
    {
        for (int j = 0; j < n; j++)
        {
            const int i = list[j];
            int off = x->srcOffset[i];
            dst[i] = (src[off + 1] << 8) + src[off];
        }
    }
}

static void ocamFrameEnd(void *c, uint64_t frame)
{
    OcamCtx *x = c;
    if (x->binning == 2)
    {
        uint16_t *dst = (uint16_t *)daoShmWriteFrame(x->out);
        memset(&dst[14400], 0, (240 * 240 - 14400) * sizeof(uint16_t));   /* the rest of the 240x240 image */
    }
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->out[0]);
}

static void ocamWhole(void *c)
{
    OcamCtx *x = c;
    x->out[0].md[0].cnt2 = x->raw[0].md[0].cnt2;   // frame ID: the input's frame number
    if (x->binning == 2)
    {
        uint8_t  *src = x->raw[0].array.UI8;
        uint16_t *dst = x->out[0].array.UI16;
        int32_t *lut = x->lut[0].array.SI32;

        // Gather straight from the raw bytes using the LUT-selected 16-bit sample
        // index (2x it to get the byte pair). Only reconstructs the BATCH_SIZE*2
        // samples actually used, instead of the whole-frame intermediate buffer.
        for (int i = 0; i < BATCH_SIZE; i++)
        {
            int idxA = lut[i * 2] * 2;
            int idxB = lut[i * 2 + BINNING_OFFSET] * 2;
            dst[i] = (src[idxA + 1] << 8) | src[idxA];
            dst[BATCH_SIZE + i] = (src[idxB + 1] << 8) | src[idxB];
        }

        // Zero the rest of the 240x240 image
        memset(&dst[14400], 0, (240 * 240 - 14400) * sizeof(uint16_t));
    }
    else
    {
        // Process the scrambled image directly to unscrambled image
        uint8_t *src = x->raw[0].array.UI8;
        uint16_t *dst = x->out[0].array.UI16;
        for (int i = 0; i < x->n; i++)
        {
            int off = x->srcOffset[i];
            dst[i] = (src[off + 1] << 8) + src[off];
        }
    }
    daoShmSetDataPartFinalize(&x->out[0]);
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    daoInfo("Starting loop, %s -> %s using %s \n", ocamRawShmName, ocamShmName, lutShmName);
    fflush(stdout);
    IMAGE *ocamRawShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *ocamShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *lutShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(ocamRawShmName, &ocamRawShm[0]);
    daoToolsShmOpen(ocamShmName, &ocamShm[0]);
    daoToolsShmOpen(lutShmName, &lutShm[0]);

    int imgWidth = ocamRawShm[0].md[0].size[0];
    int unscrambledSize = ocamShm[0].md[0].size[0] * ocamShm[0].md[0].size[1];

    // lutShm is only ever loaded once above and never re-read inside the loop, so the
    // scrambled_index -> raw byte offset mapping is constant for the life of this loop.
    // Precompute it once instead of doing a division and a modulo per pixel per frame.
    int *srcOffset = NULL;
    if (binning != 2)
    {
        srcOffset = (int*) malloc(sizeof(int) * unscrambledSize);
        for (int i = 0; i < unscrambledSize; i++)
        {
            int scrambled_index = lutShm[0].array.SI32[i];
            int y = scrambled_index / (imgWidth / 2);
            int x = (scrambled_index % (imgWidth / 2)) * 2;
            srcOffset[i] = y * imgWidth + x;
        }
    }

    OcamCtx octx = { .raw = ocamRawShm, .out = ocamShm, .lut = lutShm, .binning = binning,
                     .n = binning == 2 ? BATCH_SIZE : unscrambledSize, .srcOffset = srcOffset };
    daoToolsPartStage st = { .in = ocamRawShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs,
                             .ctx = &octx, .setup = ocamSetup, .packet = ocamPacket, .frameEnd = ocamFrameEnd,
                             .whole = ocamWhole };
    daoToolsPartRun(&st, &end);
    daoToolsPartSubaPlanFree(&octx.plan);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&ocamRawShm);
    daoToolsShmRelease(&ocamShm);
    daoToolsShmRelease(&lutShm);
    return 0;
}

/**
 *	Parse the input arguments.
 */
static void DecodeArgs(int argc, char **argv)
{
    char	*str;
    int a1;

    argv += 1;	argc -= 1;					/* skip program name */

    while (argc-- > 0) 
    {
        daoDebug("DecodeArgs: working on '%s'/%d\n",*argv,argc);
        str = *argv++;
        if (str[0] != '-') 
        {
            daoError("Do not know arg '%s'\n",str);
            ShowHelp();
            exit(1);
        }

        switch (str[1]) {
            case 'h':	
                        ShowHelp();
                         exit(0);
            case 'd':
                daoLogLevel = daoToolsArgInt(&argc, &argv, str);
                break;
            case 'l':
                daoInfo("%s\n", daoToolsArgValue(&argc, &argv, str));
                break;
            case 'u':
                a1 = daoToolsArgInt(&argc, &argv, str);
                daoDebug("will sleep for %d usec\n", a1);
                (void)usleep(a1);
                break;
            case 'S':
                        daoInfo("Simple filter from SHM real time control\n");
                        daoToolsArgNameNext(&argc, &argv, str, ocamRawShmName, sizeof ocamRawShmName);
                        daoToolsArgNameNext(&argc, &argv, str, ocamShmName, sizeof ocamShmName);
                        daoToolsArgNameNext(&argc, &argv, str, lutShmName, sizeof lutShmName);
                        daoInfo("ocamRawShmName = %s\n", ocamRawShmName);
                        daoInfo("ocamShmName = %s\n", ocamShmName);
                        daoInfo("lutShmName = %s\n", lutShmName);
                        break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem       = %d \n", semNb);
                break;
            case 'b':
                binning = daoToolsArgInt(&argc, &argv, str);
                daoInfo("binning       = %d \n", binning);
                break;
            case 'P':
                partMode = 1;
                partSpinNs = daoToolsArgInt(&argc, &argv, str);
                daoInfo("packet by packet: spin %lld ns\n", partSpinNs);
                break;
            case 'L':
                if (realTimeLoop() != 0)         /* could not start, or failed (see above) */
                {
                    exit(EXIT_FAILURE);
                }
                        break;
            default:
                        daoError("Do not know arg '%s'\n",str);
                        ShowHelp();
                        exit(2);
        }
    }

    return;
}

/*==========================================================================*/
int main(int argc, char **argv)
    /*
     **	Fetch the arguments and do what is requested
     */
{
    sArgv0 = *argv;
    if (daoToolsHelpRequested(argc, argv))
    {                    /* -h / --help: only the help, before RT priority or SHMs */
        ShowHelp();
        return 0;
    }

    // r = seteuid(euid_called); //This goes up to maximum privileges
    daoThreadSetRtPriority(NULL, 93); //any number from 0-99; falls back + warns if not permitted
    // r = seteuid(euid_real);//Go back to normal privileges

    // Lock the address space in RAM: a page fault inside the loop is unbounded jitter.
    daoMemLock();

    if (argc < 2)
    {                    /* nothing to do: say how */
        ShowHelp();
        return 1;
    }

    DecodeArgs(argc,argv);

    return(sExit);
}
/*==========================================================================*/

