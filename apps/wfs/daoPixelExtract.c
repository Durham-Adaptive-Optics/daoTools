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
char maskShmName[DAO_SHM_NAME_LEN];
char extractShmName[DAO_SHM_NAME_LEN];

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
    printf("   -S <input SHM> <mask SHM> <extract SHM> [-s <semNb>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/wfsImCal.im.shm /tmp/wfsPup.im.shm /tmp/wfsSignal.im.shm -L\n", sArgv0);
    printf("  %s -s 2 -S /tmp/wfsImCal.im.shm /tmp/wfsPup.im.shm /tmp/wfsSignal.im.shm -L\n", sArgv0);
    printf("  %s -P 0 -S /tmp/wfsImCal.im.shm /tmp/wfsPup.im.shm /tmp/wfsSignal.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
/* -P: the extraction packet by packet (daoToolsPartRun) */
typedef struct
{
    IMAGE *in, *mask, *out;
    daoToolsPartMaskPlan plan;
    uint64_t maskCnt0;
    size_t esize;
} ExtractCtx;

static int extractSetup(void *c)
{
    ExtractCtx *x = c;
    daoToolsPartMaskPlanFree(&x->plan);
    x->maskCnt0 = x->mask[0].md[0].cnt0;
    x->esize = daoToolsTypeSize(x->in[0].md[0].atype);
    if (x->esize == 0 || x->out[0].md[0].atype != x->in[0].md[0].atype
        || daoToolsPartMaskPlanInit(&x->plan, x->in, x->mask[0].array.UI32) != DAO_SUCCESS)
    {
        return DAO_ERROR;
    }
    return daoToolsPartMaskLayout(&x->plan, x->out);   /* output packet id = input packet id */
}

static int extractFrameStart(void *c, uint64_t frame)
{
    ExtractCtx *x = c;
    (void)frame;
    return x->mask[0].md[0].cnt0 == x->maskCnt0 ? DAO_SUCCESS : DAO_ERROR;   /* new mask: plan again */
}

static void extractPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    ExtractCtx *x = c;
    daoToolsExtractRange(in, x->esize, x->mask[0].array.UI32, daoShmWriteFrame(x->out), pos, nb,
                         x->plan.outStart[id]);
    daoShmAnnouncePart(x->out, id, frame);
}

static void extractFrameEnd(void *c, uint64_t frame)
{
    ExtractCtx *x = c;
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->out[0]);
}

static void extractWhole(void *c)
{
    ExtractCtx *x = c;
    daoToolsShmExtract(x->in, x->mask, x->out);
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session
    IMAGE *inShm;
    IMAGE *maskShm;
    IMAGE *extractShm;

    inShm = (IMAGE*) malloc(sizeof(IMAGE));
    maskShm = (IMAGE*) malloc(sizeof(IMAGE));
    extractShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inShmName, &inShm[0]);
    daoToolsShmOpen(maskShmName, &maskShm[0]);
    daoToolsShmOpen(extractShmName, &extractShm[0]);

    daoInfo("Starting loop, %s/%s \n",inShmName, extractShmName);
    fflush(stdout);
    usleep(2000000);
    ExtractCtx ctx = { .in = inShm, .mask = maskShm, .out = extractShm };
    daoToolsPartStage st = { .in = inShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ctx,
                             .setup = extractSetup, .frameStart = extractFrameStart, .packet = extractPacket,
                             .frameEnd = extractFrameEnd, .whole = extractWhole };
    daoToolsPartRun(&st, &end);
    daoToolsPartMaskPlanFree(&ctx.plan);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&inShm);
    daoToolsShmRelease(&maskShm);
    daoToolsShmRelease(&extractShm);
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

        switch (str[1]) 
        {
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
                daoToolsArgNameNext(&argc, &argv, str, maskShmName, sizeof maskShmName);
                daoToolsArgNameNext(&argc, &argv, str, extractShmName, sizeof extractShmName);
                daoInfo("image in         : %s\n", inShmName);
                daoInfo("mask             : %s\n", maskShmName);
                daoInfo("extracted image  : %s\n", extractShmName);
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
                        daoInfo("Extract SHM real time control\n");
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

