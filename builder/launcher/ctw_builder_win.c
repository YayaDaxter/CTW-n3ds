/* "CTW Builder.exe" - the Windows launcher of the builder: a double click starts the builder's window without a
 * console.  It sits at the top of the package, next to README.txt and the folder files\ (ctwbuild/bundle.py):
 *
 *     files\python\pythonw.exe -I -X utf8 files\app\server.py --window        (working folder: files\)
 *
 * and ends at once; the builder itself is app\server.py (single instance, log file, the window: see there).
 * Arguments given to the .exe are passed on (--no-open); the environment too (CTW_BUILDER_NO_OPEN=1).
 * When the files are not next to it (started from inside the .zip, or the package's Python is absent) it says so
 * in English and Russian and names the fallback files\CTW Builder.bat.
 *
 * Win32 calls only (no stdio, no heap).  This file is UTF-8 (the Russian texts).  Build (mingw-w64):
 *     x86_64-w64-mingw32-windres -I builder/launcher builder/launcher/ctw_builder_win.rc -O coff -o ctw_builder_res.o
 *     x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -municode -mwindows -static -s -o "CTW Builder.exe" \
 *         builder/launcher/ctw_builder_win.c ctw_builder_res.o
 */
#define WIN32_LEAN_AND_MEAN
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>

#define PATH_CAP 32768                            /* the longest path Windows knows, in characters */
#define CMD_CAP  32767                            /* CreateProcessW's limit for a command line */

static wchar_t g_dir[PATH_CAP];                   /* the .exe's folder, with the last backslash */
static wchar_t g_files[PATH_CAP];                 /* ...\files */
static wchar_t g_python[PATH_CAP];                /* ...\files\python\pythonw.exe */
static wchar_t g_script[PATH_CAP];                /* ...\files\app\server.py */
static wchar_t g_cmd[CMD_CAP];
static wchar_t g_text[1024];

static const wchar_t TITLE[] = L"CTW Builder";
static const wchar_t MSG_UNPACK[] =
    L"The builder's files are not next to this program.\n"
    L"Unpack the whole archive first (right click the .zip - Extract All), "
    L"then start CTW Builder from the unpacked folder.\n\n"
    L"Рядом с этой программой нет файлов сборщика.\n"
    L"Сначала распакуйте весь архив (правая кнопка по .zip - «Извлечь все»), "
    L"затем запустите CTW Builder из распакованной папки.";
static const wchar_t MSG_PYTHON[] =
    L"This copy of the builder has no Python of its own (files\\python\\pythonw.exe).\n"
    L"Install Python 3.9 or newer (Microsoft Store or python.org) and start files\\CTW Builder.bat.\n\n"
    L"В этой копии сборщика нет своего Python (files\\python\\pythonw.exe).\n"
    L"Установите Python 3.9 или новее (Microsoft Store или python.org) и запустите files\\CTW Builder.bat.";
static const wchar_t MSG_LONG[] =
    L"The path of this folder is too long. Move the CTW Builder folder closer to the root of the disk.\n\n"
    L"Слишком длинный путь к этой папке. Переместите папку CTW Builder ближе к корню диска.";
static const wchar_t MSG_START[] =
    L"The builder could not be started (Windows error %lu).\n"
    L"If an antivirus blocks it, start files\\CTW Builder.bat instead.\n\n"
    L"Не удалось запустить сборщик (ошибка Windows %lu).\n"
    L"Если его блокирует антивирус, запустите files\\CTW Builder.bat.";

/* dst = a + b; 0 when it does not fit into cap characters */
static int join(wchar_t *dst, int cap, const wchar_t *a, const wchar_t *b)
{
    int n = lstrlenW(a), m = lstrlenW(b), i;
    if (n + m + 1 > cap)
        return 0;
    for (i = 0; i < n; i++)
        dst[i] = a[i];
    for (i = 0; i <= m; i++)
        dst[n + i] = b[i];
    return 1;
}

static int is_file(const wchar_t *path)
{
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

static int say(const wchar_t *text)
{
    MessageBoxW(NULL, text, TITLE, MB_OK | MB_ICONINFORMATION);
    return 1;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show)
{
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    DWORD n, err;
    int ok;

    (void)inst; (void)prev; (void)show;
    n = GetModuleFileNameW(NULL, g_dir, PATH_CAP);
    if (n == 0 || n >= PATH_CAP)
        return say(MSG_LONG);
    while (n > 0 && g_dir[n - 1] != L'\\' && g_dir[n - 1] != L'/')
        n--;
    g_dir[n] = 0;
    if (!join(g_files, PATH_CAP, g_dir, L"files")
            || !join(g_python, PATH_CAP, g_files, L"\\python\\pythonw.exe")
            || !join(g_script, PATH_CAP, g_files, L"\\app\\server.py"))
        return say(MSG_LONG);
    if (!is_file(g_script))
        return say(MSG_UNPACK);
    if (!is_file(g_python))
        return say(MSG_PYTHON);

    /* "<python>" -I -X utf8 "<script>" --window [the .exe's own arguments] */
    ok = join(g_cmd, CMD_CAP, L"\"", g_python)
        && join(g_cmd, CMD_CAP, g_cmd, L"\" -I -X utf8 \"")
        && join(g_cmd, CMD_CAP, g_cmd, g_script)
        && join(g_cmd, CMD_CAP, g_cmd, L"\" --window");
    if (ok && args && args[0])
        ok = join(g_cmd, CMD_CAP, g_cmd, L" ") && join(g_cmd, CMD_CAP, g_cmd, args);
    if (!ok)
        return say(MSG_LONG);

    SecureZeroMemory(&si, sizeof si);
    SecureZeroMemory(&pi, sizeof pi);
    si.cb = sizeof si;
    if (!CreateProcessW(g_python, g_cmd, NULL, NULL, FALSE, 0, NULL, g_files, &si, &pi)) {
        err = GetLastError();
        wsprintfW(g_text, MSG_START, err, err);
        return say(g_text);
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
