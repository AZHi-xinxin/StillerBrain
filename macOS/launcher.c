/* Start the bundled interpreter in the same process as the Cocoa application. */
#include <dlfcn.h>
#include <limits.h>
#include <locale.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <wchar.h>

int main(void) {
    char exe[PATH_MAX], path[PATH_MAX], root[PATH_MAX], lib[PATH_MAX], home[PATH_MAX];
    uint32_t size = sizeof(path);
    umask(0077);
    /* Finder paths can include non-ASCII filenames even without LANG. */
    if (!setlocale(LC_CTYPE, "UTF-8") && !setlocale(LC_CTYPE, "C.UTF-8") &&
        !setlocale(LC_CTYPE, "en_US.UTF-8")) return 1;
    if (_NSGetExecutablePath(path, &size) || !realpath(path, exe)) return 1;
    strcpy(root, exe);
    for (int i = 0; i < 2; i++) {
        char *last = strrchr(root, '/');
        if (!last) return 1;
        *last = 0;
    }
    if (snprintf(lib, sizeof(lib), "%s/Frameworks/libpython3.13.dylib", root) >= (int)sizeof(lib) ||
        snprintf(home, sizeof(home), "%s/Resources/runtime", root) >= (int)sizeof(home)) return 1;
    void *py = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (!py) { fputs(dlerror(), stderr); return 1; }
    wchar_t *(*decode)(const char *, size_t *) = dlsym(py, "Py_DecodeLocale");
    void (*set_home)(const wchar_t *) = dlsym(py, "Py_SetPythonHome");
    int (*run)(int, char **) = dlsym(py, "Py_BytesMain");
    if (!decode || !set_home || !run) return 1;
    wchar_t *python_home = decode(home, NULL);
    if (!python_home) return 1;
    set_home(python_home);
    char *args[] = {
        exe, "-I", "-S", "-B", "-X", "utf8", "-c",
        "import sys; root=sys.argv.pop()+'/Resources/'; "
        "sys.path[:0]=[root+'app',root+'packages']; "
        "import sky; sky.run()",
        root, NULL
    };
    return run(9, args);
}
