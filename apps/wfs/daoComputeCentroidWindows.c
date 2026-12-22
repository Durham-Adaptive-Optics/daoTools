/*****************************************************************************
  DAO project
  s.cetre
 *****************************************************************************/
/* daoComputeCentroidWindows -- slopes of analysis windows (daoCentroidWindows):
 * Shack-Hartmann on an extended object, in one direction (a window per sub-aperture)
 * or several (several windows per sub-aperture, each on another part of the field).
 * Each window is a row of the table SHM (DAO_WINDOW_COLS floats: centre, width,
 * height, search range, reference slope, N); it is reloaded when it changes. The
 * fraction barycentre reads its threshold per window from another SHM (-t). */
/*==========================================================================*/
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "dao.h"
#include "daoTools.h"

/*==========================================================================*/
char inShmName[DAO_SHM_NAME_LEN];
char outShmName[DAO_SHM_NAME_LEN];
char tableShmName[DAO_SHM_NAME_LEN];
char refShmName[DAO_SHM_NAME_LEN];
char thresholdShmName[DAO_SHM_NAME_LEN];
char minFluxShmName[DAO_SHM_NAME_LEN] = "";      /* -f: optional minimum flux per window */
char peakThrShmName[DAO_SHM_NAME_LEN] = "";      /* -t: peak threshold per window (fraction barycentre) */
int method = DAO_WINDOWS_CORRELATION;            /* -m */
int peak = -1;                                   /* -p; default: parabola, or (cog) barycenterThreshold */
int semNb = DAO_SEM_AUTO;                        /* -s: a fixed semaphore; default: one of its own */

static int end = 0;
static int partMode = 0;         /* -P: packet by packet (daoToolsPartRun) */
static long long partSpinNs = 0; /* -P <spin_ns> */
static void endme(int sig)
{
    (void)sig;
    end = 1;
}

static const char *methods[] = {"correlation", "cog", "correlationNormalized"};
static const char *peaks[] = {"max", "parabola", "barycenter", "barycenterThreshold", "barycenterThresholdWeighted",
                              "barycenterThresholdHistogram", "barycenterThresholdFraction"};

static int lookup(const char *name, const char **names, int n)
{
    for (int k = 0; k < n; k++)
        if (!strcmp(name, names[k]))
            return k;
    return -1;
}

/* the minimum flux (-f), read every frame so it can be tuned live; without -f: 0 */
static float minFluxValue(IMAGE *shm)
{
    if (shm == NULL)
        return 0.0f;
    return shm[0].md[0].atype == _DATATYPE_DOUBLE ? (float)shm[0].array.D[0] : shm[0].array.F[0];
}

static char *sArgv0 = NULL;
static void ShowHelp(void)
{
    printf("%s of " __DATE__ " at " __TIME__ "\n", sArgv0);
    printf("   arguments:\n");
    printf("   -h, --help       display this message and exit\n");
    printf("   -d <level>       log level: 0 warnings and errors (default), 1 info, 2 debug, 3 trace\n");
    printf("   -m <method>      correlation (default) | correlationNormalized | cog\n");
    printf("   -p <estimator>   max | parabola (correlation default) | barycenter | barycenterThreshold\n");
    printf("                    (cog default) | barycenterThresholdWeighted | barycenterThresholdHistogram\n");
    printf("                    (every value above max - (floor(max - min) - floor(v - min)), v the\n");
    printf("                    (N+1)-th largest, weighted by value minus it: an IDL unit histogram)\n");
    printf("                    | barycenterThresholdFraction (every value, weighted by\n");
    printf("                    max(value - f max, 0), f the window's value in the -t SHM)\n");
    printf("   -t <shm>         peak threshold SHM (one float per window, read every frame):\n");
    printf("                    f of barycenterThresholdFraction, e.g. 0.9 (needed by it only)\n");
    printf("   -f <shm>         minimum flux SHM (1 value): a window with less light (the sum of its\n");
    printf("                    raw pixels) gets slopes (0, 0); without -f: no minimum\n");
    printf("   -s <semNb>       a fixed semaphore to wait on (default: one of its own)\n");
    daoToolsPartHelp();
    printf("   -L               start the real-time loop (after the other options)\n");
    printf("   usage:\n");
    printf("   -S <in SHM> <out SHM> <table SHM> <reference images SHM | -> <threshold SHM> [-m ..] [-p ..] [-f ..] [-t ..] [-P <spin_ns>] -L\n");
    printf("\n");
    printf("   table: one row of %d floats per window: centre x, y (pixels), width, height,\n", DAO_WINDOW_COLS);
    printf("   search range x, y (<= %d), reference slope x, y (subtracted), N (the values the\n", DAO_CENTROID_CORR_MAX_SEARCH_RANGE);
    printf("   barycentres keep). Reference images: (windows x height) x width, window k's in\n");
    printf("   the top-left corner of rows k*height..; '-' for cog. out: slope x, slope y, flux\n");
    printf("   (3 x windows). correlationNormalized: zero-mean normalised, for an extended object.\n");
    printf("\n");
    printf("examples:\n");
    printf("  %s -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shWindows.im.shm /tmp/shRefIm.im.shm /tmp/shThreshold.im.shm -L\n", sArgv0);
    printf("  %s -m correlationNormalized -p parabola -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shWindows.im.shm /tmp/shRefIm.im.shm /tmp/shThreshold.im.shm -L\n", sArgv0);
    printf("  %s -m cog -p barycenterThresholdFraction -t /tmp/shPeakThr.im.shm -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shWindows.im.shm - /tmp/shThreshold.im.shm -L\n", sArgv0);
    printf("  %s -P 0 -S /tmp/shImCal.im.shm /tmp/slopes.im.shm /tmp/shWindows.im.shm /tmp/shRefIm.im.shm /tmp/shThreshold.im.shm -L\n", sArgv0);
}

/* -P: each window as soon as the packets holding it (and its search margin) are there,
 * the output announced by groups of windows (daoToolsPartRun, daoToolsPartSubaPlan) */
typedef struct
{
    IMAGE *in, *out, *table, *ref, *threshold, *peakThr, *minFlux;
    int nx, ny, nWin, refW, refH;
    uint64_t tableCnt;
    int fatal;                      /* the estimator does not apply: stop */
    daoToolsPartSubaPlan plan;
    uint64_t planCnt0;
} WinCtx;

/* New windows: say which do not fit; 0 when the estimator itself does not apply */
static int winCheck(WinCtx *x)
{
    if (x->table[0].md[0].cnt0 != x->tableCnt)
    {
        x->tableCnt = x->table[0].md[0].cnt0;
        if (daoCentroidWindowsCheck(x->table[0].array.F, x->nWin, x->nx, x->ny, x->refW, x->refH, method, peak)
            != DAO_SUCCESS && method == DAO_WINDOWS_COG && peak < DAO_PEAK_BARYCENTER)
        {
            x->fatal = 1;
            end = 1;
            return 0;
        }
    }
    return 1;
}

static int winSetup(void *c)
{
    WinCtx *x = c;
    daoToolsPartSubaPlanFree(&x->plan);
    if (!winCheck(x))
    {
        return DAO_ERROR;
    }
    x->planCnt0 = x->table[0].md[0].cnt0;
    uint64_t *last = malloc(sizeof(uint64_t) * x->nWin);
    daoCentroidWindowsLastPixel(x->table[0].array.F, x->nWin, x->nx, x->ny, x->refW, x->refH, method, last);
    int r = daoToolsPartSubaPlanInit(&x->plan, x->in, last, x->nWin, 3);
    free(last);
    return r == DAO_SUCCESS ? daoToolsPartSubaLayout(&x->plan, x->out) : r;
}

static int winFrameStart(void *c, uint64_t frame)
{
    WinCtx *x = c;
    (void)frame;
    return x->table[0].md[0].cnt0 == x->planCnt0 ? DAO_SUCCESS : DAO_ERROR;   /* new windows: plan again */
}

static void winPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
{
    WinCtx *x = c;
    (void)pos; (void)nb;
    if (id >= x->plan.nIn)
    {
        return;
    }
    const int n = (int)(x->plan.subaStart[id + 1] - x->plan.subaStart[id]);
    if (n > 0)
    {
        daoCentroidWindowsList((const float *)in, x->nx, x->ny, x->table[0].array.F, x->nWin,
                               x->ref ? x->ref[0].array.F : NULL, x->refW, x->refH, method, peak,
                               x->threshold[0].array.F[0], x->peakThr ? x->peakThr[0].array.F : NULL,
                               minFluxValue(x->minFlux), (float *)daoShmWriteFrame(x->out),
                               x->plan.suba + x->plan.subaStart[id], n);
    }
    daoToolsPartSubaAnnounce(&x->plan, x->out, id, frame);
}

static void winFrameEnd(void *c, uint64_t frame)
{
    WinCtx *x = c;
    x->out[0].md[0].cnt2 = frame;                   /* frame ID: the input's frame number */
    daoShmSetDataPartFinalize(&x->out[0]);
}

static void winWhole(void *c)
{
    WinCtx *x = c;
    if (!winCheck(x))
    {
        return;
    }
    x->out[0].md[0].cnt2 = x->in[0].md[0].cnt2;
    daoCentroidWindows(x->in[0].array.F, x->nx, x->ny, x->table[0].array.F, x->nWin,
                       x->ref ? x->ref[0].array.F : NULL, x->refW, x->refH, method, peak,
                       x->threshold[0].array.F[0], x->peakThr ? x->peakThr[0].array.F : NULL,
                       minFluxValue(x->minFlux), x->out[0].array.F);
    daoShmSetDataPartFinalize(&x->out[0]);
}

static int realTimeLoop(void)
{
    daoToolsOnExitSignals(endme);   /* Ctrl+C, kill, tmux kill-session */
    if (peak < 0)
        peak = method == DAO_WINDOWS_COG ? DAO_PEAK_BARYCENTER_THRESHOLD : DAO_PEAK_PARABOLA;
    IMAGE *inShm = (IMAGE *)malloc(sizeof(IMAGE)), *outShm = (IMAGE *)malloc(sizeof(IMAGE));
    IMAGE *tableShm = (IMAGE *)malloc(sizeof(IMAGE)), *thresholdShm = (IMAGE *)malloc(sizeof(IMAGE));
    IMAGE *refShm = NULL, *minFluxShm = NULL, *peakThrShm = NULL;
    daoToolsShmOpen(inShmName, &inShm[0]);
    daoToolsShmOpen(outShmName, &outShm[0]);
    daoToolsShmOpen(tableShmName, &tableShm[0]);
    daoToolsShmOpen(thresholdShmName, &thresholdShm[0]);
    if (strcmp(refShmName, "-") != 0) {
        refShm = (IMAGE *)malloc(sizeof(IMAGE));
        daoToolsShmOpen(refShmName, &refShm[0]);
    }
    if (minFluxShmName[0] != '\0') {
        minFluxShm = (IMAGE *)malloc(sizeof(IMAGE));
        daoToolsShmOpen(minFluxShmName, &minFluxShm[0]);
    }
    if (peak == DAO_PEAK_BARYCENTER_THRESHOLD_FRACTION && peakThrShmName[0] == '\0') {
        daoError("-p barycenterThresholdFraction needs -t <peak threshold SHM>\n");
        return 1;
    }
    if (peakThrShmName[0] != '\0') {
        peakThrShm = (IMAGE *)malloc(sizeof(IMAGE));
        daoToolsShmOpen(peakThrShmName, &peakThrShm[0]);
    }
    const int nx = inShm[0].md[0].size[1], ny = inShm[0].md[0].size[0];
    const int nWin = (int)(tableShm[0].md[0].nelement / DAO_WINDOW_COLS);
    if (nWin < 1 || tableShm[0].md[0].nelement % DAO_WINDOW_COLS) {
        daoError("%s: %lu values: not a table of %d values per window\n", tableShmName,
                 (unsigned long)tableShm[0].md[0].nelement, DAO_WINDOW_COLS);
        return 1;
    }
    if (method != DAO_WINDOWS_COG && refShm == NULL) {
        daoError("a correlation needs the reference images SHM\n");
        return 1;
    }
    int refW = 0, refH = 0;
    if (refShm) {
        refW = refShm[0].md[0].size[1];
        refH = (int)(refShm[0].md[0].size[0] / nWin);
        daoToolsShmCheck(refShm, refShmName, _DATATYPE_FLOAT, (long)nWin * refW * refH);
    }
    daoToolsShmCheck(inShm, inShmName, _DATATYPE_FLOAT, (long)nx * ny);
    daoToolsShmCheck(tableShm, tableShmName, _DATATYPE_FLOAT, (long)nWin * DAO_WINDOW_COLS);
    daoToolsShmCheck(thresholdShm, thresholdShmName, _DATATYPE_FLOAT, 1);
    if (peakThrShm)
        daoToolsShmCheck(peakThrShm, peakThrShmName, _DATATYPE_FLOAT, nWin);
    daoToolsShmCheck(outShm, outShmName, _DATATYPE_FLOAT, 3L * nWin);   /* slope x, slope y, flux */
    daoInfo("%d windows, %s, %s, on %s -> %s\n", nWin, methods[method], peaks[peak], inShmName, outShmName);

    WinCtx wctx = { .in = inShm, .out = outShm, .table = tableShm, .ref = refShm, .threshold = thresholdShm,
                    .peakThr = peakThrShm, .minFlux = minFluxShm, .nx = nx, .ny = ny, .nWin = nWin,
                    .refW = refW, .refH = refH, .tableCnt = (uint64_t)-1 };
    daoToolsPartStage st = { .in = inShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &wctx,
                             .setup = winSetup, .frameStart = winFrameStart, .packet = winPacket,
                             .frameEnd = winFrameEnd, .whole = winWhole };
    daoToolsPartRun(&st, &end);
    daoToolsPartSubaPlanFree(&wctx.plan);
    if (wctx.fatal)
    {
        return 1;                                   /* the estimator itself does not apply */
    }

    printf("\n");
    daoInfo("EXITING MAIN LOOP\n");
    daoToolsShmRelease(&inShm);
    daoToolsShmRelease(&outShm);
    daoToolsShmRelease(&tableShm);
    daoToolsShmRelease(&thresholdShm);
    if (refShm)
        daoToolsShmRelease(&refShm);
    if (minFluxShm)
        daoToolsShmRelease(&minFluxShm);
    if (peakThrShm)
        daoToolsShmRelease(&peakThrShm);
    return 0;
}

static void DecodeArgs(int argc, char **argv)
{
    char *str;
    argv += 1; argc -= 1;                            /* skip program name */
    while (argc-- > 0) {
        str = *argv++;
        if (str[0] != '-') {
            daoError("Do not know arg '%s'\n", str);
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
            case 'S':
                daoToolsArgNameNext(&argc, &argv, str, inShmName, sizeof inShmName);
                daoToolsArgNameNext(&argc, &argv, str, outShmName, sizeof outShmName);
                daoToolsArgNameNext(&argc, &argv, str, tableShmName, sizeof tableShmName);
                daoToolsArgNameNext(&argc, &argv, str, refShmName, sizeof refShmName);
                daoToolsArgNameNext(&argc, &argv, str, thresholdShmName, sizeof thresholdShmName);
                break;
            case 'm':
                if ((method = lookup(daoToolsArgValue(&argc, &argv, str), methods, 3)) < 0) {
                    daoError("-m: correlation, correlationNormalized or cog\n");
                    exit(2);
                }
                break;
            case 'p':
                if ((peak = lookup(daoToolsArgValue(&argc, &argv, str), peaks, 7)) < 0) {
                    daoError("-p: max, parabola, barycenter, barycenterThreshold, barycenterThresholdWeighted, "
                            "barycenterThresholdHistogram or barycenterThresholdFraction\n");
                    exit(2);
                }
                break;
            case 'f':
                daoToolsArgNameNext(&argc, &argv, str, minFluxShmName, sizeof minFluxShmName);
                break;
            case 't':
                daoToolsArgNameNext(&argc, &argv, str, peakThrShmName, sizeof peakThrShmName);
                break;
            case 's':
                semNb = daoToolsArgInt(&argc, &argv, str);
                break;
            case 'P':
                partMode = 1;
                partSpinNs = daoToolsArgInt(&argc, &argv, str);
                daoInfo("packet by packet: spin %lld ns\n", partSpinNs);
                break;
            case 'L':
                if (method == DAO_WINDOWS_COG && peak >= 0 && peak < DAO_PEAK_BARYCENTER) {
                    daoError("-p %s does not apply to a centre of gravity: a barycentre\n", peaks[peak]);
                    exit(2);
                }
                if (realTimeLoop() != 0)
                    exit(EXIT_FAILURE);
                break;
            default:
                daoError("Do not know arg '%s'\n", str);
                ShowHelp();
                exit(2);
        }
    }
}

/*==========================================================================*/
int main(int argc, char **argv)
{
    sArgv0 = *argv;
    if (daoToolsHelpRequested(argc, argv))
    {                    /* -h / --help: only the help, before RT priority or SHMs */
        ShowHelp();
        return 0;
    }

    daoThreadSetRtPriority(NULL, 93);                       /* falls back + warns if not permitted */
    if (argc < 2) {
        ShowHelp();
        return 1;
    }
    DecodeArgs(argc, argv);
    return 0;
}
