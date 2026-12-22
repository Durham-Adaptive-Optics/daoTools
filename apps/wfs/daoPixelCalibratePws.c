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


char inShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
char ffShmName[DAO_SHM_NAME_LEN];
char bgShmName[DAO_SHM_NAME_LEN];
char maskShmName[DAO_SHM_NAME_LEN];
char calShmName[DAO_SHM_NAME_LEN];
char fluxShmName[DAO_SHM_NAME_LEN];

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
    printf("   -S <input SHM> <flatfield SHM> <background SHM> <mask SHM> <cal SHM> <flux SHM> [-s <semNb>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/wfsIm.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/wfsPup.im.shm /tmp/wfsImCal.im.shm /tmp/wfsFlux.im.shm -L\n", sArgv0);
    printf("  %s -s 2 -S /tmp/wfsIm.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/wfsPup.im.shm /tmp/wfsImCal.im.shm /tmp/wfsFlux.im.shm -L\n", sArgv0);
    printf("  %s -P 0 -S /tmp/wfsIm.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/wfsPup.im.shm /tmp/wfsImCal.im.shm /tmp/wfsFlux.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
/* -P: calibration packet by packet, the flux added in element order (daoToolsPartRun) */
typedef struct
{
    IMAGE *in, *ff, *bg, *mask, *cal, *flux;
    daoToolsPartInOrder order;
} CalPwsCtx;

static int calPwsFrameStart(void *c, uint64_t frame)
{
    CalPwsCtx *x = c;
    (void)frame;
    daoToolsPartInOrderStart(&x->order, x->in);
    return DAO_SUCCESS;
}

static void calPwsPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    CalPwsCtx *x = c;
    uint32_t from, to, p, ppos, pnb;
    (void)frame;
    float *cal = (float *)daoShmWriteFrame(x->cal);
    daoToolsCalibratePwsRange(in, x->in[0].md[0].atype, x->ff[0].array.F, x->bg[0].array.F, x->mask[0].array.SI32,
                              cal, pos, nb);
    daoToolsPartInOrderAdd(&x->order, id, &from, &to);
    for (p = from; p < to; p++)
    {
        if (daoShmGetPartRange(x->in, (uint16_t)p, &ppos, &pnb) == DAO_SUCCESS)
        {
            daoToolsCalibratePwsFlux(cal, x->mask[0].array.SI32, ppos, pnb, &x->flux[0].array.F[0]);
        }
    }
}

static void calPwsFrameEnd(void *c, uint64_t frame)
{
    CalPwsCtx *x = c;
    x->cal[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->cal[0]);
}

static void calPwsWhole(void *c)
{
    CalPwsCtx *x = c;
    daoToolsShmCalibratePws(x->in, x->ff, x->bg, x->mask, x->cal, x->flux);
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    IMAGE *inShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *ffShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *bgShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *maskShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *calShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *fluxShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inShmName, &inShm[0]);
    daoToolsShmOpen(ffShmName, &ffShm[0]);
    daoToolsShmOpen(bgShmName, &bgShm[0]);
    daoToolsShmOpen(maskShmName, &maskShm[0]);
    daoToolsShmOpen(calShmName, &calShm[0]);
    daoToolsShmOpen(fluxShmName, &fluxShm[0]);

    daoInfo("Starting loop, %s/%s \n",inShmName, calShmName);
    fflush(stdout);
    usleep(2000000);
    CalPwsCtx ctx = { .in = inShm, .ff = ffShm, .bg = bgShm, .mask = maskShm, .cal = calShm, .flux = fluxShm };
    daoToolsPartStage st = { .in = inShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ctx,
                             .frameStart = calPwsFrameStart, .packet = calPwsPacket, .frameEnd = calPwsFrameEnd,
                             .whole = calPwsWhole };
    daoToolsPartRun(&st, &end);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&inShm);
    daoToolsShmRelease(&ffShm);
    daoToolsShmRelease(&bgShm);
    daoToolsShmRelease(&maskShm);
    daoToolsShmRelease(&calShm);
    daoToolsShmRelease(&fluxShm);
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
            case 'S':
                daoToolsArgNameNext(&argc, &argv, str, inShmName, sizeof inShmName);
                daoToolsArgNameNext(&argc, &argv, str, ffShmName, sizeof ffShmName);
                daoToolsArgNameNext(&argc, &argv, str, bgShmName, sizeof bgShmName);
                daoToolsArgNameNext(&argc, &argv, str, maskShmName, sizeof maskShmName);
                daoToolsArgNameNext(&argc, &argv, str, calShmName, sizeof calShmName);
                daoToolsArgNameNext(&argc, &argv, str, fluxShmName, sizeof fluxShmName);
                daoInfo("image in         : %s\n", inShmName);
                daoInfo("flat field       : %s\n", ffShmName);
                daoInfo("background       : %s\n", bgShmName);
                daoInfo("mask             : %s\n", maskShmName);
                daoInfo("calibrated image : %s\n", calShmName);
                daoInfo("flux             : %s\n", fluxShmName);
                break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem     : %d \n", semNb);
                break;
            case 'P':
                partMode = 1;
                partSpinNs = daoToolsArgInt(&argc, &argv, str);
                daoInfo("packet by packet: spin %lld ns\n", partSpinNs);
                break;
            case 'L':
                        daoInfo("Apply Falt and Background from SHM of PWFS real time control\n");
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

