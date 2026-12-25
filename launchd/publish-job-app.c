// Move the verified bundle into place only if the destination is absent.
// A plain rename would replace an empty directory that appeared during the build.
#include <stdio.h>

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    if (renamex_np(argv[1], argv[2], RENAME_EXCL) == 0) return 0;
    perror(argv[2]);
    return 1;
}
