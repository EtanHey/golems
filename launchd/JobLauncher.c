// Fixed-target supervisor. No shell and no caller-selected executable.
#include <CoreFoundation/CoreFoundation.h>
#include <mach-o/dyld.h>
#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static volatile sig_atomic_t child_pid = 0;
static void relay(int sig) {
    int saved = errno;
    if (child_pid > 0) kill((pid_t)child_pid, sig);
    errno = saved;
}
static int fail(const char *message) {
    fprintf(stderr, "JobLauncher: %s\n", message);
    return 127;
}
int main(int argc, char **argv) {
    // Block before reading metadata: even a signal during spawn must reach the child.
    sigset_t forwarded, original;
    sigemptyset(&forwarded);
    sigaddset(&forwarded, SIGTERM); sigaddset(&forwarded, SIGINT); sigaddset(&forwarded, SIGHUP);
    if (sigprocmask(SIG_BLOCK, &forwarded, &original)) return fail("block signals");
    struct sigaction action = {0};
    action.sa_handler = relay; sigemptyset(&action.sa_mask);
    if (sigaction(SIGTERM, &action, NULL) || sigaction(SIGINT, &action, NULL) || sigaction(SIGHUP, &action, NULL)) return fail("signal handlers");

    char executable[PATH_MAX], resolved[PATH_MAX], target[PATH_MAX];
    uint32_t size = sizeof(executable);
    if (_NSGetExecutablePath(executable, &size) || !realpath(executable, resolved)) return fail("executable path");
    char *slash = strrchr(resolved, '/');
    if (!slash) return fail("bundle path");
    *slash = '\0';
    if (strlen(resolved) + strlen("/../Info.plist") >= sizeof(executable)) return fail("bundle path too long");
    snprintf(executable, sizeof(executable), "%s/../Info.plist", resolved);
    CFURLRef url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)executable, strlen(executable), false);
    CFReadStreamRef stream = url ? CFReadStreamCreateWithFile(NULL, url) : NULL;
    if (!stream || !CFReadStreamOpen(stream)) return fail("open sealed Info.plist");
    CFPropertyListRef plist = CFPropertyListCreateWithStream(NULL, stream, 0, kCFPropertyListImmutable, NULL, NULL);
    CFReadStreamClose(stream); CFRelease(stream); CFRelease(url);
    if (!plist || CFGetTypeID(plist) != CFDictionaryGetTypeID()) return fail("invalid Info.plist");
    CFTypeRef program = CFDictionaryGetValue((CFDictionaryRef)plist, CFSTR("JobLauncherProgram"));
    if (!program || CFGetTypeID(program) != CFStringGetTypeID() ||
        !CFStringGetCString(program, target, sizeof(target), kCFStringEncodingUTF8) || target[0] != '/') return fail("absolute sealed program required");
    CFRelease(plist);

    char **args = calloc((size_t)argc + 1, sizeof(char *));
    if (!args) return fail("allocate arguments");
    args[0] = target;
    for (int i = 1; i < argc; i++) args[i] = argv[i];
    posix_spawnattr_t attr;
    if (posix_spawnattr_init(&attr)) return fail("spawn attributes");
    if (posix_spawnattr_setsigmask(&attr, &original) ||
        posix_spawnattr_setsigdefault(&attr, &forwarded) ||
        posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF)) return fail("spawn signals");
    pid_t pid;
    int error = posix_spawn(&pid, target, NULL, &attr, args, environ);
    posix_spawnattr_destroy(&attr); free(args);
    if (error) return fail(strerror(error));
    child_pid = pid;
    if (sigprocmask(SIG_SETMASK, &original, NULL)) { kill(pid, SIGKILL); return fail("restore signals"); }
    int status;
    while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) return fail("waitpid");
    child_pid = 0;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 127;
}
