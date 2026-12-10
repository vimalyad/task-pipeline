/* Runs a command as the unprivileged "candidate" account.
 *
 * Installed setuid root by tests/Dockerfile, so the verifier needs no privileges of
 * its own: any user can start a graded program under an account that owns nothing,
 * cannot read the private cases and cannot signal the verifier.
 * usage: task-drop /absolute/program [arg ...]
 */
#define _GNU_SOURCE
#include <grp.h>
#include <pwd.h>
#include <sys/types.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 2 || argv[1][0] != '/') return 64;
    struct passwd *pw = getpwnam("candidate");
    if (pw == NULL || pw->pw_uid == 0 || pw->pw_gid == 0) return 70;
    if (setgroups(0, NULL) != 0 || setgid(pw->pw_gid) != 0 || setuid(pw->pw_uid) != 0) return 71;
    if (getuid() != pw->pw_uid || geteuid() != pw->pw_uid || getgid() != pw->pw_gid || getegid() != pw->pw_gid) return 71;
    if (setuid(0) == 0) return 71; /* the drop must be permanent */
    execv(argv[1], argv + 1);
    return 72;
}
