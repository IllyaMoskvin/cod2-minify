/*
 * The crispy preset: with "preset=crispy" in cod2minify.ini next to the
 * plugin, the hook fixes the texture filtering --modify crispy builds are
 * made for. Anisotropic filtering magnifies textures with point filtering
 * instead (gfx_d3d_mp_x86_s.dll), so with r_textureMode anisotropic,
 * textures look like r_textureMode nearest up close, and anisotropic with
 * mipmaps at a distance, without shimmer. This also covers materials that
 * ask for anisotropic filtering themselves, like the Opel Blitz trucks, in
 * any r_textureMode.
 *
 * Without that setting, nothing here runs. Nothing is patched unless the
 * renderer DLL is the one these sites were found in, and the code at every
 * site matches the expected bytes.
 */

#include <stdint.h>
#include <string.h>
#include <windows.h>

#include "hook.h"

/* CoD2MP_s.exe 1.3 */
static FARPROC *const LOAD_LIBRARY_IAT = (FARPROC *)0x5931bc;

/* gfx_d3d_mp_x86_s.dll 1.3 */
#define RENDERER_TIMESTAMP 0x4456a300
#define RENDERER_IMAGE_SIZE 0x9d9000
static const struct { uint32_t rva; size_t len; const char *stock, *patched; } PATCHES[] = {
    /* The anisotropic magnification filter with r_anisotropy <= 1: linear -> point. */
    {0x3dcea, 1, "\x02", "\x01"},
    /* ...and above 1: "xor ecx, ecx; test dl, dl; setne cl; xor edx, edx; add ecx, 2" (linear, or
     * anisotropic if the card can) becomes "mov ecx, 1; xor edx, edx" (point), with nops. */
    {0x3dcf6, 12, "\x33\xc9\x84\xd2\x0f\x95\xc1\x33\xd2\x83\xc1\x02",
     "\xb9\x01\x00\x00\x00\x33\xd2\x90\x90\x90\x90\x90"},
};

static HMODULE (WINAPI *real_load_library)(LPCSTR);

/* Preset */

/* Whether cod2minify.ini, next to this plugin, says "preset=crispy" in its [cod2minify] section. */
static int crispy_preset(void) {
    HMODULE self;
    char path[MAX_PATH], preset[32];
    if (!GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            (LPCSTR)(void *)crispy_preset, &self))
        return 0;
    DWORD n = GetModuleFileNameA(self, path, MAX_PATH);
    char *slash = n && n < MAX_PATH ? strrchr(path, '\\') : NULL;
    if (!slash || (size_t)(slash - path) + sizeof "\\cod2minify.ini" > MAX_PATH) return 0;
    strcpy(slash, "\\cod2minify.ini");
    GetPrivateProfileStringA("cod2minify", "preset", "", preset, sizeof preset, path);
    return !_stricmp(preset, "crispy");
}

/* Renderer */

static int known_renderer(HMODULE module) {
    const uint8_t *m = (const uint8_t *)module;
    const IMAGE_NT_HEADERS32 *nt = (const IMAGE_NT_HEADERS32 *)(m + ((const IMAGE_DOS_HEADER *)m)->e_lfanew);
    return nt->FileHeader.TimeDateStamp == RENDERER_TIMESTAMP && nt->OptionalHeader.SizeOfImage == RENDERER_IMAGE_SIZE;
}

static void on_renderer(HMODULE module) {
    uint8_t *m = (uint8_t *)module;
    if (!known_renderer(module)) {
        log_line("crispy: unrecognized renderer DLL; filtering left as it is");
        return;
    }
    size_t n = sizeof PATCHES / sizeof *PATCHES, stock = 0, patched = 0;
    for (size_t i = 0; i < n; i++) {
        stock += !memcmp(m + PATCHES[i].rva, PATCHES[i].stock, PATCHES[i].len);
        patched += !memcmp(m + PATCHES[i].rva, PATCHES[i].patched, PATCHES[i].len);
    }
    if (patched == n) return;  /* loaded again while still loaded */
    if (stock != n) {
        log_line("crispy: unexpected bytes in the renderer; filtering left as it is");
        return;
    }
    for (size_t i = 0; i < n; i++) {
        DWORD old;
        VirtualProtect(m + PATCHES[i].rva, PATCHES[i].len, PAGE_EXECUTE_READWRITE, &old);
        memcpy(m + PATCHES[i].rva, PATCHES[i].patched, PATCHES[i].len);
        VirtualProtect(m + PATCHES[i].rva, PATCHES[i].len, old, &old);
    }
    FlushInstructionCache(GetCurrentProcess(), NULL, 0);
    log_line("crispy: point magnification for anisotropic filtering");
}

static HMODULE WINAPI load_library(LPCSTR name) {
    HMODULE module = real_load_library(name);
    if (module && name && strstr(name, "gfx_d3d_mp_x86_s")) on_renderer(module);
    return module;
}

void crispy_install(void) {
    if (!crispy_preset()) {
        log_line("crispy: not the preset in cod2minify.ini; stock look");
        return;
    }
    /* The renderer is usually loading already: it imports DDRAW.dll, which is the ASI loader. */
    HMODULE module = GetModuleHandleA("gfx_d3d_mp_x86_s.dll");
    if (module) on_renderer(module);
    /* Patch later loads too, e.g. after vid_restart. Other plugins may have wrapped LoadLibraryA
     * already; we call whatever was there. */
    if (!*LOAD_LIBRARY_IAT) return;
    DWORD old;
    VirtualProtect(LOAD_LIBRARY_IAT, sizeof *LOAD_LIBRARY_IAT, PAGE_READWRITE, &old);
    real_load_library = (HMODULE (WINAPI *)(LPCSTR))(void *)*LOAD_LIBRARY_IAT;
    *LOAD_LIBRARY_IAT = (FARPROC)(void *)load_library;
    VirtualProtect(LOAD_LIBRARY_IAT, sizeof *LOAD_LIBRARY_IAT, old, &old);
}
