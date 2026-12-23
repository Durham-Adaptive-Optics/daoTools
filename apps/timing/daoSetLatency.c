/*
 * daoSetLatency: hold a CPU DMA latency request (/dev/cpu_dma_latency) while it runs,
 * so the CPUs stay out of deep sleep states. The request ends with the process.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <limits.h>
#include <errno.h>

static void ShowHelp(const char *argv0)
{
    printf("%s of " __DATE__ " at " __TIME__ "\n", argv0);
    printf("   Keeps the CPU wake-up latency at most <latency> us while it runs (Ctrl+C ends it).\n");
    printf("   usage:\n");
    printf("   %s <latency in us>\n", argv0);
    printf("   %s -h|--help     display this message and exit\n", argv0);
    printf("\n");
    printf("examples:\n");
    printf("  %s 0              keep the CPUs out of all sleep states\n", argv0);
    printf("  %s 10             allow sleep states waking up within 10 us\n", argv0);
    printf("  sudo %s 0         when /dev/cpu_dma_latency is not writable by this user\n", argv0);
}

/* 1 if any argument after the program name is "-h" or "--help" */
static int helpRequested(int argc, char **argv)
{
    int i;
    for (i = 1; i < argc; i++)
    {
        if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0)
        {
            return 1;
        }
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (helpRequested(argc, argv))
    {
        ShowHelp(argv[0]);
        return 0;
    }
    if (argc != 2)
    {
        ShowHelp(argv[0]);
        return 2;
    }
    char *end;
    errno = 0;
    long value = strtol(argv[1], &end, 10);
    if (*argv[1] == '\0' || *end != '\0' || errno != 0 || value < 0 || value > INT_MAX)
    {
        fprintf(stderr, "<latency>: '%s' is not a latency in us (0 or more)\n", argv[1]);
        return 2;
    }
    int l = (int)value;
    printf("setting latency to %d us\n", l);
    int fd = open("/dev/cpu_dma_latency", O_WRONLY);
    if (fd < 0)
    {
        perror("open /dev/cpu_dma_latency");
        return 1;
    }
    if (write(fd, &l, sizeof(l)) != sizeof(l))
    {
        perror("write to /dev/cpu_dma_latency");
        return 1;
    }
    while (1)
    {
        pause();      /* the request holds while the file is open */
    }
}
