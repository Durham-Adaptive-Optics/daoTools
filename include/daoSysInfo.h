/*
 * daoSysInfo.h -- what the CPUs, the threads and the GPUs are doing, read on demand.
 *
 * libdaoSysInfo reads, when asked:
 *   - each core: its load, whether it is isolated (isolcpus) or tickless (nohz_full);
 *   - the threads: the core each one runs on, the cores it may run on, its scheduling policy
 *     and priority, its CPU load, its context switches (involuntary ones on an isolated core
 *     mean jitter) and its migrations;
 *   - the NVIDIA GPUs: utilisation, memory, temperature, clocks, power, throttling.
 *
 * It is for the viewers (daoShmViewer.py through ctypes, daoSysInfo.py; the Rust viewers
 * through dlopen) and any tool that wants to check that a real-time setup is what it should be.
 * Linux only (/proc, /sys). It needs neither libdao nor CUDA: NVML is loaded at run time, and
 * without it there are simply no GPUs.
 *
 * Usage:
 *
 *     daoSysInfo *s = daoSysInfoOpen();
 *     daoSysInfoUpdate(s);                          // first reading: loads of 0
 *     sleep(1);
 *     daoSysInfoUpdate(s);                          // loads over the last second
 *     daoSysCore cores[256];
 *     int ncores = daoSysInfoCores(s, cores, 256);
 *     daoSysThread threads[512];
 *     int nthreads = daoSysInfoThreads(s, threads, 512, DAO_SYS_THREADS_PINNED);
 *     daoSysGpu gpus[16];
 *     int ngpus = daoSysInfoGpus(s, gpus, 16);
 *     daoSysInfoClose(s);
 *
 * The loads are averages between two calls of daoSysInfoUpdate. The getters return the last
 * reading; they copy up to max entries and return how many there are (more than max: the
 * rest was not copied, call again with a larger array). A handle is not thread-safe.
 *
 * The structures have fixed-size fields only, so that ctypes and Rust can mirror them.
 */
#ifndef DAO_SYS_INFO_H
#define DAO_SYS_INFO_H

#include <stdint.h>

#ifdef __cplusplus
extern "C"
{
#endif

/* The handle: the previous readings the loads are computed from, and NVML. */
typedef struct daoSysInfo daoSysInfo;

/* One core. The percentages are of the time between the last two updates. */
typedef struct
{
    int32_t id;       /* the core number, as in /proc/stat and taskset */
    int32_t online;   /* 0: offline (not in /proc/stat) */
    int32_t isolated; /* in /sys/devices/system/cpu/isolated (isolcpus=) */
    int32_t nohz;     /* in /sys/devices/system/cpu/nohz_full (nohz_full=) */
    float load;       /* busy: everything but idle and iowait, % */
    float user;       /* user + nice, % */
    float system;     /* % */
    float irq;        /* irq + softirq, % */
    float iowait;     /* % */
} daoSysCore;

/* daoSysInfoThreads: which threads. */
#define DAO_SYS_THREADS_RT 1         /* SCHED_FIFO or SCHED_RR */
#define DAO_SYS_THREADS_PINNED 2     /* real-time, or allowed on half the online cores or fewer */
#define DAO_SYS_THREADS_ALL 3        /* every thread */
#define DAO_SYS_THREADS_KERNEL 0x100 /* or'ed: the kernel's threads too (left out otherwise) */

/* One thread. nvcsw, nivcsw, nivcswRate and migrations are read for the real-time and pinned
 * threads only (DAO_SYS_THREADS_PINNED); they are 0 (migrations -1) for the others. */
typedef struct
{
    int32_t pid;         /* its process */
    int32_t tid;         /* the thread (tid == pid: the main thread) */
    char process[32];    /* the process's command name (15 characters at most) */
    char name[32];       /* the thread's name (pthread_setname_np) */
    int32_t cpu;         /* the core it last ran on */
    int32_t policy;      /* SCHED_OTHER 0, SCHED_FIFO 1, SCHED_RR 2, SCHED_BATCH 3, SCHED_IDLE 5 */
    int32_t priority;    /* real-time priority, 1-99 (0: not real-time) */
    int32_t nice;        /* -20..19 */
    float load;          /* % of one core between the last two updates */
    float nivcswRate;    /* involuntary context switches a second, between the last two updates */
    uint64_t nvcsw;      /* voluntary context switches (it waited: a semaphore, I/O), in total */
    uint64_t nivcsw;     /* involuntary ones (it was preempted), in total */
    int64_t migrations;  /* moves to another core, in total (-1: unknown, kernel without
                            CONFIG_SCHED_DEBUG) */
    int32_t ncpus;       /* how many cores it may run on */
    int32_t isolated;    /* it may run only on isolated cores */
    char affinity[64];   /* the cores it may run on, as a CPU list: "3", "18-19", "0-19" */
    int32_t kernel;      /* a kernel thread (kworker, ksoftirqd, migration...) */
} daoSysThread;

/* One NVIDIA GPU. A value this GPU or driver does not give is -1 (0 for memory). */
typedef struct
{
    int32_t index;       /* NVML's index (nvidia-smi's, not necessarily CUDA's) */
    char name[64];       /* e.g. "NVIDIA RTX A1000" */
    float util;          /* % of the time a kernel ran, over NVML's last sample period */
    float memUtil;       /* % of the time the memory was read or written */
    uint64_t memUsed;    /* bytes */
    uint64_t memTotal;   /* bytes */
    int32_t temperature; /* °C */
    int32_t smClock;     /* MHz */
    int32_t memClock;    /* MHz */
    int32_t power;       /* mW */
    uint64_t throttle;   /* why the clocks are lowered: NVML clock event reasons, bits
                            (0: none, 0x1: idle, 0x4: power cap, 0x20 / 0x40: thermal...) */
} daoSysGpu;

/* Opens a handle: finds the cores, the isolated and nohz_full ones, and NVML.
 * Returns NULL when out of memory. */
daoSysInfo *daoSysInfoOpen(void);

/* Closes the handle (NULL: nothing). */
void daoSysInfoClose(daoSysInfo *s);

/* Takes a reading of the cores, the threads and the GPUs; the loads are over the time since
 * the previous call (0 on the first one). Returns 0, or -1 when /proc cannot be read. */
int daoSysInfoUpdate(daoSysInfo *s);

/* Copies the cores of the last reading into out[0..max-1]. Returns how many cores there are. */
int daoSysInfoCores(daoSysInfo *s, daoSysCore *out, int max);

/* Copies the threads of the last reading selected by which (DAO_SYS_THREADS_RT, _PINNED or
 * _ALL, or'ed with DAO_SYS_THREADS_KERNEL to include the kernel's) into out[0..max-1].
 * Returns how many threads were selected. */
int daoSysInfoThreads(daoSysInfo *s, daoSysThread *out, int max, int which);

/* Copies the GPUs of the last reading into out[0..max-1]. Returns how many GPUs there are
 * (0 without NVML; daoSysInfoGpuStatus says why). */
int daoSysInfoGpus(daoSysInfo *s, daoSysGpu *out, int max);

/* Why there are no GPUs ("" when NVML works): no driver, NVML does not start, no GPU. */
const char *daoSysInfoGpuStatus(daoSysInfo *s);

#ifdef __cplusplus
}
#endif

#endif /* DAO_SYS_INFO_H */
