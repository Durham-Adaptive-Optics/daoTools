/*****************************************************************************
  DAO project
  s.cetre
 *****************************************************************************/

/*==========================================================================*/
#define _GNU_SOURCE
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


char inShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
char ffShmName[DAO_SHM_NAME_LEN];
char bgShmName[DAO_SHM_NAME_LEN];
char calShmName[DAO_SHM_NAME_LEN];

static int   		end     = 0;		           // termination flag
// termination function for SIGINT callback
static void endme(int _a)
{
    (void)_a;
    end = 1;
}

/*--------------------------------------------------------------------------*/
/* Real-time tuning knobs - same pattern already used/validated in daoMvM.c */
static int rtCpu = -1;           /* CPU core to pin the RT thread to (-1 = do not pin) */
static int partMode = 0;         /* -P: packet by packet (daoToolsPartRun) */
static long long partSpinNs = 0; /* -P <spin_ns> */

static void calSetRtAffinity(int cpu)
{
    if (daoThreadPin(NULL, cpu) == DAO_SUCCESS)    /* says why when it cannot */
        daoInfo("RT thread pinned to CPU %d\n", cpu);
}

/*--------------------------------------------------------------------------*/
/* Read one byte of each page of an SHM's data: the pages are mapped in before the
 * first frame, and nothing is written or published. */
static void faultIn(IMAGE *shm)
{
    size_t es;
    switch (shm[0].md[0].atype)
    {
        case _DATATYPE_UINT8: case _DATATYPE_INT8: es = 1; break;
        case _DATATYPE_UINT16: case _DATATYPE_INT16: es = 2; break;
        case _DATATYPE_UINT64: case _DATATYPE_INT64: case _DATATYPE_DOUBLE: es = 8; break;
        default: es = 4; break;
    }
    const volatile char *p = (const volatile char *) shm[0].array.V;
    size_t bytes = (size_t) shm[0].md[0].nelement * es;
    char acc = 0;
    for (size_t i = 0; i < bytes; i += 4096)
        acc ^= p[i];
    if (bytes > 0)
        acc ^= p[bytes - 1];
    (void) acc;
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
    printf("   -C <cpu>         pin the real-time thread to CPU core <cpu>\n");
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage (options must precede -L):\n");
    printf("   -S <input SHM> <flatfield SHM> <background SHM> <output SHM> [-s <semNb>] [-C <cpu>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/shIm.im.shm /tmp/shFf.im.shm /tmp/shBg.im.shm /tmp/shImCal.im.shm -L\n", sArgv0);
    printf("  %s -C 3 -S /tmp/camera_raw.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/camera_cal.im.shm -L\n", sArgv0);
    printf("  %s -P 50000 -C 3 -S /tmp/camera_raw.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/camera_cal.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
/* -P: calibration packet by packet, the output with the input's packets (daoToolsPartRun) */
typedef struct
{
    IMAGE *in, *ff, *bg, *cal;
} CalCtx;

static int calSetup(void *c)
{
    CalCtx *x = c;
    if (x->cal[0].md[0].nelement != x->in[0].md[0].nelement)
    {
        return DAO_ERROR;
    }
    daoToolsPartCopyLayout(x->cal, x->in);           /* readers of the output see its packets */
    return DAO_SUCCESS;
}

static int calFrameStart(void *c, uint64_t frame)
{
    CalCtx *x = c;
    (void)frame;
    daoToolsPartCopyLayout(x->cal, x->in);           /* the output has the input's packets */
    return DAO_SUCCESS;
}

static void calPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    CalCtx *x = c;
    daoToolsCalibrateRange(in, x->in[0].md[0].atype, x->ff, x->bg, daoShmWriteFrame(x->cal), x->cal[0].md[0].atype,
                           pos, nb);
    daoShmAnnouncePart(x->cal, id, frame);
}

static void calFrameEnd(void *c, uint64_t frame)
{
    CalCtx *x = c;
    x->cal[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->cal[0]);
}

static void calWhole(void *c)
{
    CalCtx *x = c;
    x->cal[0].md[0].cnt2 = x->in[0].md[0].cnt2;   // frame ID: the input's frame number
    if (x->cal[0].md[0].atype == _DATATYPE_FLOAT)
    {
        daoToolsShmCalibrate(x->in, x->ff, x->bg, x->cal);
    }
    else
    {
        daoToolsShmCalibrate64(x->in, x->ff, x->bg, x->cal);
    }
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    if (rtCpu >= 0)
        calSetRtAffinity(rtCpu);

    IMAGE *inShm;
    IMAGE *ffShm;
    IMAGE *bgShm;
    IMAGE *calShm;

    inShm = (IMAGE*) malloc(sizeof(IMAGE));
    ffShm = (IMAGE*) malloc(sizeof(IMAGE));
    bgShm = (IMAGE*) malloc(sizeof(IMAGE));
    calShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inShmName, &inShm[0]);
    daoToolsShmOpen(ffShmName, &ffShm[0]);
    daoToolsShmOpen(bgShmName, &bgShm[0]);
    daoToolsShmOpen(calShmName, &calShm[0]);

    daoInfo("Starting loop, %s/%s \n",inShmName, calShmName);
    fflush(stdout);
    usleep(2000000);

    // Fault in the in/ff/bg/cal buffers so the first real frame doesn't pay
    // page-fault jitter (as daoMvM's matrix fault-in before its loop). Read
    // only: a calibration here would publish a frame of the stale image, which
    // the processes already waiting downstream would take for a real one.
    faultIn(inShm);
    faultIn(ffShm);
    faultIn(bgShm);
    faultIn(calShm);


    CalCtx ctx = { .in = inShm, .ff = ffShm, .bg = bgShm, .cal = calShm };
    daoToolsPartStage st = { .in = inShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ctx,
                             .setup = calSetup, .frameStart = calFrameStart, .packet = calPacket,
                             .frameEnd = calFrameEnd, .whole = calWhole };
    daoToolsPartRun(&st, &end);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&inShm);
    daoToolsShmRelease(&ffShm);
    daoToolsShmRelease(&bgShm);
    daoToolsShmRelease(&calShm);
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

    while (argc-- > 0) {
        daoDebug("DecodeArgs: working on '%s'/%d\n",*argv,argc);
        str = *argv++;
        if (str[0] != '-') {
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
                daoToolsArgNameNext(&argc, &argv, str, inShmName, sizeof inShmName);
                daoToolsArgNameNext(&argc, &argv, str, ffShmName, sizeof ffShmName);
                daoToolsArgNameNext(&argc, &argv, str, bgShmName, sizeof bgShmName);
                daoToolsArgNameNext(&argc, &argv, str, calShmName, sizeof calShmName);
                daoInfo("image in         : %s\n", inShmName);
                daoInfo("flat field       : %s\n", ffShmName);
                daoInfo("background       : %s\n", bgShmName);
                daoInfo("calibrated image : %s\n", calShmName);
                break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem     : %d \n", semNb);
                break;
            case 'C':
                rtCpu = daoToolsArgInt(&argc, &argv, str);
                daoInfo("RT thread CPU    : %d \n", rtCpu);
                break;
            case 'P':
                partMode = 1;
                partSpinNs = daoToolsArgInt(&argc, &argv, str);
                daoInfo("packet by packet : spin %lld ns\n", partSpinNs);
                break;
            case 'L':
                        daoInfo("Apply Falt and Background from SHM real time control\n");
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

