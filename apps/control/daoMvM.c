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
#include <termios.h>
#include <gsl/gsl_blas.h>

// DAO header
#include "dao.h"
#include "daoTools.h" 

/*==========================================================================*/
static int	sExit=0;						/* program exit code */

//Need to install process with setuid.  Then, so you aren't running privileged all the time do this:
uid_t euid_real;
uid_t euid_called;
uid_t suid;

struct timespec tnow;
double tlastupdatedouble;

IMAGE *inputShm;
char inputShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
IMAGE *matrixShm;
char matrixShmName[DAO_SHM_NAME_LEN];
IMAGE *outputShm;
char outputShmName[DAO_SHM_NAME_LEN];

// Thread
daoThread *controllerThread;
int threadIdCtrl = 0;

// termination flag
static int end     = 0;

// termination function for SIGINT callback
static void endme(int _a)
{
    (void)_a;
    end = 1;
}

/*--------------------------------------------------------------------------*/
/* Real-time tuning knobs                                                    */
static int rtCpu       = -1;     /* CPU core to pin the RT thread to (-1 = do not pin) */
static int blasThreads = 0;      /* BLAS thread count (0 = leave library default)     */
static int partMode = 0;         /* -P: packet by packet (daoToolsPartRun) */
static long long partSpinNs = 0; /* -P <spin_ns> */

/* OpenBLAS runtime thread control (no public header is pulled in here). */
extern void openblas_set_num_threads(int num_threads);

static void mvmSetRtAffinity(int cpu)
{
    if (daoThreadPin(NULL, cpu) == DAO_SUCCESS)    /* says why when it cannot */
        daoInfo("RT thread pinned to CPU %d\n", cpu);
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
    printf("   -N <n>           BLAS thread count (0 = library default)\n");
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage (options must precede -L):\n");
    printf("    daoMvM -S <input SHM> <matrix SHM> <output SHM> [-s <semNb>] [-C <cpu>] [-N <n>] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/slopes.im.shm /tmp/CM.im.shm /tmp/modes.im.shm -L\n", sArgv0);
    printf("  %s -C 4 -N 1 -S /tmp/slopes.im.shm /tmp/CM.im.shm /tmp/modes.im.shm -L\n", sArgv0);
    printf("  %s -C 5 -S /tmp/modesCmd.im.shm /tmp/m2a.im.shm /tmp/dmCmd00.im.shm -L\n", sArgv0);
    printf("  %s -P 50000 -C 4 -S /tmp/slopes.im.shm /tmp/CM.im.shm /tmp/modes.im.shm -L\n", sArgv0);
}
/*--------------------------------------------------------------------------*/
/* -P: y += M[:, packet] x[packet] on the input's packets as they come, the column block
 * (daoToolsPartRun) */
typedef struct
{
    IMAGE *in, *matrix, *out;
    int nInputs, nOutputs, isFloat;
} MvmCtx;

static int mvmFrameStart(void *c, uint64_t frame)
{
    MvmCtx *x = c;
    (void)frame;
    memset(daoShmWriteFrame(x->out), 0, (size_t)x->nOutputs * (x->isFloat ? sizeof(float) : sizeof(double)));
    return DAO_SUCCESS;
}

static void mvmPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    MvmCtx *x = c;
    (void)frame; (void)id;
    if (pos >= (uint32_t)x->nInputs)
    {
        return;                                     /* elements past the matrix (e.g. fluxes) */
    }
    int n = (int)(pos + nb > (uint32_t)x->nInputs ? (uint32_t)x->nInputs - pos : nb);
    void *y = daoShmWriteFrame(x->out);
    if (x->isFloat)
        cblas_sgemv(CblasRowMajor, CblasNoTrans, x->nOutputs, n, 1.0f, x->matrix[0].array.F + pos, x->nInputs,
                    (const float *)in + pos, 1, 1.0f, (float *)y, 1);
    else
        cblas_dgemv(CblasRowMajor, CblasNoTrans, x->nOutputs, n, 1.0, x->matrix[0].array.D + pos, x->nInputs,
                    (const double *)in + pos, 1, 1.0, (double *)y, 1);
}

static void mvmFrameEnd(void *c, uint64_t frame)
{
    MvmCtx *x = c;
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->out[0]);
}

static void mvmWhole(void *c)
{
    MvmCtx *x = c;
    x->out[0].md[0].cnt2 = x->in[0].md[0].cnt2;   // frame ID: the input's frame number
    // y = M x   with M row-major [nOutputs x nInputs], lda = nInputs
    if (x->isFloat)
        cblas_sgemv(CblasRowMajor, CblasNoTrans, x->nOutputs, x->nInputs, 1.0f, x->matrix[0].array.F, x->nInputs,
                    x->in[0].array.F, 1, 0.0f, x->out[0].array.F, 1);
    else
        cblas_dgemv(CblasRowMajor, CblasNoTrans, x->nOutputs, x->nInputs, 1.0, x->matrix[0].array.D, x->nInputs,
                    x->in[0].array.D, 1, 0.0, x->out[0].array.D, 1);
    // Publish the output.
    daoShmSetDataPartFinalize(&x->out[0]);
}

void * realTimeLoop(void *thread_data)
{
    daoInfo("ThreadId=%p\n", thread_data);

    if (rtCpu >= 0)
        mvmSetRtAffinity(rtCpu);

    if (blasThreads > 0)
    {
        openblas_set_num_threads(blasThreads);
        daoInfo("BLAS threads set to %d\n", blasThreads);
    }

    // MAIN LOOP
    daoInfo("ENTERING LOOP\n");
    fflush(stdout);


    int nInputs  = matrixShm[0].md[0].size[1];
    int nOutputs = matrixShm[0].md[0].size[0];
    daoInfo("nInputs = %d, nOutputs = %d\n", nInputs, nOutputs);

    const int    isFloat = (inputShm[0].md[0].atype == _DATATYPE_FLOAT);
    const float  alpha_f = 1.0f, beta_f = 0.0f;
    const double alpha_d = 1.0,  beta_d = 0.0;

    // Fault in the matrix pages and warm up the BLAS call so the first real
    // iterations don't pay page-fault / lazy-init jitter.
    if (isFloat)
    {
        volatile float acc = 0.0f;
        for (size_t i = 0; i < (size_t)nInputs * nOutputs; i += 1024)
            acc += matrixShm[0].array.F[i];
        (void)acc;
        cblas_sgemv(CblasRowMajor, CblasNoTrans, nOutputs, nInputs, alpha_f,
                    matrixShm[0].array.F, nInputs, inputShm[0].array.F, 1,
                    beta_f, outputShm[0].array.F, 1);
    }
    else
    {
        volatile double acc = 0.0;
        for (size_t i = 0; i < (size_t)nInputs * nOutputs; i += 1024)
            acc += matrixShm[0].array.D[i];
        (void)acc;
        cblas_dgemv(CblasRowMajor, CblasNoTrans, nOutputs, nInputs, alpha_d,
                    matrixShm[0].array.D, nInputs, inputShm[0].array.D, 1,
                    beta_d, outputShm[0].array.D, 1);
    }

    MvmCtx ctx = { .in = inputShm, .matrix = matrixShm, .out = outputShm, .nInputs = nInputs,
                   .nOutputs = nOutputs, .isFloat = isFloat };
    daoToolsPartStage st = { .in = inputShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ctx,
                             .frameStart = mvmFrameStart, .packet = mvmPacket, .frameEnd = mvmFrameEnd,
                             .whole = mvmWhole };
    daoToolsPartRun(&st, &end);

    printf("\n");
    daoInfo("EXITING MAIN LOOP\n");
    return NULL;
}
    
/*--------------------------------------------------------------------------*/
static int realTimeLoopPrep()
{
    int status;
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    inputShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inputShmName, &inputShm[0]);
    matrixShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(matrixShmName, &matrixShm[0]);
    outputShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(outputShmName, &outputShm[0]);
    // y = M x: M is [nOutputs x nInputs] (size[0] x size[1]), all three float or all double
    int atype = matrixShm[0].md[0].atype;
    if (atype != _DATATYPE_FLOAT && atype != _DATATYPE_DOUBLE)
    {
        daoError("%s: float or double only\n", matrixShmName);
        exit(EXIT_FAILURE);
    }
    long nIn = matrixShm[0].md[0].size[1], nOut = matrixShm[0].md[0].size[0];
    daoToolsShmCheck(matrixShm, matrixShmName, atype, nIn * nOut);
    daoToolsShmCheck(inputShm, inputShmName, atype, nIn);
    daoToolsShmCheck(outputShm, outputShmName, atype, nOut);

    clock_t launch, done;
    double diff;
    launch=clock();
    status=1; 
    usleep(1000);
    done=clock();
    diff = (double)(done - launch) / CLOCKS_PER_SEC;
    daoInfo("\n%ld, %ld, %ld\n",done, launch, CLOCKS_PER_SEC);
    daoInfo("init status = %d, init time=%.3f\n", status, diff);
    fflush(stdout);

    int threadVal=0;
    threadVal = daoThreadCreate(&controllerThread, NULL,
                               realTimeLoop, (void*)&threadIdCtrl);
    if (threadVal != 0)
    {
        daoError("Cannot create thread, err\n");
        return DAO_ERROR;
    }
    daoThreadJoin(controllerThread, NULL);
    daoToolsShmRelease(&inputShm);
    daoToolsShmRelease(&matrixShm);
    daoToolsShmRelease(&outputShm);
    return DAO_SUCCESS;
}

static void DecodeArgs(int argc, char **argv)
    /*
     **	Parse the input arguments.
     */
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
                daoToolsArgNameNext(&argc, &argv, str, inputShmName, sizeof inputShmName);
                daoToolsArgNameNext(&argc, &argv, str, matrixShmName, sizeof matrixShmName);
                daoToolsArgNameNext(&argc, &argv, str, outputShmName, sizeof outputShmName);
                daoInfo("inputShm       = %s \n", inputShmName);
                daoInfo("matrixShm      = %s \n", matrixShmName);
                daoInfo("outputShm      = %s \n", outputShmName);
                break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem   = %d \n", semNb);
                break;
            case 'C':
                rtCpu = daoToolsArgInt(&argc, &argv, str);
                daoInfo("RT thread CPU  = %d \n", rtCpu);
                break;
            case 'N':
                blasThreads = daoToolsArgInt(&argc, &argv, str);
                daoInfo("BLAS threads   = %d \n", blasThreads);
                break;
            case 'P':
                partMode = 1;
                partSpinNs = daoToolsArgInt(&argc, &argv, str);
                daoInfo("packet by packet: spin %lld ns\n", partSpinNs);
                break;
            case 'L':
                        daoInfo("MVM real time control\n");
                        if (realTimeLoopPrep() != 0)         /* could not start, or failed (see above) */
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




