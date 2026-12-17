/*
 * daoSysInfo.c -- the cores, the threads and the NVIDIA GPUs, read on demand.
 *
 * The public API and the structures are described in daoSysInfo.h. This file reads:
 *
 *   - the cores:   /proc/stat (the time each core spent in user, system, idle... since boot,
 *                  in clock ticks), and /sys/devices/system/cpu/{isolated,nohz_full};
 *   - the threads: /proc/<pid>/task/<tid>/stat (core, policy, priority, CPU time),
 *                  .../status (context switches), .../sched (migrations) and
 *                  sched_getaffinity() (the cores a thread may run on);
 *   - the GPUs:    NVML, the NVIDIA management library, opened with dlopen() so that
 *                  libdaoSysInfo neither needs CUDA to build nor a GPU to run.
 *
 * The loads are differences between two readings: /proc gives totals since boot, so each
 * update keeps the totals it read (per core, per thread) and the time it read them, and the
 * next update divides the differences by the time elapsed. The first update therefore gives
 * loads of 0.
 *
 * Cost: every update opens the stat file of every thread of the machine (a few thousand on a
 * desktop, a few milliseconds); status and sched are read only for the threads worth showing
 * (real-time or pinned). The viewers call it once or twice a second, on a non real-time core.
 */
#define _GNU_SOURCE
#include "daoSysInfo.h"

#include <ctype.h>
#include <dirent.h>
#include <dlfcn.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

/* PF_KTHREAD, in the flags field of /proc/<pid>/stat: the thread belongs to the kernel. */
#define DAO_PF_KTHREAD 0x00200000UL

/* NVML constants used below (nvml.h), so that nvml.h is not needed to build. */
#define DAO_NVML_TEMPERATURE_GPU 0
#define DAO_NVML_CLOCK_SM 1
#define DAO_NVML_CLOCK_MEM 2

/* ======================================================================== NVML, at run time */

/* The NVML types we use, with the same layout as nvml.h. */
typedef void *nvmlDevice_t;

typedef struct
{
    unsigned int gpu;    /* % of the time a kernel ran */
    unsigned int memory; /* % of the time the memory was read or written */
} nvmlUtilization_t;

typedef struct
{
    unsigned long long total; /* bytes */
    unsigned long long free;
    unsigned long long used;
} nvmlMemory_t;

/*
 * The NVML functions, found with dlsym(). Each returns an nvmlReturn_t: 0 is NVML_SUCCESS.
 * A missing optional one (an older or newer driver) is NULL and its value is left unknown.
 */
typedef struct
{
    void *lib;                                                /* dlopen() handle, NULL: no NVML */
    int (*init)(void);                                        /* nvmlInit_v2 */
    int (*shutdown)(void);                                    /* nvmlShutdown */
    int (*count)(unsigned int *);                             /* nvmlDeviceGetCount_v2 */
    int (*handle)(unsigned int, nvmlDevice_t *);              /* nvmlDeviceGetHandleByIndex_v2 */
    int (*name)(nvmlDevice_t, char *, unsigned int);          /* nvmlDeviceGetName */
    int (*util)(nvmlDevice_t, nvmlUtilization_t *);           /* nvmlDeviceGetUtilizationRates */
    int (*memory)(nvmlDevice_t, nvmlMemory_t *);              /* nvmlDeviceGetMemoryInfo */
    int (*temperature)(nvmlDevice_t, int, unsigned int *);    /* nvmlDeviceGetTemperature */
    int (*clock)(nvmlDevice_t, int, unsigned int *);          /* nvmlDeviceGetClockInfo */
    int (*power)(nvmlDevice_t, unsigned int *);               /* nvmlDeviceGetPowerUsage, mW */
    int (*reasons)(nvmlDevice_t, unsigned long long *);       /* ...ClocksEventReasons (throttle) */
} Nvml;

/* ================================================================================ the state */

/* The totals of one core line of /proc/stat, in clock ticks since boot. */
typedef struct
{
    unsigned long long user;
    unsigned long long nice;
    unsigned long long system;
    unsigned long long idle;
    unsigned long long iowait;
    unsigned long long irq;
    unsigned long long softirq;
    unsigned long long steal;
    int seen; /* 0 until the core was read once: no load yet */
} CoreTicks;

/* What the next update needs of a thread from this one, to compute its load and rate. */
typedef struct
{
    int tid;
    unsigned long long ticks;  /* utime + stime: its CPU time since it started, clock ticks */
    unsigned long long nivcsw; /* its involuntary context switches since it started */
} Prev;

/* The handle (opaque in daoSysInfo.h). */
struct daoSysInfo
{
    int ncores;              /* the cores the system knows of, online or not */
    long hz;                 /* clock ticks a second (sysconf(_SC_CLK_TCK), 100 on Linux) */
    CoreTicks *ticks;        /* the previous reading of each core [ncores] */
    daoSysCore *cores;       /* the last result of each core [ncores] */
    unsigned char *isolated; /* isolated[i]: core i is in isolcpus [ncores] */
    unsigned char *nohz;     /* nohz[i]: core i is in nohz_full [ncores] */
    Prev *prev;              /* the previous reading of each thread, sorted by tid [nprev] */
    int nprev;
    daoSysThread *threads;   /* every thread of the last update [nthreads], room for capthreads */
    int nthreads;
    int capthreads;
    double last;             /* CLOCK_MONOTONIC time of the last update, s (0: none yet) */
    Nvml nvml;
    int ngpus;
    daoSysGpu *gpus;         /* the last result of each GPU [ngpus] */
    char gpuStatus[128];     /* why there is no GPU, "" when NVML works */
};

/* ================================================================================== helpers */

/* The monotonic time, in seconds: the time between two updates, never affected by the clock
 * being set. */
static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

/*
 * Parses a kernel CPU list ("0-3,8,10-11", as in /sys/devices/system/cpu/isolated) into flags:
 * flags[i] = 1 for each core i listed. Cores >= n are ignored. flags is not cleared first.
 */
static void parse_cpulist(const char *s, unsigned char *flags, int n)
{
    while (*s)
    {
        /* the next number */
        while (*s && !isdigit((unsigned char)*s))
        {
            s++;
        }
        if (!*s)
        {
            break;
        }
        char *end;
        long first = strtol(s, &end, 10);
        long last = first;
        s = end;
        /* a range "a-b" */
        if (*s == '-')
        {
            last = strtol(s + 1, &end, 10);
            s = end;
        }
        for (long i = first; i <= last; i++)
        {
            if (i >= 0 && i < n)
            {
                flags[i] = 1;
            }
        }
    }
}

/* Reads a CPU list file (see parse_cpulist) into flags; a missing or empty file sets none. */
static void read_cpulist_file(const char *path, unsigned char *flags, int n)
{
    char buf[4096] = "";
    FILE *f = fopen(path, "r");
    if (!f)
    {
        return;
    }
    if (fgets(buf, sizeof buf, f))
    {
        parse_cpulist(buf, flags, n);
    }
    fclose(f);
}

/*
 * Writes flags as a kernel CPU list into out ("0-3,8"): the inverse of parse_cpulist. A list
 * too long for size ends with "..." (it does not happen with the 64 bytes of daoSysThread
 * for the usual masks: all the cores, a few ranges, one core).
 */
static void format_cpulist(const unsigned char *flags, int n, char *out, size_t size)
{
    size_t len = 0;
    out[0] = 0;
    for (int i = 0; i < n; i++)
    {
        if (!flags[i])
        {
            continue;
        }
        /* j: the end of the run of set flags starting at i */
        int j = i;
        while (j + 1 < n && flags[j + 1])
        {
            j++;
        }
        int written;
        if (j > i)
        {
            written = snprintf(out + len, size - len, "%s%d-%d", len ? "," : "", i, j);
        }
        else
        {
            written = snprintf(out + len, size - len, "%s%d", len ? "," : "", i);
        }
        if (written < 0 || (size_t)written >= size - len)
        {
            /* too long: cut, and say so */
            if (size > 4)
            {
                strcpy(out + size - 4, "...");
            }
            return;
        }
        len += (size_t)written;
        i = j;
    }
}

/* Reads a whole small file into buf (NUL-terminated). Returns its length, or -1. */
static int read_file(const char *path, char *buf, size_t size)
{
    FILE *f = fopen(path, "r");
    if (!f)
    {
        return -1;
    }
    size_t n = fread(buf, 1, size - 1, f);
    buf[n] = 0;
    fclose(f);
    return (int)n;
}

/* Reads a /proc/.../comm file (a command name, 15 characters at most) into out, without its
 * newline; "" when it cannot be read (the process ended). */
static void read_comm(const char *path, char *out, size_t size)
{
    char buf[64];
    out[0] = 0;
    if (read_file(path, buf, sizeof buf) <= 0)
    {
        return;
    }
    size_t len = strcspn(buf, "\n");
    if (len >= size)
    {
        len = size - 1;
    }
    memcpy(out, buf, len);
    out[len] = 0;
}

/* ============================================================================ NVML (GPUs) */

/*
 * Opens NVML and counts the GPUs. Without NVML (no NVIDIA driver), or when it does not start,
 * there are no GPUs and gpuStatus says why; nothing else is affected.
 */
static void nvml_load(daoSysInfo *s)
{
    Nvml *n = &s->nvml;
    n->lib = dlopen("libnvidia-ml.so.1", RTLD_NOW);
    if (!n->lib)
    {
        n->lib = dlopen("libnvidia-ml.so", RTLD_NOW);
    }
    if (!n->lib)
    {
        snprintf(s->gpuStatus, sizeof s->gpuStatus, "no NVML (libnvidia-ml.so.1): no NVIDIA driver");
        return;
    }

    /* the functions; dlsym returns a void *, stored through the field's address */
#define SYM(field, symbol) *(void **)&n->field = dlsym(n->lib, symbol)
    SYM(init, "nvmlInit_v2");
    SYM(shutdown, "nvmlShutdown");
    SYM(count, "nvmlDeviceGetCount_v2");
    SYM(handle, "nvmlDeviceGetHandleByIndex_v2");
    SYM(name, "nvmlDeviceGetName");
    SYM(util, "nvmlDeviceGetUtilizationRates");
    SYM(memory, "nvmlDeviceGetMemoryInfo");
    SYM(temperature, "nvmlDeviceGetTemperature");
    SYM(clock, "nvmlDeviceGetClockInfo");
    SYM(power, "nvmlDeviceGetPowerUsage");
    /* renamed in CUDA 12.2 (ClocksThrottleReasons -> ClocksEventReasons): either one */
    SYM(reasons, "nvmlDeviceGetCurrentClocksEventReasons");
    if (!n->reasons)
    {
        SYM(reasons, "nvmlDeviceGetCurrentClocksThrottleReasons");
    }
#undef SYM

    /* the three without which nothing can be read */
    if (!n->init || !n->count || !n->handle || n->init() != 0)
    {
        snprintf(s->gpuStatus, sizeof s->gpuStatus, "NVML does not start (driver not loaded?)");
        dlclose(n->lib);
        memset(n, 0, sizeof *n);
        return;
    }
    unsigned int count = 0;
    if (n->count(&count) != 0 || count == 0)
    {
        snprintf(s->gpuStatus, sizeof s->gpuStatus, "no NVIDIA GPU");
        count = 0;
    }
    s->ngpus = (int)count;
    s->gpus = calloc(count ? count : 1, sizeof(daoSysGpu));
    if (!s->gpus)
    {
        s->ngpus = 0;
    }
}

/* Reads every GPU. A value NVML cannot give (not supported by this GPU) stays -1. */
static void update_gpus(daoSysInfo *s)
{
    Nvml *n = &s->nvml;
    for (int i = 0; i < s->ngpus; i++)
    {
        daoSysGpu *g = &s->gpus[i];
        memset(g, 0, sizeof *g);
        g->index = i;
        g->util = -1;
        g->memUtil = -1;
        g->temperature = -1;
        g->smClock = -1;
        g->memClock = -1;
        g->power = -1;

        nvmlDevice_t d;
        if (n->handle((unsigned int)i, &d) != 0)
        {
            continue;
        }
        if (n->name)
        {
            n->name(d, g->name, sizeof g->name);
        }
        nvmlUtilization_t u;
        if (n->util && n->util(d, &u) == 0)
        {
            g->util = (float)u.gpu;
            g->memUtil = (float)u.memory;
        }
        nvmlMemory_t m;
        if (n->memory && n->memory(d, &m) == 0)
        {
            g->memUsed = m.used;
            g->memTotal = m.total;
        }
        unsigned int v;
        if (n->temperature && n->temperature(d, DAO_NVML_TEMPERATURE_GPU, &v) == 0)
        {
            g->temperature = (int32_t)v;
        }
        if (n->clock && n->clock(d, DAO_NVML_CLOCK_SM, &v) == 0)
        {
            g->smClock = (int32_t)v;
        }
        if (n->clock && n->clock(d, DAO_NVML_CLOCK_MEM, &v) == 0)
        {
            g->memClock = (int32_t)v;
        }
        if (n->power && n->power(d, &v) == 0)
        {
            g->power = (int32_t)v;
        }
        unsigned long long reasons;
        if (n->reasons && n->reasons(d, &reasons) == 0)
        {
            g->throttle = reasons;
        }
    }
}

/* ================================================================================ the cores */

/*
 * Reads /proc/stat: one line per online core, "cpuN user nice system idle iowait irq softirq
 * steal ...", totals since boot. The loads are the differences with the previous reading,
 * as percentages of all the time that passed on that core. A core not listed is offline.
 * Returns 0, or -1 when /proc/stat cannot be read.
 */
static int update_cores(daoSysInfo *s)
{
    FILE *f = fopen("/proc/stat", "r");
    if (!f)
    {
        return -1;
    }
    for (int i = 0; i < s->ncores; i++)
    {
        s->cores[i].online = 0;
    }
    char line[512];
    while (fgets(line, sizeof line, f))
    {
        /* "cpu0 ...", not the "cpu ..." line of the totals */
        if (strncmp(line, "cpu", 3) != 0 || !isdigit((unsigned char)line[3]))
        {
            continue;
        }
        int id;
        CoreTicks t = {0};
        int fields = sscanf(line + 3, "%d %llu %llu %llu %llu %llu %llu %llu %llu", &id, &t.user, &t.nice,
                            &t.system, &t.idle, &t.iowait, &t.irq, &t.softirq, &t.steal);
        if (fields < 5 || id < 0 || id >= s->ncores)
        {
            continue;
        }
        daoSysCore *c = &s->cores[id];
        CoreTicks *p = &s->ticks[id];
        c->online = 1;
        if (p->seen)
        {
            double user = (double)(t.user + t.nice) - (double)(p->user + p->nice);
            double sys = (double)t.system - (double)p->system;
            double idle = (double)t.idle - (double)p->idle;
            double iowait = (double)t.iowait - (double)p->iowait;
            double irq = (double)(t.irq + t.softirq) - (double)(p->irq + p->softirq);
            double steal = (double)t.steal - (double)p->steal;
            double total = user + sys + idle + iowait + irq + steal;
            if (total > 0)
            {
                c->user = (float)(100 * user / total);
                c->system = (float)(100 * sys / total);
                c->irq = (float)(100 * irq / total);
                c->iowait = (float)(100 * iowait / total);
                /* busy: all but idle and waiting for I/O (as top and htop) */
                c->load = (float)(100 * (total - idle - iowait) / total);
            }
        }
        t.seen = 1;
        *p = t;
    }
    fclose(f);
    return 0;
}

/* ============================================================================== the threads */

/* qsort / bsearch order of Prev: by tid. */
static int prev_cmp(const void *a, const void *b)
{
    int x = ((const Prev *)a)->tid;
    int y = ((const Prev *)b)->tid;
    return (x > y) - (x < y);
}

/* The previous reading of thread tid, or NULL (a new thread, or the first update). */
static const Prev *prev_find(const daoSysInfo *s, int tid)
{
    if (s->nprev == 0)
    {
        return NULL;
    }
    Prev key = {tid, 0, 0};
    return bsearch(&key, s->prev, (size_t)s->nprev, sizeof(Prev), prev_cmp);
}

/* The number after name in a /proc/.../status text ("\nname:\t123"), 0 when absent. */
static unsigned long long status_field(const char *status, const char *name)
{
    const char *p = strstr(status, name);
    if (!p)
    {
        return 0;
    }
    return strtoull(p + strlen(name), NULL, 10);
}

/*
 * The details read only for the threads worth showing (dir: /proc/<pid>/task/<tid>):
 * the context switches (status) and the migrations (sched; the field exists only with
 * CONFIG_SCHED_DEBUG kernels, otherwise -1).
 */
static void thread_details(daoSysThread *t, const char *dir)
{
    char path[320];
    char buf[4096];
    snprintf(path, sizeof path, "%s/status", dir);
    if (read_file(path, buf, sizeof buf) > 0)
    {
        t->nvcsw = status_field(buf, "\nvoluntary_ctxt_switches:");
        t->nivcsw = status_field(buf, "\nnonvoluntary_ctxt_switches:");
    }
    t->migrations = -1;
    snprintf(path, sizeof path, "%s/sched", dir);
    if (read_file(path, buf, sizeof buf) > 0)
    {
        const char *p = strstr(buf, "se.nr_migrations");
        if (p)
        {
            p = strchr(p, ':');
        }
        if (p)
        {
            t->migrations = strtoll(p + 1, NULL, 10);
        }
    }
}

/* Appends t to the threads of this update, growing the array. Returns 0, or -1 (no memory). */
static int add_thread(daoSysInfo *s, const daoSysThread *t)
{
    if (s->nthreads == s->capthreads)
    {
        int cap = s->capthreads ? 2 * s->capthreads : 256;
        daoSysThread *bigger = realloc(s->threads, (size_t)cap * sizeof *bigger);
        if (!bigger)
        {
            return -1;
        }
        s->threads = bigger;
        s->capthreads = cap;
    }
    s->threads[s->nthreads] = *t;
    s->nthreads++;
    return 0;
}

/* Is t worth showing among the "pinned" threads: real-time, or allowed on half the online
 * cores or fewer (a session limited to a large housekeeping set is not, one or two cores is). */
static int is_pinned(const daoSysThread *t, int online)
{
    int rt = t->policy == SCHED_FIFO || t->policy == SCHED_RR;
    return rt || (t->ncpus > 0 && 2 * t->ncpus <= online);
}

/*
 * Parses /proc/<pid>/task/<tid>/stat into t (name, kernel flag, nice, core, priority,
 * policy) and *ticks (utime + stime). Returns 0, or -1 when the line cannot be parsed.
 *
 * The line is "tid (name) state ppid ...": the name may itself hold spaces and parentheses,
 * so the fields are counted from the last ')'. Field numbers as in proc(5): 9 flags,
 * 14 utime, 15 stime, 19 nice, 39 processor, 40 rt_priority, 41 policy.
 */
static int parse_stat(char *line, daoSysThread *t, unsigned long long *ticks)
{
    char *open = strchr(line, '(');
    char *close = strrchr(line, ')');
    if (!open || !close || close < open || close[1] == 0)
    {
        return -1;
    }
    size_t len = (size_t)(close - open - 1);
    if (len >= sizeof t->name)
    {
        len = sizeof t->name - 1;
    }
    memcpy(t->name, open + 1, len);
    t->name[len] = 0;

    unsigned long long utime = 0;
    unsigned long long stime = 0;
    long field = 3; /* the first field after ") " is the state, field 3 */
    char *save = NULL;
    for (char *tok = strtok_r(close + 2, " ", &save); tok; tok = strtok_r(NULL, " ", &save))
    {
        if (field == 9)
        {
            t->kernel = (strtoul(tok, NULL, 10) & DAO_PF_KTHREAD) != 0;
        }
        else if (field == 14)
        {
            utime = strtoull(tok, NULL, 10);
        }
        else if (field == 15)
        {
            stime = strtoull(tok, NULL, 10);
        }
        else if (field == 19)
        {
            t->nice = atoi(tok);
        }
        else if (field == 39)
        {
            t->cpu = atoi(tok);
        }
        else if (field == 40)
        {
            t->priority = atoi(tok);
        }
        else if (field == 41)
        {
            t->policy = atoi(tok);
            break; /* nothing needed after it */
        }
        field++;
    }
    *ticks = utime + stime;
    return 0;
}

/*
 * Reads the cores thread tid may run on (sched_getaffinity): t->ncpus, t->affinity (as a
 * CPU list) and t->isolated (all of them isolated). flags is scratch space of ncores bytes.
 */
static void read_affinity(const daoSysInfo *s, daoSysThread *t, unsigned char *flags)
{
    cpu_set_t set;
    CPU_ZERO(&set);
    memset(flags, 0, (size_t)s->ncores);
    if (sched_getaffinity(t->tid, sizeof set, &set) != 0)
    {
        return; /* the thread ended meanwhile */
    }
    int all_isolated = 1;
    for (int i = 0; i < s->ncores && i < CPU_SETSIZE; i++)
    {
        if (CPU_ISSET(i, &set))
        {
            flags[i] = 1;
            t->ncpus++;
            if (!s->isolated[i])
            {
                all_isolated = 0;
            }
        }
    }
    t->isolated = t->ncpus > 0 && all_isolated;
    format_cpulist(flags, s->ncores, t->affinity, sizeof t->affinity);
}

/*
 * Walks /proc/<pid>/task/<tid> for every thread of every process: each one is read (all
 * of them are needed for the next update's loads), and the pinned ones (is_pinned) get
 * their context switches and migrations too. dt: seconds since the previous update (0:
 * first update, no loads). Threads that end during the walk are skipped silently.
 * Returns 0, or -1 when /proc cannot be opened.
 */
static int update_threads(daoSysInfo *s, double dt)
{
    DIR *proc = opendir("/proc");
    if (!proc)
    {
        return -1;
    }
    int online = 0;
    for (int i = 0; i < s->ncores; i++)
    {
        online += s->cores[i].online;
    }
    Prev *next = NULL; /* this update's readings, for the next one */
    int nnext = 0;
    int capnext = 0;
    unsigned char *flags = calloc((size_t)s->ncores, 1);
    if (!flags)
    {
        closedir(proc);
        return -1;
    }
    s->nthreads = 0;

    struct dirent *pe;
    while ((pe = readdir(proc)))
    {
        /* the processes are the numeric entries */
        if (!isdigit((unsigned char)pe->d_name[0]))
        {
            continue;
        }
        int pid = atoi(pe->d_name);
        char path[64];
        char process[32];
        snprintf(path, sizeof path, "/proc/%d/comm", pid);
        read_comm(path, process, sizeof process);
        snprintf(path, sizeof path, "/proc/%d/task", pid);
        DIR *task = opendir(path);
        if (!task)
        {
            continue; /* the process ended */
        }

        struct dirent *te;
        while ((te = readdir(task)))
        {
            if (!isdigit((unsigned char)te->d_name[0]))
            {
                continue;
            }
            daoSysThread t;
            memset(&t, 0, sizeof t);
            t.pid = pid;
            t.tid = atoi(te->d_name);
            t.migrations = -1;
            snprintf(t.process, sizeof t.process, "%s", process);

            char dir[288];
            char statpath[320];
            char line[1024];
            unsigned long long ticks = 0;
            snprintf(dir, sizeof dir, "/proc/%d/task/%d", pid, t.tid);
            snprintf(statpath, sizeof statpath, "%s/stat", dir);
            if (read_file(statpath, line, sizeof line) <= 0 || parse_stat(line, &t, &ticks) != 0)
            {
                continue; /* the thread ended */
            }

            /* its load: CPU time used since the previous update, over the time elapsed */
            const Prev *p = prev_find(s, t.tid);
            if (p && dt > 0 && ticks >= p->ticks)
            {
                t.load = (float)(100.0 * (double)(ticks - p->ticks) / (double)s->hz / dt);
            }
            read_affinity(s, &t, flags);
            if (is_pinned(&t, online))
            {
                thread_details(&t, dir);
                if (p && dt > 0 && t.nivcsw >= p->nivcsw)
                {
                    t.nivcswRate = (float)((double)(t.nivcsw - p->nivcsw) / dt);
                }
            }
            if (add_thread(s, &t) != 0)
            {
                break;
            }

            /* remembered for the next update */
            if (nnext == capnext)
            {
                capnext = capnext ? 2 * capnext : 1024;
                Prev *bigger = realloc(next, (size_t)capnext * sizeof *bigger);
                if (!bigger)
                {
                    break;
                }
                next = bigger;
            }
            next[nnext].tid = t.tid;
            next[nnext].ticks = ticks;
            next[nnext].nivcsw = t.nivcsw;
            nnext++;
        }
        closedir(task);
    }
    closedir(proc);
    free(flags);

    /* sorted by tid, for prev_find's bsearch */
    if (nnext > 0)
    {
        qsort(next, (size_t)nnext, sizeof *next, prev_cmp);
    }
    free(s->prev);
    s->prev = next;
    s->nprev = nnext;
    return 0;
}

/* ============================================================================== the API */

daoSysInfo *daoSysInfoOpen(void)
{
    daoSysInfo *s = calloc(1, sizeof *s);
    if (!s)
    {
        return NULL;
    }
    /* all the cores the system knows of: some may be offline now, and come back */
    long n = sysconf(_SC_NPROCESSORS_CONF);
    s->ncores = n > 0 ? (int)n : 1;
    s->hz = sysconf(_SC_CLK_TCK);
    if (s->hz <= 0)
    {
        s->hz = 100;
    }
    s->ticks = calloc((size_t)s->ncores, sizeof *s->ticks);
    s->cores = calloc((size_t)s->ncores, sizeof *s->cores);
    s->isolated = calloc((size_t)s->ncores, 1);
    s->nohz = calloc((size_t)s->ncores, 1);
    if (!s->ticks || !s->cores || !s->isolated || !s->nohz)
    {
        daoSysInfoClose(s);
        return NULL;
    }
    /* set at boot (isolcpus=, nohz_full=): read once */
    read_cpulist_file("/sys/devices/system/cpu/isolated", s->isolated, s->ncores);
    read_cpulist_file("/sys/devices/system/cpu/nohz_full", s->nohz, s->ncores);
    for (int i = 0; i < s->ncores; i++)
    {
        s->cores[i].id = i;
        s->cores[i].isolated = s->isolated[i];
        s->cores[i].nohz = s->nohz[i];
    }
    nvml_load(s);
    return s;
}

void daoSysInfoClose(daoSysInfo *s)
{
    if (!s)
    {
        return;
    }
    if (s->nvml.lib)
    {
        if (s->nvml.shutdown)
        {
            s->nvml.shutdown();
        }
        dlclose(s->nvml.lib);
    }
    free(s->ticks);
    free(s->cores);
    free(s->isolated);
    free(s->nohz);
    free(s->prev);
    free(s->threads);
    free(s->gpus);
    free(s);
}

int daoSysInfoUpdate(daoSysInfo *s)
{
    if (!s)
    {
        return -1;
    }
    double t = now();
    double dt = s->last > 0 ? t - s->last : 0;
    /* the cores first: update_threads counts the online ones */
    if (update_cores(s) != 0)
    {
        return -1;
    }
    if (update_threads(s, dt) != 0)
    {
        return -1;
    }
    update_gpus(s);
    s->last = t;
    return 0;
}

int daoSysInfoCores(daoSysInfo *s, daoSysCore *out, int max)
{
    if (!s)
    {
        return 0;
    }
    for (int i = 0; i < s->ncores && i < max; i++)
    {
        out[i] = s->cores[i];
    }
    return s->ncores;
}

int daoSysInfoThreads(daoSysInfo *s, daoSysThread *out, int max, int which)
{
    if (!s)
    {
        return 0;
    }
    int kernel = (which & DAO_SYS_THREADS_KERNEL) != 0;
    which &= ~DAO_SYS_THREADS_KERNEL;
    int online = 0;
    for (int i = 0; i < s->ncores; i++)
    {
        online += s->cores[i].online;
    }
    int n = 0;
    for (int i = 0; i < s->nthreads; i++)
    {
        const daoSysThread *t = &s->threads[i];
        if (t->kernel && !kernel)
        {
            continue;
        }
        int rt = t->policy == SCHED_FIFO || t->policy == SCHED_RR;
        int keep = which == DAO_SYS_THREADS_ALL || (which == DAO_SYS_THREADS_RT && rt)
                   || (which == DAO_SYS_THREADS_PINNED && is_pinned(t, online));
        if (!keep)
        {
            continue;
        }
        /* counted even when out is full: the caller learns how many there are */
        if (n < max)
        {
            out[n] = *t;
        }
        n++;
    }
    return n;
}

int daoSysInfoGpus(daoSysInfo *s, daoSysGpu *out, int max)
{
    if (!s)
    {
        return 0;
    }
    for (int i = 0; i < s->ngpus && i < max; i++)
    {
        out[i] = s->gpus[i];
    }
    return s->ngpus;
}

const char *daoSysInfoGpuStatus(daoSysInfo *s)
{
    if (!s)
    {
        return "";
    }
    return s->gpuStatus;
}
