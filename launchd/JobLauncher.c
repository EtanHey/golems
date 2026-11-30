// Fixed-target supervisor. The builder prepends the escaped, compiled target.
// No runtime metadata, shell, or caller-selected executable.
#include <errno.h>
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
    // Block before spawn: even a signal during spawn must reach the child.
    sigset_t forwarded, original;
    sigemptyset(&forwarded);
    sigaddset(&forwarded, SIGTERM); sigaddset(&forwarded, SIGINT); sigaddset(&forwarded, SIGHUP);
    if (sigprocmask(SIG_BLOCK, &forwarded, &original)) return fail("block signals");
    struct sigaction action = {0};
    action.sa_handler = relay; sigemptyset(&action.sa_mask);
    if (sigaction(SIGTERM, &action, NULL) || sigaction(SIGINT, &action, NULL) || sigaction(SIGHUP, &action, NULL)) return fail("signal handlers");

    char **args = calloc((size_t)argc + 1, sizeof(char *));
    if (!args) return fail("allocate arguments");
    args[0] = (char *)target;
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
    // Observe exit without reaping: the zombie pins its pid until relay is disabled.
    siginfo_t observed;
    while (waitid(P_PID, (id_t)pid, &observed, WEXITED | WNOWAIT) < 0)
        if (errno != EINTR) return fail("waitid");
    if (sigprocmask(SIG_BLOCK, &forwarded, NULL)) return fail("block before reap");
    child_pid = 0;
    int status;
    while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) return fail("waitpid");
    if (sigprocmask(SIG_SETMASK, &original, NULL)) return fail("restore after reap");
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) {
        int sig = WTERMSIG(status);
        action.sa_handler = SIG_DFL;
        if (sig != SIGKILL && sigaction(sig, &action, NULL)) return fail("reset child signal");
        sigset_t unblocked;
        sigemptyset(&unblocked); sigaddset(&unblocked, sig);
        if (sigprocmask(SIG_UNBLOCK, &unblocked, NULL)) return fail("unblock child signal");
        raise(sig);
        _exit(128 + sig); // Only a fallback if the signal cannot terminate us.
    }
    return 127;
}
