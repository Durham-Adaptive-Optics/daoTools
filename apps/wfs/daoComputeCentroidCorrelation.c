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
char refImageShmName[DAO_SHM_NAME_LEN];
char centroidShmName[DAO_SHM_NAME_LEN];
char thresholdShmName[DAO_SHM_NAME_LEN];
char minFluxShmName[DAO_SHM_NAME_LEN] = "";   /* -f: optional minimum flux per subaperture */

/* The minimum flux (-f), read every frame so it can be tuned live; without -f: 0, no minimum. */
static double daoMinFlux(IMAGE *shm)
{
    if (shm == NULL)
        return 0.0;
    return shm[0].md[0].atype == _DATATYPE_DOUBLE ? shm[0].array.D[0] : shm[0].array.F[0];
}
char subApCentreShmName[DAO_SHM_NAME_LEN];
int subaSize;
int nbSuba;
int searchRange;
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
float refAlpha = 0.0f;   /* running-average reference update rate; 0 = disabled (default) */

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
    printf("   -a <alpha>       running-average reference update rate in (0,1], 0=disabled (default)\n");
    printf("   -f <shm>         minimum flux SHM (1 value): a subaperture with less light (the sum\n");
    printf("                    of its raw pixels) gets slopes (0, 0), no noise; without -f: no minimum\n");
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("   -S <in SHM> <centroid SHM> <subAp Centres SHM> <ref image SHM> <threshold SHM> <subaSize> <nbSuba> <searchRange> [-s <semNb>] [-a <alpha>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("   Correlation centroider: cross-correlates each subaperture spot against\n");
    printf("   a reference spot image (instead of a center-of-gravity). The ref image\n");
    printf("   SHM holds one <subaSize>x<subaSize> template per subaperture, stacked\n");
    printf("   row-wise: subaperture s occupies rows [s*subaSize .. (s+1)*subaSize-1].\n");
    printf("   searchRange is the integer pixel search half-range for the correlation\n");
    printf("   peak (must be <= %d, see DAO_CENTROID_CORR_MAX_SEARCH_RANGE).\n", DAO_CENTROID_CORR_MAX_SEARCH_RANGE);
    printf("\n");
    printf("   -a enables a running-average (EMA) update of the reference: after each\n");
    printf("   frame's centroids are computed and PUBLISHED, the just-observed spot\n");
    printf("   (re-aligned by that frame's own centroid) is blended into the reference\n");
    printf("   at rate alpha, so the reference tracks slow drift (e.g. seeing-induced\n");
    printf("   spot elongation) instead of staying fixed at its initial calibration.\n");
    printf("   This runs strictly after the centroid SHM is published, off the\n");
    printf("   critical path, and mirrors the updated reference back into the ref\n");
    printf("   image SHM. Disabled (alpha=0) by default: known to be less stable\n");
    printf("   than the plain reference in bad seeing with high loop gain.\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shCentres.im.shm /tmp/shRefIm.im.shm /tmp/shThreshold.im.shm 16 64 3 -L\n", sArgv0);
    printf("  %s -a 0.01 -f /tmp/shMinFlux.im.shm -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shCentres.im.shm /tmp/shRefIm.im.shm /tmp/shThreshold.im.shm 16 64 3 -L\n", sArgv0);
    printf("  %s -P 0 -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shCentres.im.shm /tmp/shRefImage.im.shm /tmp/shThreshold.im.shm 8 400 2 -L\n", sArgv0);
}



/*--------------------------------------------------------------------------*/
/* -P: each subaperture as soon as the packets holding its box are there, the output
 * announced by groups of subapertures (daoToolsPartRun, daoToolsPartSubaPlan) */
typedef struct
{
    IMAGE *in, *out, *boxes;        /* boxes: the positions the boxes are around */
    IMAGE *refImage, *threshold, *minFlux;
    daoToolsPartSubaPlan plan;
    uint64_t boxesCnt0;
    const float *frame;
} corrCtx;

static int corrSetup(void *c)
{
    corrCtx *x = c;
    daoToolsPartSubaPlanFree(&x->plan);
    x->boxesCnt0 = x->boxes[0].md[0].cnt0;
    const long stride = (long)x->in[0].md[0].size[1];
    const float *pos = x->boxes[0].array.F;
    (void)pos;
    uint64_t *last = malloc(sizeof(uint64_t) * nbSuba);
    for (int k = 0; k < nbSuba; k++)
    {
        /* the box's last pixel (bottom right), and the margin the method reads beyond it */
        long x2 = (long)roundf(pos[k]) + subaSize / 2 + (searchRange);
        long y2 = (long)roundf(pos[nbSuba + k]) + subaSize / 2 + (searchRange);
        last[k] = (uint64_t)(y2 < 0 ? 0 : y2) * (uint64_t)stride + (uint64_t)(x2 < 0 ? 0 : x2);
    }
    int r = daoToolsPartSubaPlanInit(&x->plan, x->in, last, nbSuba, 3);
    free(last);
    return r == DAO_SUCCESS ? daoToolsPartSubaLayout(&x->plan, x->out) : r;
}

static int corrFrameStart(void *c, uint64_t frame)
{
    corrCtx *x = c;
    (void)frame;
    return x->boxes[0].md[0].cnt0 == x->boxesCnt0 ? DAO_SUCCESS : DAO_ERROR;   /* moved boxes: plan again */
}

static void corrPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    corrCtx *x = c;
    (void)pos; (void)nb;
    if (id >= x->plan.nIn)
    {
        return;
    }
    x->frame = (const float *)in;
    const int *list = x->plan.suba + x->plan.subaStart[id];
    const int n = (int)(x->plan.subaStart[id + 1] - x->plan.subaStart[id]);
    void *outFrame = daoShmWriteFrame(x->out);
    if (n > 0)
    {
        daoCentroidSpotsCorrelationList((float *)x->frame, x->in[0].md[0].size[1], x->in[0].md[0].size[0], x->boxes[0].array.F, x->refImage[0].array.F, subaSize, nbSuba, searchRange, x->threshold[0].array.F[0], (float)daoMinFlux(x->minFlux), (float *)outFrame, list, n);
    }
    daoToolsPartSubaAnnounce(&x->plan, x->out, id, frame);
}

static void corrFrameEnd(void *c, uint64_t frame)
{
    corrCtx *x = c;
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->out[0]);
    if (refAlpha > 0.0f)
    {
        /* the reference updated after the centroids are published, as without -P */
        daoCentroidSpotsUpdateReference((float *)x->frame, x->in[0].md[0].size[1], x->in[0].md[0].size[0],
                                        x->boxes[0].array.F, x->out[0].array.F, subaSize, nbSuba, 0.0f,
                                        refAlpha, (float)daoMinFlux(x->minFlux), x->refImage[0].array.F);
        daoShmSetDataPartFinalize(&x->refImage[0]);
    }
}

static void corrWhole(void *c)
{
    corrCtx *x = c;
    x->out[0].md[0].cnt2 = x->in[0].md[0].cnt2;
    daoCentroidSpotsCorrelation(x->in[0].array.F, x->in[0].md[0].size[1], x->in[0].md[0].size[0],
                                x->boxes[0].array.F, x->refImage[0].array.F, subaSize, nbSuba, searchRange,
                                x->threshold[0].array.F[0], (float)daoMinFlux(x->minFlux), x->out[0].array.F);
    daoShmSetDataPartFinalize(&x->out[0]);
    if (refAlpha > 0.0f)
    {
        /* the reference updated after the centroids are published, as without -P */
        daoCentroidSpotsUpdateReference(x->in[0].array.F, x->in[0].md[0].size[1], x->in[0].md[0].size[0],
                                        x->boxes[0].array.F, x->out[0].array.F, subaSize, nbSuba, 0.0f,
                                        refAlpha, (float)daoMinFlux(x->minFlux), x->refImage[0].array.F);
        daoShmSetDataPartFinalize(&x->refImage[0]);
    }
}

static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    daoInfo("Starting loop, %s/%s/%s/%s/%s \n", inShmName, centroidShmName, subApCentreShmName, refImageShmName, thresholdShmName);
    fflush(stdout);
    IMAGE *inShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *centroidShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *subApCentreShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *refImageShm = (IMAGE*) malloc(sizeof(IMAGE));
    IMAGE *thresholdShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inShmName, &inShm[0]);
    daoToolsShmOpen(centroidShmName, &centroidShm[0]);
    daoToolsShmOpen(subApCentreShmName, &subApCentreShm[0]);
    daoToolsShmOpen(refImageShmName, &refImageShm[0]);
    daoToolsShmOpen(thresholdShmName, &thresholdShm[0]);
    IMAGE *minFluxShm = NULL;
    if (minFluxShmName[0] != '\0') {
        minFluxShm = (IMAGE*) malloc(sizeof(IMAGE));
        daoToolsShmOpen(minFluxShmName, &minFluxShm[0]);
    }

    int inSize = inShm[0].md[0].size[0]*inShm[0].md[0].size[1];
    daoToolsShmCheck(inShm, inShmName, _DATATYPE_FLOAT, inSize);
    daoToolsShmCheck(thresholdShm, thresholdShmName, _DATATYPE_FLOAT, 1);
    daoToolsShmCheck(subApCentreShm, subApCentreShmName, _DATATYPE_FLOAT, 2L * nbSuba);
    daoToolsShmCheck(refImageShm, refImageShmName, _DATATYPE_FLOAT, (long)nbSuba * subaSize * subaSize);
    daoToolsShmCheck(centroidShm, centroidShmName, _DATATYPE_FLOAT, 3L * nbSuba);   // x, y, flux
    usleep(2000000);
    corrCtx ctx = { .in = inShm, .out = centroidShm, .boxes = subApCentreShm, .refImage = refImageShm, .threshold = thresholdShm, .minFlux = minFluxShm };
    daoToolsPartStage st = { .in = inShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ctx,
                             .setup = corrSetup, .frameStart = corrFrameStart, .packet = corrPacket,
                             .frameEnd = corrFrameEnd, .whole = corrWhole };
    daoToolsPartRun(&st, &end);
    daoToolsPartSubaPlanFree(&ctx.plan);

    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&inShm);
    daoToolsShmRelease(&centroidShm);
    daoToolsShmRelease(&subApCentreShm);
    daoToolsShmRelease(&refImageShm);
    daoToolsShmRelease(&thresholdShm);
    if (minFluxShm)
        daoToolsShmRelease(&minFluxShm);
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
            case 'S':
                        daoInfo("Correlation centroider from SHM real time control\n");
                        daoToolsArgNameNext(&argc, &argv, str, inShmName, sizeof inShmName);
                        daoToolsArgNameNext(&argc, &argv, str, centroidShmName, sizeof centroidShmName);
                        daoToolsArgNameNext(&argc, &argv, str, subApCentreShmName, sizeof subApCentreShmName);
                        daoToolsArgNameNext(&argc, &argv, str, refImageShmName, sizeof refImageShmName);
                        daoToolsArgNameNext(&argc, &argv, str, thresholdShmName, sizeof thresholdShmName);
                        subaSize = daoToolsArgInt(&argc, &argv, str);
                        nbSuba = daoToolsArgInt(&argc, &argv, str);
                        searchRange = daoToolsArgInt(&argc, &argv, str);
                        daoInfo("inShmName = %s\n", inShmName);
                        daoInfo("centroidShmName = %s\n", centroidShmName);
                        daoInfo("subApCentreShmName = %s\n", subApCentreShmName);
                        daoInfo("refImageShmName = %s\n", refImageShmName);
                        daoInfo("thresholdShmName = %s\n", thresholdShmName);
                        daoInfo("subaSize = %d\n", subaSize);
                        daoInfo("nbSuba = %d\n", nbSuba);
                        daoInfo("searchRange = %d\n", searchRange);
                        break;
            case 'f':
                daoToolsArgNameNext(&argc, &argv, str, minFluxShmName, sizeof minFluxShmName);
                daoInfo("minFluxShmName     = %s\n", minFluxShmName);
                break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem       = %d \n", semNb);
                break;
            case 'a':
                refAlpha = daoToolsArgDouble(&argc, &argv, str);
                daoInfo("refAlpha           = %g %s\n", refAlpha, refAlpha > 0.0f ? "" : "(disabled)");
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
