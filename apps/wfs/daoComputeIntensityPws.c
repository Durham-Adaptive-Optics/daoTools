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

#include "dao.h"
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

char imShmName[DAO_SHM_NAME_LEN];
char intensityShmName[DAO_SHM_NAME_LEN];
char pixIdShmName[DAO_SHM_NAME_LEN];
char validPixShmName[DAO_SHM_NAME_LEN];
char validSubPixShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own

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
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("   -S <in SHM> <intensity SHM> <valid Pix SHM> <validSubaPix> [-s <semNb>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/wfsImCal.im.shm /tmp/wfsSignal.im.shm /tmp/wfsValidPix.im.shm /tmp/wfsValidSubaPix.im.shm -L\n", sArgv0);
    printf("  %s -s 2 -S /tmp/wfsImCal.im.shm /tmp/wfsSignal.im.shm /tmp/wfsValidPix.im.shm /tmp/wfsValidSubaPix.im.shm -L\n", sArgv0);
    printf("  %s -P 0 -S /tmp/wfsImCal.im.shm /tmp/wfsSignal.im.shm /tmp/wfsValidPix.im.shm /tmp/wfsValidSubaPix.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
/* The steps of a frame, by packets or on the whole frame (the same values): the valid pixels
 * lut[k0 .. k1-1] gathered into g, their sum (strict, in order: daoCalIntensitySum), the
 * outputs */
static void ipwsGather(const float *im, const int *lut, int k0, int k1, float *g)
{
    for (int k = k0; k < k1; k++)
    {
        g[k] = im[lut[k]];
    }
}

static void ipwsOut(const float *g, const int *lut, const uint32_t *validSub, int n, float sum, float *out)
{
    for (int k = 0; k < n; k++)
    {
        out[k] = g[k] / sum * validSub[lut[k]];
    }
}

/* -P: the valid pixels of each packet as soon as it is there, their sum in pixel order,
 * the outputs at the end (daoToolsPartRun) */
typedef struct
{
    IMAGE *im, *out, *validSub;
    int *lut, n;
    float *g;
    uint32_t *lutStart, count;
    daoToolsPartInOrder order;
    float sum;
} IpwsCtx;

static int ipwsSetup(void *c)
{
    IpwsCtx *x = c;
    free(x->lutStart);
    x->count = x->im[0].md[0].partCount;
    x->lutStart = malloc(sizeof(uint32_t) * (x->count + 1));
    int i = 0;
    for (uint32_t p = 0; p <= x->count; p++)
    {
        while (i < x->n && (uint32_t)x->lut[i] < x->im[0].md[0].partStart[p])
        {
            i++;
        }
        x->lutStart[p] = (uint32_t)i;
    }
    return DAO_SUCCESS;
}

static int ipwsFrameStart(void *c, uint64_t frame)
{
    IpwsCtx *x = c;
    (void)frame;
    daoToolsPartInOrderStart(&x->order, x->im);
    x->sum = 0.0f;
    return DAO_SUCCESS;
}

static void ipwsPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    IpwsCtx *x = c;
    uint32_t from, to;
    (void)frame; (void)pos; (void)nb;
    if (id >= x->count)
    {
        return;
    }
    ipwsGather((const float *)in, x->lut, (int)x->lutStart[id], (int)x->lutStart[id + 1], x->g);
    daoToolsPartInOrderAdd(&x->order, id, &from, &to);
    for (uint32_t p = from; p < to; p++)
    {
        x->sum = daoCalIntensitySum(x->g, x->lut, x->validSub[0].array.UI32, (int)x->lutStart[p],
                                    (int)x->lutStart[p + 1], x->sum);
    }
}

static void ipwsFrameEnd(void *c, uint64_t frame)
{
    IpwsCtx *x = c;
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    ipwsOut(x->g, x->lut, x->validSub[0].array.UI32, x->n, x->sum, (float *)daoShmWriteFrame(x->out));
    daoShmSetDataPartFinalize(&x->out[0]);
}

static void ipwsWhole(void *c)
{
    IpwsCtx *x = c;
    x->out[0].md[0].cnt2 = x->im[0].md[0].cnt2;
    ipwsGather(x->im[0].array.F, x->lut, 0, x->n, x->g);
    x->sum = daoCalIntensitySum(x->g, x->lut, x->validSub[0].array.UI32, 0, x->n, 0.0f);
    ipwsOut(x->g, x->lut, x->validSub[0].array.UI32, x->n, x->sum, x->out[0].array.F);
    daoShmSetDataPartFinalize(&x->out[0]);
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    daoInfo("Starting loop, %s -> %s \n", imShmName, intensityShmName);
    IMAGE *imShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *intensityShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *validPixShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *validSubPixShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(imShmName, &imShm[0]);
    daoToolsShmOpen(intensityShmName, &intensityShm[0]);
    daoToolsShmOpen(validPixShmName, &validPixShm[0]);
    daoToolsShmOpen(validSubPixShmName, &validSubPixShm[0]);

    int validPixSize = validPixShm[0].md[0].size[0] * validPixShm[0].md[0].size[1];

    int i;
    // Compute number of valid pixels
    int validPixSum = 0;
    for (i = 0; i < validPixSize; i++)
    {
        if (validPixShm[0].array.UI32[i] == 1)
        {
            validPixSum++;
        }
    }
    daoInfo("Detected %d valid pixels\n", validPixSum);

    // Create a LUT
    int lut[validPixSum];
    int k=0;
    for (i = 0; i < validPixSize; i++)
    {
        if (validPixShm[0].array.UI32[i] == 1)
        {
            lut[k] = i;
            k++;
        }
    }
    float sum = 0;

    IpwsCtx ictx = { .im = imShm, .out = intensityShm, .validSub = validSubPixShm, .lut = lut, .n = validPixSum };
    ictx.g = malloc(sizeof(float) * (validPixSum > 0 ? validPixSum : 1));
    daoToolsPartStage st = { .in = imShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ictx,
                             .setup = ipwsSetup, .frameStart = ipwsFrameStart, .packet = ipwsPacket,
                             .frameEnd = ipwsFrameEnd, .whole = ipwsWhole };
    (void)sum;
    daoToolsPartRun(&st, &end);
    free(ictx.lutStart);
    free(ictx.g);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&imShm);
    daoToolsShmRelease(&intensityShm);
    daoToolsShmRelease(&validPixShm);
    daoToolsShmRelease(&validSubPixShm);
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
                break;
            case 'S':
                        daoInfo("real time control\n");
                        daoToolsArgNameNext(&argc, &argv, str, imShmName, sizeof imShmName);
                        daoToolsArgNameNext(&argc, &argv, str, intensityShmName, sizeof intensityShmName);
                        daoToolsArgNameNext(&argc, &argv, str, validPixShmName, sizeof validPixShmName);
                        daoToolsArgNameNext(&argc, &argv, str, validSubPixShmName, sizeof validSubPixShmName);
                        daoInfo("imShmName = %s\n", imShmName);
                        daoInfo("intensityShmName = %s\n", intensityShmName);
                        daoInfo("validPixShmName = %s\n", validPixShmName);
                        daoInfo("validSubPixShmName = %s\n", validSubPixShmName);
                        break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem       = %d \n", semNb);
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

    if (argc < 2)
    {                    /* nothing to do: say how */
        ShowHelp();
        return 1;
    }

    DecodeArgs(argc,argv);

    return(sExit);
}
/*==========================================================================*/

