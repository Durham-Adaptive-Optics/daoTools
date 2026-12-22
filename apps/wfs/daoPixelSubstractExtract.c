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

int normalizeFlag = 0;   // 0 = no normalization, 1 = normalize output
char inAShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
char inBShmName[DAO_SHM_NAME_LEN];
char maskShmName[DAO_SHM_NAME_LEN];
char extractShmName[DAO_SHM_NAME_LEN];
char normShmName[DAO_SHM_NAME_LEN];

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
    printf("   -N               normalize output image\n");
    printf("   -S               list of SHM (full path separated by space)\n");
    printf("   -s <semNb>       a fixed semaphore to wait on (default: one of its own)\n");
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("   -S <input A SHM> <input B SHM> <mask SHM> <extract SHM> <norm SHM> [-s <semNb>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/wfsImCal.im.shm /tmp/wfsRef.im.shm /tmp/wfsPup.im.shm /tmp/wfsSignal.im.shm /tmp/wfsNorm.im.shm -L\n", sArgv0);
    printf("  %s -N -S /tmp/wfsImCal.im.shm /tmp/wfsRef.im.shm /tmp/wfsPup.im.shm /tmp/wfsSignal.im.shm /tmp/wfsNorm.im.shm -L\n", sArgv0);
    printf("  %s -P 0 -N -S /tmp/wfsImCal.im.shm /tmp/wfsRef.im.shm /tmp/wfsPup.im.shm /tmp/wfsSignal.im.shm /tmp/wfsNorm.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
static const char *subExtStatus(IMAGE *out, int nbValue, char *buf, size_t n)
{
    float sum = 0.0f;                               /* total flux, for the status line */
    for (int k = 0; k < nbValue; k++)
    {
        sum += out[0].array.F[k];
    }
    snprintf(buf, n, ", total flux %g", sum);
    return buf;
}

/* -P: (A - B) over the mask, packet by packet (daoToolsPartRun) */
typedef struct
{
    IMAGE *a, *b, *mask, *out, *norm;
    int normalize, nbValue;
    daoToolsPartMaskPlan plan;
    uint64_t maskCnt0;
    char status[64];
} SubExtCtx;

static int subExtSetup(void *c)
{
    SubExtCtx *x = c;
    daoToolsPartMaskPlanFree(&x->plan);
    x->maskCnt0 = x->mask[0].md[0].cnt0;
    if (x->a[0].md[0].atype != x->b[0].md[0].atype || x->out[0].md[0].atype != x->a[0].md[0].atype
        || x->a[0].md[0].nelement != x->b[0].md[0].nelement
        || daoToolsPartMaskPlanInit(&x->plan, x->a, x->mask[0].array.UI32) != DAO_SUCCESS)
    {
        return DAO_ERROR;
    }
    return daoToolsPartMaskLayout(&x->plan, x->out);   /* output packet id = input packet id */
}

static int subExtFrameStart(void *c, uint64_t frame)
{
    SubExtCtx *x = c;
    (void)frame;
    return x->mask[0].md[0].cnt0 == x->maskCnt0 ? DAO_SUCCESS : DAO_ERROR;   /* new mask: plan again */
}

static void subExtPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    SubExtCtx *x = c;
    daoToolsSubstractExtractRange(in, x->b[0].array.V, x->a[0].md[0].atype, x->mask[0].array.UI32,
                                  daoShmWriteFrame(x->out), pos, nb, x->plan.outStart[id], x->normalize,
                                  x->norm[0].array.V);
    daoShmAnnouncePart(x->out, id, frame);
}

static void subExtFrameEnd(void *c, uint64_t frame)
{
    SubExtCtx *x = c;
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->out[0]);
}

static void subExtWhole(void *c)
{
    SubExtCtx *x = c;
    daoToolsShmSubstractExtractFinalize(x->a, x->b, x->mask, x->out, x->norm, x->normalize);
}

static const char *subExtStatusCb(void *c)
{
    SubExtCtx *x = c;
    return subExtStatus(x->out, x->nbValue, x->status, sizeof x->status);
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session
    IMAGE *inAShm;
    IMAGE *inBShm;
    IMAGE *maskShm;
    IMAGE *extractShm;
    IMAGE *normShm;

    inAShm = (IMAGE*) malloc(sizeof(IMAGE));
    inBShm = (IMAGE*) malloc(sizeof(IMAGE));
    maskShm = (IMAGE*) malloc(sizeof(IMAGE));
    extractShm = (IMAGE*) malloc(sizeof(IMAGE));
    normShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inAShmName, &inAShm[0]);
    daoToolsShmOpen(inBShmName, &inBShm[0]);
    daoToolsShmOpen(maskShmName, &maskShm[0]);
    daoToolsShmOpen(extractShmName, &extractShm[0]);
    daoToolsShmOpen(normShmName, &normShm[0]);

    daoInfo("Starting loop, (%s - %s) (%s) -> %s \n",inAShmName, inBShmName, maskShmName, extractShmName);
    fflush(stdout);
    int nbValue = extractShm[0].md[0].size[0]*extractShm[0].md[0].size[1];
    int k=0;
    usleep(2000000);
    SubExtCtx ctx = { .a = inAShm, .b = inBShm, .mask = maskShm, .out = extractShm, .norm = normShm,
                      .normalize = normalizeFlag, .nbValue = nbValue };
    daoToolsPartStage st = { .in = inAShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ctx,
                             .setup = subExtSetup, .frameStart = subExtFrameStart, .packet = subExtPacket,
                             .frameEnd = subExtFrameEnd, .whole = subExtWhole, .status = subExtStatusCb };
    (void)k;
    daoToolsPartRun(&st, &end);
    daoToolsPartMaskPlanFree(&ctx.plan);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&inAShm);
    daoToolsShmRelease(&inBShm);
    daoToolsShmRelease(&maskShm);
    daoToolsShmRelease(&extractShm);
    daoToolsShmRelease(&normShm);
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
            case 'N':
                        normalizeFlag = 1;
                        daoInfo("Output normalization ENABLED\n");
                        break;
            case 'S':
                daoToolsArgNameNext(&argc, &argv, str, inAShmName, sizeof inAShmName);
                daoToolsArgNameNext(&argc, &argv, str, inBShmName, sizeof inBShmName);
                daoToolsArgNameNext(&argc, &argv, str, maskShmName, sizeof maskShmName);
                daoToolsArgNameNext(&argc, &argv, str, extractShmName, sizeof extractShmName);
                daoToolsArgNameNext(&argc, &argv, str, normShmName, sizeof normShmName);
                daoInfo("image in A       : %s\n", inAShmName);
                daoInfo("image in B       : %s\n", inBShmName);
                daoInfo("mask             : %s\n", maskShmName);
                daoInfo("extracted image  : %s\n", extractShmName);
                daoInfo("normalization    : %s\n", normShmName);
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
                        daoInfo("Substract and Extract from SHM real time control\n");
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

