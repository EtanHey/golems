// Publish a verified bundle without a window where the previous launcher is missing.
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>

int main(int argc, char **argv) {
    if (argc != 3 && argc != 5) return 2;
    unsigned int flags = RENAME_EXCL;
    if (argc == 5) {
        struct stat st;
        if (lstat(argv[2], &st) || !S_ISDIR(st.st_mode) ||
            st.st_dev != strtoll(argv[3], NULL, 10) || st.st_ino != strtoull(argv[4], NULL, 10)) {
            fprintf(stderr, "existing app changed during build\n");
            return 1;
        }
        flags = RENAME_SWAP;
    }
    if (renamex_np(argv[1], argv[2], flags)) {
        perror("publish job app");
        return 1;
    }
    return 0;
}
