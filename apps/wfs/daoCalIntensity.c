/*****************************************************************************
  DAO project - daoCalIntensity.c
  s.cetre

  Real-time loop: calibrate (bg/ff) + extract + normalize intensity
  for valid pupil pixels in a single pass — no intermediate SHM.

  Input SHMs:
    raw       : raw camera image (float or uint16)
    ff        : flat field (float)
    bg        : background (float)
    validPix  : valid pixel mask (uint32, 1=valid)
    illumPix: valid sub-aperture pixel mask (uint32, 1=in subaperture)

  Output SHM:
    intensity : normalized intensity for each valid pixel (float)

  Usage:
    daoCalIntensity -S <raw> <ff> <bg> <ref> <validPix> <illumPix> <intensity> [-s <semNb>] -L
 *****************************************************************************/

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
 #include <sys/time.h>
 
 #include "dao.h"
 #include "daoTools.h"
 
 /*==========================================================================*/
 static int sExit = 0;
 
 uid_t euid_real;
 uid_t euid_called;
 uid_t suid;
 
 char rawShmName[DAO_SHM_NAME_LEN];
 char ffShmName[DAO_SHM_NAME_LEN];
 char bgShmName[DAO_SHM_NAME_LEN];
 char refShmName[DAO_SHM_NAME_LEN];
 char validPixShmName[DAO_SHM_NAME_LEN];
 char illumPixShmName[DAO_SHM_NAME_LEN];
 char intensityShmName[DAO_SHM_NAME_LEN];
 int  semNb = DAO_SEM_AUTO;   // -s: a fixed semaphore; default: one of its own
 
 static int end = 0;
 static int partMode = 0;         /* -P: packet by packet (daoToolsPartRun) */
 static long long partSpinNs = 0; /* -P <spin_ns> */
 static void endme(int _a) { (void)_a; end = 1; }
 
 static char *sArgv0 = NULL;
 
 /*--------------------------------------------------------------------------*/
 static void ShowHelp(void)
 {
     printf("%s of " __DATE__ " at " __TIME__ "\n", sArgv0);
     printf("   Calibrate (bg/ff) + extract + normalize intensity in one pass.\n");
     printf("   arguments:\n");
     printf("   -h, --help       display this message and exit\n");
     printf("   -d <level>       log level: 0 warnings and errors (default), 1 info, 2 debug, 3 trace\n");
     printf("   [-s <semNb>]     semaphore on raw SHM (default: one of its own)\n");
     printf("   -S <raw> <ff> <bg> <ref> <validPix> <illumPix> <intensity>\n");
     daoToolsPartHelp();
     printf("   -L               start the real-time loop (after the other options)\n");
     printf("\n");
     printf("examples:\n");
     printf("  %s -S /tmp/wfsIm.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/wfsRef.im.shm /tmp/wfsValidPix.im.shm /tmp/wfsIllumPix.im.shm /tmp/wfsSignal.im.shm -L\n", sArgv0);
     printf("  %s -s 2 -S /tmp/wfsIm.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/wfsRef.im.shm /tmp/wfsValidPix.im.shm /tmp/wfsIllumPix.im.shm /tmp/wfsSignal.im.shm -L\n", sArgv0);
     printf("  %s -P 0 -S /tmp/wfsIm.im.shm /tmp/wfsFf.im.shm /tmp/wfsBg.im.shm /tmp/wfsRef.im.shm /tmp/wfsValidPix.im.shm /tmp/wfsIllumPix.im.shm /tmp/wfsSignal.im.shm -L\n", sArgv0);
 }
 
 /*--------------------------------------------------------------------------*/
 /* -P: the valid pixels of each packet calibrated as soon as it is there, their sum
  * made in pixel order (the same as on the whole frame), the outputs at the end
  * (daoToolsPartRun) */
 typedef struct
 {
     IMAGE *raw, *ff, *bg, *ref, *illum, *out;
     int *lut, nValid;
     float *rawf, *cal, *aux1, *aux2, *aux3;    /* Norm: w, bgp, refTerm; else: ref, -, - */
     uint32_t *lutStart;                      /* input packet p: lut[lutStart[p] .. lutStart[p+1]-1] */
     uint32_t count;
     daoToolsPartInOrder order;
     float sum, sumRef;
     const void *frame;
     unsigned long cnt0Ref, cnt0Illum, cnt0Ff, cnt0Bg;
     char status[96];
 } IntCtx;

 static int intSetup(void *c)
 {
     IntCtx *x = c;
     free(x->lutStart);
     x->count = x->raw[0].md[0].partCount;
     x->lutStart = malloc(sizeof(uint32_t) * (x->count + 1));
     int i = 0;
     for (uint32_t p = 0; p <= x->count; p++)
     {
         while (i < x->nValid && (uint32_t)x->lut[i] < x->raw[0].md[0].partStart[p])
         {
             i++;
         }
         x->lutStart[p] = (uint32_t)i;
     }
     return DAO_SUCCESS;
 }

 static void intPacketSum(IntCtx *x, uint16_t id, const uint32_t *illum)
 {
     uint32_t from, to;
     daoToolsPartInOrderAdd(&x->order, id, &from, &to);
     for (uint32_t p = from; p < to; p++)
     {
         x->sum = daoCalIntensitySum(x->cal, x->lut, illum, (int)x->lutStart[p], (int)x->lutStart[p + 1], x->sum);
     }
 }

 static int intFrameStart(void *c, uint64_t frame)
 {
     IntCtx *x = c;
     (void)frame;
     daoToolsPartInOrderStart(&x->order, x->raw);
     x->sum = 0.0f;
     return DAO_SUCCESS;
 }

 static void intPacket(void *c, uint64_t frame, uint16_t id, uint32_t pos, uint32_t nb, const void *in)
 {
     IntCtx *x = c;
     (void)frame; (void)pos; (void)nb;
     if (id >= x->count)
     {
         return;
     }
     daoCalIntensityRange(in, x->raw[0].md[0].atype, x->ff[0].array.F, x->bg[0].array.F, x->ref[0].array.F,
                          x->lut, (int)x->lutStart[id], (int)x->lutStart[id + 1], x->rawf, x->cal, x->aux1);
     intPacketSum(x, id, x->illum[0].array.UI32);
 }

 static void intFrameEnd(void *c, uint64_t frame)
 {
     IntCtx *x = c;
     daoCalIntensityOut(x->cal, x->aux1, x->lut, x->illum[0].array.UI32, x->nValid, x->sum,
                        (float *)daoShmWriteFrame(x->out));
     x->out[0].md[0].cnt2 = frame;                  /* frame ID: the input's frame number */
     daoShmSetDataPartFinalize(&x->out[0]);
 }

 static void intWhole(void *c)
 {
     IntCtx *x = c;
     x->sum = daoCalIntensityFrame(x->raw, x->ff, x->bg, x->ref, x->illum, x->lut, x->nValid, x->cal, x->aux1,
                                   x->out[0].array.F);
     x->out[0].md[0].cnt2 = x->raw[0].md[0].cnt2;    // Propagate frame counter from raw image
     daoShmSetDataPartFinalize(&x->out[0]);         // Release semaphore, notify consumers
 }

 static const char *intStatus(void *c)
 {
     IntCtx *x = c;
     snprintf(x->status, sizeof x->status, ", sum %.3f, %d valid pixels", x->sum, x->nValid);
     return x->status;
 }

 static int realTimeLoop()
 {
     daoToolsOnExitSignals(endme);   // Ctrl+C, kill, tmux kill-session

     IMAGE *rawShm       = (IMAGE*) malloc(sizeof(IMAGE));
     IMAGE *ffShm        = (IMAGE*) malloc(sizeof(IMAGE));
     IMAGE *bgShm        = (IMAGE*) malloc(sizeof(IMAGE));
     IMAGE *refShm       = (IMAGE*) malloc(sizeof(IMAGE));
     IMAGE *validPixShm  = (IMAGE*) malloc(sizeof(IMAGE));
     IMAGE *illumPixShm  = (IMAGE*) malloc(sizeof(IMAGE));
     IMAGE *intensityShm = (IMAGE*) malloc(sizeof(IMAGE));
 
     daoToolsShmOpen(rawShmName,       &rawShm[0]);
     daoToolsShmOpen(ffShmName,        &ffShm[0]);
     daoToolsShmOpen(bgShmName,        &bgShm[0]);
     daoToolsShmOpen(refShmName,       &refShm[0]);
     daoToolsShmOpen(validPixShmName,  &validPixShm[0]);
     daoToolsShmOpen(illumPixShmName,  &illumPixShm[0]);
     daoToolsShmOpen(intensityShmName, &intensityShm[0]);
 
     int imSize = rawShm[0].md[0].size[0] * rawShm[0].md[0].size[1];
     daoToolsShmCheck(validPixShm, validPixShmName, _DATATYPE_UINT32, imSize);

     // ----------------------------------------------------------------
     // Build LUT of valid pixel indices over the full image (done once)
     // ----------------------------------------------------------------
     int nValid = 0;
     for (int i = 0; i < imSize; i++)
     {
         if (validPixShm[0].array.UI32[i] == 1)
         {
             nValid++;
         }
     }
 
     daoInfo("Valid pixels: %d / %d\n", nValid, imSize);

     int *lut = (int*) malloc(nValid * sizeof(int));
     int  k = 0;
     for (int i = 0; i < imSize; i++)
     {
         if (validPixShm[0].array.UI32[i] == 1)
         {
             lut[k++] = i;
         }
     }
     // the maps are read at the valid pixels only: up to the last one
     long used = nValid > 0 ? lut[nValid - 1] + 1 : 0;
     daoToolsShmCheck(ffShm, ffShmName, _DATATYPE_FLOAT, used);
     daoToolsShmCheck(bgShm, bgShmName, _DATATYPE_FLOAT, used);
     daoToolsShmCheck(refShm, refShmName, _DATATYPE_FLOAT, used);
     daoToolsShmCheck(illumPixShm, illumPixShmName, _DATATYPE_UINT32, used);
     daoToolsShmCheck(intensityShm, intensityShmName, _DATATYPE_FLOAT, nValid);
 
     // Temporary calibrated pixel buffer (avoids recomputing for normalization)
     float *cal = (float*) malloc(nValid * sizeof(float));
     float *ref = (float*) malloc(nValid * sizeof(float));
 
     // Detect raw image type
     int rawType = rawShm[0].md[0].atype;
     daoInfo("Raw image type: %d\n", rawType);
 
     daoInfo("Entering real-time loop\n");
     float *rawf = (float*) malloc(nValid * sizeof(float));   /* -P: the raw pixels of a packet, as float */
     IntCtx ictx = { .raw = rawShm, .ff = ffShm, .bg = bgShm, .ref = refShm, .illum = illumPixShm,
                     .out = intensityShm, .lut = lut, .nValid = nValid, .rawf = rawf, .cal = cal, .aux1 = ref };
     daoToolsPartStage st = { .in = rawShm, .semNb = semNb, .part = partMode, .spinNs = partSpinNs, .ctx = &ictx,
                              .setup = intSetup, .frameStart = intFrameStart, .packet = intPacket,
                              .frameEnd = intFrameEnd, .whole = intWhole, .status = intStatus };
     daoToolsPartRun(&st, &end);
     free(ictx.lutStart);
     free(rawf);

 
     free(lut);
     free(cal);
     free(ref);

     printf("\n");
     daoInfo("EXITING MAIN LOOP\n");
     daoToolsShmRelease(&rawShm);
     daoToolsShmRelease(&ffShm);
     daoToolsShmRelease(&bgShm);
     daoToolsShmRelease(&refShm);
     daoToolsShmRelease(&validPixShm);
     daoToolsShmRelease(&illumPixShm);
     daoToolsShmRelease(&intensityShm);
     return 0;
 }
 
 /*--------------------------------------------------------------------------*/
 static void DecodeArgs(int argc, char **argv)
 {
     char *str;
     int   a1;
 
     argv += 1; argc -= 1;
 
     while (argc-- > 0)
     {
         daoDebug("DecodeArgs: working on '%s'/%d\n", *argv, argc);
         str = *argv++;
         if (str[0] != '-')
         {
             daoError("Do not know arg '%s'\n", str);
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
                 (void)usleep(a1);
                 break;
             case 'S':
                 daoToolsArgNameNext(&argc, &argv, str, rawShmName, sizeof rawShmName);
                 daoToolsArgNameNext(&argc, &argv, str, ffShmName, sizeof ffShmName);
                 daoToolsArgNameNext(&argc, &argv, str, bgShmName, sizeof bgShmName);
                 daoToolsArgNameNext(&argc, &argv, str, refShmName, sizeof refShmName);
                 daoToolsArgNameNext(&argc, &argv, str, validPixShmName, sizeof validPixShmName);
                 daoToolsArgNameNext(&argc, &argv, str, illumPixShmName, sizeof illumPixShmName);
                 daoToolsArgNameNext(&argc, &argv, str, intensityShmName, sizeof intensityShmName);
                 daoInfo("raw        : %s\n", rawShmName);
                 daoInfo("flatfield  : %s\n", ffShmName);
                 daoInfo("background : %s\n", bgShmName);
                 daoInfo("reference  : %s\n", refShmName);
                 daoInfo("validPix   : %s\n", validPixShmName);
                 daoInfo("illumPix   : %s\n", illumPixShmName);
                 daoInfo("intensity  : %s\n", intensityShmName);
                 break;
             case 's':
                 semNb = daoToolsArgInt(&argc, &argv, str);
                 daoInfo("semNb      : %d\n", semNb);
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

     daoThreadSetRtPriority(NULL, 93);

     if (argc < 2)
     {                    /* nothing to do: say how */
         ShowHelp();
         return 1;
     }
     DecodeArgs(argc, argv);
     return sExit;
 }
 /*==========================================================================*/