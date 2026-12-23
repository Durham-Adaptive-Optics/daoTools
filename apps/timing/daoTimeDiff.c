/*****************************************************************************
  Pyramid WFS project
  s.cetre
 *****************************************************************************/

/*==========================================================================*/
#include <stdio.h>
#include <inttypes.h>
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

IMAGE *shm0;
IMAGE *shm1;
IMAGE *latencyShm;
IMAGE *avgShm;
IMAGE *rmsShm;
IMAGE *arrayShm;

char shm0Name[DAO_SHM_NAME_LEN];
char shm1Name[DAO_SHM_NAME_LEN];
char latencyShmName[DAO_SHM_NAME_LEN];
char avgShmName[DAO_SHM_NAME_LEN];
char rmsShmName[DAO_SHM_NAME_LEN];
char arrayShmName[DAO_SHM_NAME_LEN];
int popSize = 100;   /* -n: sliding-window size for the AVG/RMS SHMs */
int moreInfo = 0;    /* -m: also print frame IDs / diff / negTs counter */

static int   		end     = 0;		           // termination flag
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
    printf("   -n <popSize>     sliding-window size for the AVG/RMS SHMs (default 100)\n");
    printf("   -m               also print frame IDs / diff / negative-timestamp counter\n");
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("    daoTimeDiff -S <SHM1> <SHM2> <measurement SHM> [-n <popSize>] [-m] -L\n");
    printf("    (waits on a semaphore of its own: never takes frames from other readers)\n");
    printf("\n");
    printf("   Latency (measurement SHM) is published every frame. This also\n");
    printf("   automatically maintains a running AVG and RMS of the last <popSize>\n");
    printf("   samples, published to <measurement SHM>Avg/Rms - no separate\n");
    printf("   daoTimeDiffStat process needed (that tool is still available for\n");
    printf("   computing AVG/RMS on any other scalar SHM). The same window, in\n");
    printf("   chronological (oldest-to-newest) order, is also published as a\n");
    printf("   <popSize>-element array to <measurement SHM>Array, for a GUI/plot\n");
    printf("   to read and display directly with no client-side buffering.\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/shIm.im.shm /tmp/dmCmd.im.shm /tmp/latency.im.shm -L\n", sArgv0);
    printf("  %s -n 1000 -m -S /tmp/camera.im.shm /tmp/slopes.im.shm /tmp/slopesLatency.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    daoInfo("Starting loop, %s/%s \n",shm0Name, shm1Name);
    fflush(stdout);
    shm0 = (IMAGE*) malloc(sizeof(IMAGE));
    shm1 = (IMAGE*) malloc(sizeof(IMAGE));
    latencyShm = (IMAGE*) malloc(sizeof(IMAGE));
    avgShm = (IMAGE*) malloc(sizeof(IMAGE));
    rmsShm = (IMAGE*) malloc(sizeof(IMAGE));
    arrayShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(shm0Name, &shm0[0]);
    daoToolsShmOpen(shm1Name, &shm1[0]);
    if (popSize < 1)
    {
        daoError("-n: a window of at least 1 measurement\n");
        exit(EXIT_FAILURE);
    }
    // Create size array, using 2D of 1x1... can be change to 1D
    uint32_t size[2];
    size[0] = 1;
    size[1] = 1;
    daoShmCreate(latencyShm, latencyShmName, 2, size, _DATATYPE_FLOAT, 1, 0);
    daoShmCreate(avgShm, avgShmName, 2, size, _DATATYPE_FLOAT, 1, 0);
    daoShmCreate(rmsShm, rmsShmName, 2, size, _DATATYPE_FLOAT, 1, 0);
    uint32_t arraySize[2];
    arraySize[0] = (uint32_t)popSize;
    arraySize[1] = 1;
    daoShmCreate(arrayShm, arrayShmName, 2, arraySize, _DATATYPE_FLOAT, 1, 0);

    // Sliding window for the AVG/RMS/Array SHMs (merged in from the former
    // daoTimeDiffStat pairing - see -n). circCount tracks how many samples
    // have actually been pushed so AVG/RMS are correct even before the
    // window fills, rather than being diluted by zero-filled slots.
    float *circBuf = (float *) calloc(popSize, sizeof(float));
    // Reused each update to publish circBuf in chronological (oldest-to-
    // newest) order - circBuf's own physical layout wraps with circHead, so
    // publishing it as-is would show a jump/wrap in a plot every time it
    // does. Only the first circCount elements are ever written/valid.
    float *orderedBuf = (float *) calloc(popSize, sizeof(float));
    int circHead = 0;
    int circCount = 0;

    struct timespec t0, t1;
    int64_t elapsedTimeNs;
    int64_t frameId0 = 0, frameId1 = 0, frameIdDiff = 0;
    float latency[1] = {0};
    float avgOut[1]  = {0};
    float rmsOut[1]  = {0};
    int nbNegTs=0;
    daoToolsLoopStatus status;
    daoToolsLoopStatusInit(&status);
    while (end ==0)
    {
        // wait for 2nd shm
        if (daoToolsWait(shm1, DAO_SEM_AUTO, 1.0) == DAO_SUCCESS)
        {
            daoToolsLoopStatusStart(&status);
            // Full sec+nsec timestamp: tsfixed.secondlong alone is only the
            // nsec-within-second component (tsfixed and ts are a union over
            // the same two int64s), so a diff across a second boundary would
            // come out hugely wrong. Use both fields.
            t0 = shm0[0].md[0].atime.ts;
            t1 = shm1[0].md[0].atime.ts;
            elapsedTimeNs = (int64_t)(t1.tv_sec - t0.tv_sec) * 1000000000LL
                          + (int64_t)(t1.tv_nsec - t0.tv_nsec);
            latency[0] = (float)elapsedTimeNs / 1e3;
            if (moreInfo)
            {
                frameId0 = daoShmGetCounter(shm0);
                frameId1 = daoShmGetCounter(shm1);
                frameIdDiff = frameId1 - frameId0;
            }
            if (elapsedTimeNs < 0)
            {
                nbNegTs++;
            }
            else
            {
                daoShmSetData(&latencyShm[0], (float *)latency, 1);

                // push into the sliding window, then recompute AVG/RMS
                circBuf[circHead] = latency[0];
                circHead = (circHead + 1) % popSize;
                if (circCount < popSize) circCount++;

                double sum = 0.0;
                for (int i = 0; i < circCount; i++) sum += circBuf[i];
                double avg = sum / circCount;

                double sq = 0.0;
                for (int i = 0; i < circCount; i++)
                {
                    double diff = circBuf[i] - avg;
                    sq += diff * diff;
                }
                double rms = sqrt(sq / circCount);

                avgOut[0] = (float)avg;
                rmsOut[0] = (float)rms;
                daoShmSetData(&avgShm[0], (float *)avgOut, 1);
                daoShmSetData(&rmsShm[0], (float *)rmsOut, 1);

                // circBuf in chronological order: not yet full -> it hasn't
                // wrapped, so it's already in order; full -> the oldest
                // sample sits at circHead (about to be overwritten next).
                if (circCount < popSize)
                {
                    memcpy(orderedBuf, circBuf, (size_t)circCount * sizeof(float));
                }
                else
                {
                    memcpy(orderedBuf, circBuf + circHead, (size_t)(popSize - circHead) * sizeof(float));
                    memcpy(orderedBuf + (popSize - circHead), circBuf, (size_t)circHead * sizeof(float));
                }
                daoShmSetData(&arrayShm[0], orderedBuf, (uint32_t)circCount);
            }

            if (moreInfo)
            {
                daoToolsLoopStatusEnd(&status, " | f1ID = %" PRId64 ", f2ID = %" PRId64 ", diff = %" PRId64 ", negTs = %d, latency = %.3f us, AVG = %.3f us, RMS = %.3f us",
                    frameId0, frameId1, frameIdDiff, nbNegTs, latency[0], avgOut[0], rmsOut[0]);
            }
            else
            {
                daoToolsLoopStatusEnd(&status, " | latency = %.3f us, AVG = %.3f us, RMS = %.3f us",
                    latency[0], avgOut[0], rmsOut[0]);
            }
        }
        else
        {
            daoToolsLoopStatusWait(&status);
        }
    }
    printf("\n");
    daoInfo("EXITING MAIN LOOP\n");
    free(circBuf);
    free(orderedBuf);
    daoToolsShmRelease(&shm0);
    daoToolsShmRelease(&shm1);
    daoToolsShmRelease(&latencyShm);
    daoToolsShmRelease(&avgShm);
    daoToolsShmRelease(&rmsShm);
    daoToolsShmRelease(&arrayShm);
    return 0;
}

/**
 *	Parse the input arguments.
 */
/* Is s a whole (signed) integer? */
static int isInteger(const char *s)
{
    char *end;
    if (!s || !*s)
        return 0;
    (void) strtol(s, &end, 10);
    return *end == '\0';
}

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
                        daoInfo("Simple Camera Reader and Writer from SHM real time control\n");
                        daoToolsArgNameNext(&argc, &argv, str, shm0Name, sizeof shm0Name);
                        daoToolsArgNameNext(&argc, &argv, str, shm1Name, sizeof shm1Name);
                        if (argc > 1 && isInteger(argv[0]) && isInteger(argv[1]))   /* older command lines: <sem1> <sem2> */
                        {
                            daoWarning("semaphore numbers %s %s ignored: daoTimeDiff waits on a semaphore of its own\n", argv[0], argv[1]);
                            argv += 2;
                            argc -= 2;
                        }
                        daoToolsArgNameNext(&argc, &argv, str, latencyShmName, sizeof latencyShmName);
                        if (daoToolsInsertShmNamePrefixN(latencyShmName, "Avg", avgShmName, sizeof avgShmName) != DAO_SUCCESS)
                            exit(EXIT_FAILURE);
                        if (daoToolsInsertShmNamePrefixN(latencyShmName, "Rms", rmsShmName, sizeof rmsShmName) != DAO_SUCCESS)
                            exit(EXIT_FAILURE);
                        if (daoToolsInsertShmNamePrefixN(latencyShmName, "Array", arrayShmName, sizeof arrayShmName) != DAO_SUCCESS)
                            exit(EXIT_FAILURE);
                        daoInfo("measurement SHM = %s\n", latencyShmName);
                        daoInfo("AVG SHM         = %s\n", avgShmName);
                        daoInfo("RMS SHM         = %s\n", rmsShmName);
                        daoInfo("ARRAY SHM       = %s\n", arrayShmName);
                        break;
            case 'n':
                popSize = daoToolsArgInt(&argc, &argv, str);
                daoInfo("AVG/RMS window (popSize) = %d\n", popSize);
                break;
            case 'm':
                        moreInfo = 1;
                        daoInfo("verbose (frame IDs / diff / negTs) display enabled\n");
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
