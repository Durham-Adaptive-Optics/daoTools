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

double dt_update; // time since last update
double dt_update_lim = 3600.0; // if no command is received during this time, set DM to zero V [sec]

char inShmName[DAO_SHM_NAME_LEN];
char mcShmName[DAO_SHM_NAME_LEN];
int semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own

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
    printf("   -s <semNb>       a fixed semaphore to wait on (default: one of its own)\n");
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("   daoModesCutoffFull -S <modes SHM> <modes cutoff SHM> [-s <semNb>] -L\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/modes.im.shm /tmp/modesCutoff.im.shm -L\n", sArgv0);
    printf("  %s -s 1 -S /tmp/modes.im.shm /tmp/modesCutoff.im.shm -L\n", sArgv0);
}

/*--------------------------------------------------------------------------*/
static int realTimeLoop()
{
    // register interrupt signal to terminate the main loop
    daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

    uint32_t size[2];
    IMAGE *inShm;
    IMAGE *mcShm;
    IMAGE *loShm;
    IMAGE *hoShm;

    char loShmName[DAO_SHM_NAME_LEN];
    char hoShmName[DAO_SHM_NAME_LEN];

    inShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(inShmName, &inShm[0]);
    mcShm = (IMAGE*) malloc(sizeof(IMAGE));
    daoToolsShmOpen(mcShmName, &mcShm[0]);

    // Create LO SHM
    loShm = (IMAGE*) malloc(sizeof(IMAGE));
    if (daoToolsInsertShmNamePrefixN(inShmName, "LO", loShmName, sizeof loShmName) != DAO_SUCCESS)
        exit(EXIT_FAILURE);
    size[0] = inShm[0].md[0].size[0];
    size[1] = inShm[0].md[0].size[1];
    daoShmCreate(loShm, loShmName, 2, size, inShm[0].md[0].atype, 1, 0);

    // Create HO SHM
    hoShm = (IMAGE*) malloc(sizeof(IMAGE));
    if (daoToolsInsertShmNamePrefixN(inShmName, "HO", hoShmName, sizeof hoShmName) != DAO_SUCCESS)
        exit(EXIT_FAILURE);
    size[0] = inShm[0].md[0].size[0];
    size[1] = inShm[0].md[0].size[1];
    daoShmCreate(hoShm, hoShmName, 2, size, inShm[0].md[0].atype, 1, 0);

    printf("Starting loop, (%s) -> (%s,%s)\n",
           inShmName, loShmName, hoShmName);

    fflush(stdout);

    uint32_t inSize = inShm[0].md[0].size[0]*inShm[0].md[0].size[1];

    uint32_t k=0;
    daoToolsLoopStatus status;
    daoToolsLoopStatusInit(&status);
    while (end ==0)
    {
        if (daoToolsWait(inShm, semNb, 1.0) == DAO_SUCCESS)
        {
            daoToolsLoopStatusStart(&status);

            for (k=0; k<inSize; k++)
            {
                if (k<mcShm[0].array.UI32[0])
                {
                    loShm[0].array.F[k] = inShm[0].array.F[k];
                    hoShm[0].array.F[k] = 0;
                }
                else
                {
                    loShm[0].array.F[k] = 0;
                    hoShm[0].array.F[k] = inShm[0].array.F[k];
                }
            }

            daoShmSetDataPartFinalize(&loShm[0]);
            daoShmSetDataPartFinalize(&hoShm[0]);

            daoToolsLoopStatusEnd(&status, NULL);
        }
        else
        {
            daoToolsLoopStatusWait(&status);
        }
    }
    printf("\n");


    daoInfo("EXITING MAIN LOOP\n");


    daoToolsShmRelease(&inShm);
    daoToolsShmRelease(&mcShm);
    daoToolsShmRelease(&loShm);
    daoToolsShmRelease(&hoShm);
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
            case 'h':	ShowHelp(); exit(0);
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
                daoToolsArgNameNext(&argc, &argv, str, mcShmName, sizeof mcShmName);
                daoInfo("inShmName          = %s\n", inShmName);
                daoInfo("mcShmName          = %s\n", mcShmName);
                break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                daoInfo("inputShm sem       = %d \n", semNb);
                break;
            case 'L':
                        printf("HPF real time control\n");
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
