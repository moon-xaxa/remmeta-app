/* Startprogramm der macOS-App: lädt das mitgelieferte Python und führt remmeta aus (wie „python -m remmeta …“).
 * Gebaut von macos.py. Mit -DPRUEFUNG="Pfad zu Contents/Resources" entsteht ein gewöhnliches Python mit den Paketen der
 * App, nur für scripts/pruefung/tests_parallel.py; es wird nicht ausgeliefert. */
#include <Python.h>
#include <libgen.h>
#include <limits.h>
#include <locale.h>
#include <mach-o/dyld.h>
#include <stdlib.h>

static char resources[PATH_MAX];

static void check(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

static void add_path(PyConfig *config, const char *name) {
    char path[PATH_MAX + 64];
    snprintf(path, sizeof path, "%s/%s", resources, name);
    wchar_t *wide = Py_DecodeLocale(path, NULL);
    if (!wide) exit(1);
    check(PyWideStringList_Append(&config->module_search_paths, wide));
    PyMem_RawFree(wide);
}

int main(int argc, char **argv) {
#ifdef PRUEFUNG
    snprintf(resources, sizeof resources, "%s", PRUEFUNG);
#else
    char exe[PATH_MAX], real[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || !realpath(exe, real)) return 1;
    snprintf(resources, sizeof resources, "%s/../Resources", dirname(real));
    if (!realpath(resources, exe)) return 1;
    snprintf(resources, sizeof resources, "%s", exe);
#endif
    /* Aus dem Finder gestartet ist keine Sprache gesetzt; MediaInfo fände dann keine Dateien mit Umlauten im Pfad. */
    setlocale(LC_CTYPE, "UTF-8");
    PyPreConfig pre;
    PyPreConfig_InitIsolatedConfig(&pre); /* PYTHONPATH usw. und der aktuelle Ordner bleiben außen vor */
    pre.utf8_mode = 1;
    check(Py_PreInitialize(&pre));

    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.write_bytecode = 0; /* nichts in die App schreiben: das bräche ihre Signatur */
    config.install_signal_handlers = 1;
    char home[PATH_MAX + 16];
    snprintf(home, sizeof home, "%s/python", resources);
    check(PyConfig_SetBytesString(&config, &config.home, home));
    config.module_search_paths_set = 1;
    add_path(&config, "python/lib/python" PYVER);
    add_path(&config, "python/lib/python" PYVER "/lib-dynload");
    add_path(&config, "lib");
    add_path(&config, "src");
#ifdef PRUEFUNG
    config.parse_argv = 1;
#else
    check(PyConfig_SetString(&config, &config.run_module, L"remmeta"));
#endif
    check(PyConfig_SetBytesArgv(&config, argc, argv));
    check(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);
    return Py_RunMain();
}
