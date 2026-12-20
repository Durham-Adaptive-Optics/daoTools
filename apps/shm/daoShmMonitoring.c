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
#include <termios.h>
#include <ncurses.h>

// DAO header
#include "dao.h" 
#include "daoTools.h"

typedef int bool_t;
#ifndef TRUE
#define TRUE	1
#endif
#ifndef FALSE
#define FALSE	0
#endif

/*==========================================================================*/
static int	sNdx=0;							/* board index */
static int	sExit=0;						/* program exit code */

//Need to install process with setuid.  Then, so you aren't running privileged all the time do this:
uid_t euid_real;
uid_t euid_called;
uid_t suid;


struct timespec tnow;
double tlastupdatedouble;

/* the display is not real time: at most this many refreshes per second */
#define MAX_DISPLAY_HZ 20.0

char shmName[DAO_SHM_NAME_LEN];
float frequency;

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

static char	*sArgv0=NULL;					/* name of executable */

static void ShowHelp(void)
{
    printf("%s of " __DATE__ " at " __TIME__ "\n", sArgv0);
    printf("   arguments:\n");
    printf("   -h, --help       display this message and exit\n");
    printf("   -d <level>       log level: 0 warnings and errors (default), 1 info, 2 debug, 3 trace\n");
    printf("   -l str           display str in output\n");
    printf("   -L <SHM> <Hz>    display the metadata of <SHM>, <Hz> times per second (at most 20)\n");
    printf("                    read from its header (daoShmInfo): the SHM is not kept open,\n");
    printf("                    no semaphore is used; the update rate is from the cnt0 difference\n");
    printf("   usage:\n");
    printf("   -L <SHM> <Hz>\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -L /tmp/camera.im.shm 10\n", sArgv0);
    printf("  %s -l wfs -L /tmp/shIm.im.shm 2\n", sArgv0);
}
/*--------------------------------------------------------------------------*/
/* Text for a daoShmInfo status other than DAO_SUCCESS */
static const char *infoStatusText(int_fast8_t status)
{
    if (status == DAO_NOTREADY)
    {
        return "missing or not ready (being created?)";
    }
    return "not a dao SHM of this layout";
}

/*--------------------------------------------------------------------------*/
/* Seconds from a to b */
static double elapsedSeconds(const struct timespec *a, const struct timespec *b)
{
    return (double)(b->tv_sec - a->tv_sec) + 1e-9 * (double)(b->tv_nsec - a->tv_nsec);
}

/*--------------------------------------------------------------------------*/
/*
 * Display loop: reads the SHM header with daoShmInfo at each tick (no mapping,
 * no semaphore taken from the writer or the readers), and shows the update rate
 * from the cnt0 difference over at least one second.
 */
static void *displayRealTimeLoop(void *thread_data)
{
    DAO_SHM_INFO info;
    int_fast8_t status;
    struct timespec tRef;
    struct timespec tNow;
    uint64_t cnt0Ref = 0;
    int haveRef = 0;
    double rate = -1.0;   /* Hz, < 0: not known yet */
    double dt;
    long long ns;

    daoInfo("ThreadId=%p\n", thread_data);
    daoInfo("ENTERING LOOP\n");
    fflush(stdout);
    // the display rate (-L, at most MAX_DISPLAY_HZ)
    useconds_t pauseTime = (useconds_t)(1e6 / frequency);
    WINDOW *mainwin;
    mainwin = initscr();
    /*  Initialize ncurses  */
    if (mainwin == NULL)
    {
        daoError("Error initialising ncurses.\n");
        return (void *)DAO_ERROR;
    }
    while (end == 0)
    {
        usleep(pauseTime);
        status = daoShmInfo(shmName, &info);
        clock_gettime(CLOCK_MONOTONIC, &tNow);
        mvprintw(0, 0, "Shared Memory monitoring: %s\n", shmName);
        printw("-------------------------------------------------------------------\n");
        if (status != DAO_SUCCESS)
        {
            printw("%s\n", infoStatusText(status));
            clrtobot();
            refresh();
            haveRef = 0;
            rate = -1.0;
            continue;
        }
        if (!haveRef || info.cnt0 < cnt0Ref)
        {
            /* first read, or the SHM was recreated: start counting again */
            cnt0Ref = info.cnt0;
            tRef = tNow;
            haveRef = 1;
            rate = -1.0;
        }
        else
        {
            dt = elapsedSeconds(&tRef, &tNow);
            if (dt >= 1.0)
            {
                rate = (double)(info.cnt0 - cnt0Ref) / dt;
                cnt0Ref = info.cnt0;
                tRef = tNow;
            }
        }
        ns = (long long)info.atime_ns;
        printw("name        %s\n", info.name);
        printw("naxis       %d\n", info.naxis);
        printw("size        %u, %u, %u\n", info.size[0], info.size[1], info.size[2]);
        printw("nelement    %llu\n", (unsigned long long)info.nelement);
        printw("atype       %d\n", info.atype);
        printw("fifo        %u (newest %u)\n", info.fifo_size, info.fifo_last_written);
        printw("gpu         %s\n", info.gpu ? "yes" : "no");
        printw("semaphores  %u\n", info.nsem);
        printw("cnt0        %llu\n", (unsigned long long)info.cnt0);
        printw("cnt1        %llu\n", (unsigned long long)info.cnt1);
        printw("cnt2        %llu\n", (unsigned long long)info.cnt2);
        printw("timestamp   %lld.%09lld\n", ns / 1000000000LL, ns % 1000000000LL);
        if (rate < 0.0)
        {
            printw("rate        (measuring)\n");
        }
        else
        {
            printw("rate        %.1f Hz\n", rate);
        }
        printw("-------------------------------------------------------------------\n");
        clrtobot();
        refresh();
    }
    endwin();

    daoInfo("EXITING MAIN LOOP\n");
    fflush(stdout);

    return DAO_SUCCESS;
}

/*--------------------------------------------------------------------------*/
static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    int camThreadVal=0;
    camThreadVal = daoThreadCreate(&controllerThread, NULL, displayRealTimeLoop, (void *)&threadIdCtrl);
    if (camThreadVal != 0)
    {
        daoError("Cannot create thread, err\n");
        return DAO_ERROR;
    }
    daoThreadJoin(controllerThread, NULL);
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
            case 'h':	ShowHelp(); exit(0);
	    case 'd':
                daoLogLevel = daoToolsArgInt(&argc, &argv, str);
                break;
            case 'l':
                daoInfo("%s\n", daoToolsArgValue(&argc, &argv, str));
                break;

            case 'b':
                sNdx = daoToolsArgInt(&argc, &argv, str);
                break;
            case 'u':
                a1 = daoToolsArgInt(&argc, &argv, str);
                daoDebug("will sleep for %d usec\n", a1);
                (void)usleep(a1);
                break;
            case 'L':
                        daoInfo("CAM real time control\n");
                        daoToolsArgNameNext(&argc, &argv, str, shmName, sizeof shmName);
                        frequency = daoToolsArgDouble(&argc, &argv, str);
                        if (frequency <= 0.0)
                        {
                            daoError("-L: the display rate must be positive\n");
                            exit(2);
                        }
                        if (frequency > MAX_DISPLAY_HZ)
                        {
                            daoWarning("-L: %g Hz, displaying at %g Hz (the most)\n", frequency, MAX_DISPLAY_HZ);
                            frequency = MAX_DISPLAY_HZ;
                        }
                        daoInfo("%s \n", shmName);
                        daoInfo("%f \n", frequency);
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

    // not real time: a display, normal priority (no RT priority taken from the loop)

    if (argc < 2)
    {                    /* nothing to do: say how */
        ShowHelp();
        return 1;
    }

    DecodeArgs(argc,argv);

    return(sExit);
}
/*==========================================================================*/



