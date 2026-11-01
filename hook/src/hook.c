/*
 * cod2minify hook: lets Call of Duty 2 (multiplayer, v1.3) read archive
 * entries compressed with methods other than deflate.
 *
 * Built as an .asi plugin for an ASI loader. It patches the game's zip
 * reader in three places:
 *
 *   open   If the entry uses a method we handle, mark it as stored while
 *          the game sets up its reader, so the game's own checks pass.
 *   read   On the first read, fetch the compressed bytes through the
 *          game's stored-entry path, decompress them into memory, and
 *          serve every read from that buffer.
 *   close  Free the buffer.
 *
 * Entries with any other method go through the game's code unchanged.
 * The archive writer stores our entries with the real method in the
 * central directory and "stored" in the local header; CRCs and
 * uncompressed sizes are untouched, so archive checksums don't change.
 *
 * Nothing is patched unless the code at every hook site matches the
 * expected bytes, so an unknown executable is left alone.
 */

#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

#define ZSTD_STATIC_LINKING_ONLY
#include "zstd.h"

#define METHOD_STORED 0
#define METHOD_ZSTD 93

/* Zip reader state, as laid out by the game. */
#define FILE_METHOD 0x34           /* uint32: compression method, from the central directory */
#define FILE_COMPRESSED_SIZE 0x40  /* uint32 */
#define FILE_UNCOMPRESSED_SIZE 0x44
#define FILE_READER 0x7c           /* pointer to the open entry's reader */
#define READER_TOTAL_OUT 0x18      /* uint32: bytes returned so far (the read position) */
#define READER_REST_OUT 0x54       /* uint32: uncompressed bytes left */

#define AT(p, off, type) (*(type *)((char *)(p) + (off)))

/* Hook sites in CoD2MP_s.exe 1.3, and the bytes we expect there. */
static uint8_t *const OPEN_FN = (uint8_t *)0x4aac00;
static uint8_t *const READ_FN = (uint8_t *)0x4aad20;
static uint8_t *const CLOSE_FN = (uint8_t *)0x4aaf80;
static const uint8_t OPEN_BYTES[] = {0x83, 0xec, 0x0c, 0x55, 0x57};
static const uint8_t READ_BYTES[] = {0x53, 0x55, 0x33, 0xed, 0x33, 0xdb};
static const uint8_t CLOSE_BYTES[] = {0x85, 0xff, 0x75, 0x06, 0xb8, 0x9a, 0xff, 0xff, 0xff, 0xc3};

static void *open_trampoline, *read_trampoline;
__attribute__((used)) void *close_trampoline;
static FILE *log_file;
static CRITICAL_SECTION lock;
static unsigned long stats_opened, stats_failed;
static int debug;  /* set COD2MINIFY_HOOK_DEBUG=1 to log every zstd entry */

static void log_line(const char *fmt, ...) {
    if (!log_file) return;
    va_list args;
    va_start(args, fmt);
    vfprintf(log_file, fmt, args);
    va_end(args);
    fputc('\n', log_file);
    fflush(log_file);
}

/* One open entry that we decompress ourselves, keyed by the game's reader. */
typedef struct Entry {
    void *reader;
    uint32_t method, compressed, uncompressed, position;
    uint8_t *data;
    struct Entry *next;
} Entry;

static Entry *entries;

static Entry *find(void *reader) {
    for (Entry *e = entries; e; e = e->next)
        if (e->reader == reader) return e;
    return NULL;
}

static void forget(void *reader) {
    for (Entry **p = &entries; *p; p = &(*p)->next) {
        if ((*p)->reader == reader) {
            Entry *e = *p;
            *p = e->next;
            free(e->data);
            free(e);
            return;
        }
    }
}

/* Calls into the original functions, which use the game's own register conventions. */

static int original_open(void *file) {
    int result;
    __asm__ volatile("call *%[fn]" : "=a"(result) : [fn] "r"(open_trampoline), "a"(file) : "ecx", "edx", "memory", "cc");
    return result;
}

static int original_read(void *file, uint32_t length, void *buffer) {
    int result;
    __asm__ volatile(
        "push %[buffer]\n\t"
        "call *%[fn]\n\t"
        "add $4, %%esp"
        : "=a"(result), "+c"(length)
        : [fn] "r"(read_trampoline), "a"(file), [buffer] "r"(buffer)
        : "edx", "memory", "cc");
    return result;
}

/* Hook bodies (cdecl), called from the register-convention stubs below. */

int __cdecl hook_open(void *file) {
    if (!file || AT(file, FILE_METHOD, uint32_t) != METHOD_ZSTD) return original_open(file);
    uint32_t method = AT(file, FILE_METHOD, uint32_t);
    AT(file, FILE_METHOD, uint32_t) = METHOD_STORED;
    int result = original_open(file);
    AT(file, FILE_METHOD, uint32_t) = method;
    if (result == 0) {
        Entry *e = calloc(1, sizeof *e);
        e->reader = AT(file, FILE_READER, void *);
        e->method = method;
        e->compressed = AT(file, FILE_COMPRESSED_SIZE, uint32_t);
        e->uncompressed = AT(file, FILE_UNCOMPRESSED_SIZE, uint32_t);
        EnterCriticalSection(&lock);
        forget(e->reader);
        e->next = entries;
        entries = e;
        LeaveCriticalSection(&lock);
    }
    if (debug) log_line("open  t%lu file=%p reader=%p %lu->%lu result=%d", GetCurrentThreadId(), file, AT(file, FILE_READER, void *), (unsigned long)AT(file, FILE_COMPRESSED_SIZE, uint32_t), (unsigned long)AT(file, FILE_UNCOMPRESSED_SIZE, uint32_t), result);
    return result;
}

static int load(void *file, Entry *e) {
    uint8_t *compressed = malloc(e->compressed ? e->compressed : 1);
    uint8_t *data = malloc(e->uncompressed ? e->uncompressed : 1);
    if (!compressed || !data) goto fail;
    if (original_read(file, e->compressed, compressed) != (int)e->compressed) goto fail;
    size_t n = ZSTD_decompress(data, e->uncompressed, compressed, e->compressed);
    if (ZSTD_isError(n) || n != e->uncompressed) goto fail;
    free(compressed);
    e->data = data;
    stats_opened++;
    return 1;
fail:
    stats_failed++;
    log_line("failed to decompress an entry (%lu bytes -> %lu bytes)", (unsigned long)e->compressed, (unsigned long)e->uncompressed);
    free(compressed);
    free(data);
    return 0;
}

int __cdecl hook_read(void *file, uint32_t length, void *buffer) {
    void *reader = file ? AT(file, FILE_READER, void *) : NULL;
    EnterCriticalSection(&lock);
    Entry *e = reader ? find(reader) : NULL;
    LeaveCriticalSection(&lock);
    if (!e) return original_read(file, length, buffer);
    if (!e->data && !load(file, e)) return -1;
    uint32_t n = e->uncompressed - e->position;
    if (length < n) n = length;
    if (debug && (e->position || n != e->uncompressed)) log_line("read  t%lu reader=%p at %lu len %lu -> %lu", GetCurrentThreadId(), reader, (unsigned long)e->position, (unsigned long)length, (unsigned long)n);
    memcpy(buffer, e->data + e->position, n);
    e->position += n;
    /* Keep the game's view of the reader consistent (tell, eof, seek). */
    AT(reader, READER_TOTAL_OUT, uint32_t) = e->position;
    AT(reader, READER_REST_OUT, uint32_t) = e->uncompressed - e->position;
    return (int)n;
}

void __cdecl hook_close(void *file) {
    if (!file) return;
    void *reader = AT(file, FILE_READER, void *);
    if (!reader) return;
    EnterCriticalSection(&lock);
    if (debug && find(reader)) log_line("close t%lu reader=%p", GetCurrentThreadId(), reader);
    forget(reader);
    LeaveCriticalSection(&lock);
}

/* Register-convention entry points. open: file in eax. read: file in eax,
 * length in ecx, buffer on the stack. close: file in edi. */

__attribute__((naked)) static void open_stub(void) {
    __asm__ volatile(
        "push %ecx\n\t"
        "push %edx\n\t"
        "push %eax\n\t"
        "call _hook_open\n\t"
        "add $4, %esp\n\t"
        "pop %edx\n\t"
        "pop %ecx\n\t"
        "ret");
}

__attribute__((naked)) static void read_stub(void) {
    __asm__ volatile(
        "push %edx\n\t"
        "pushl 8(%esp)\n\t"
        "push %ecx\n\t"
        "push %eax\n\t"
        "call _hook_read\n\t"
        "add $12, %esp\n\t"
        "pop %edx\n\t"
        "ret");
}

__attribute__((naked)) static void close_stub(void) {
    __asm__ volatile(
        "push %eax\n\t"
        "push %ecx\n\t"
        "push %edx\n\t"
        "push %edi\n\t"
        "call _hook_close\n\t"
        "add $4, %esp\n\t"
        "pop %edx\n\t"
        "pop %ecx\n\t"
        "pop %eax\n\t"
        "jmp *_close_trampoline");
}

/* Installation */

static void put_jump(uint8_t *at, const void *to) {
    at[0] = 0xe9;
    *(int32_t *)(at + 1) = (int32_t)((const uint8_t *)to - (at + 5));
}

static int install(void) {
    if (memcmp(OPEN_FN, OPEN_BYTES, sizeof OPEN_BYTES) || memcmp(READ_FN, READ_BYTES, sizeof READ_BYTES) ||
        memcmp(CLOSE_FN, CLOSE_BYTES, sizeof CLOSE_BYTES)) {
        log_line("unrecognized executable; not installing");
        return 0;
    }
    uint8_t *code = VirtualAlloc(NULL, 64, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!code) return 0;

    /* open: the first 5 bytes, then back into the function. */
    open_trampoline = code;
    memcpy(code, OPEN_BYTES, 5);
    put_jump(code + 5, OPEN_FN + 5);

    /* read: the first 6 bytes, then back. */
    read_trampoline = code + 16;
    memcpy(code + 16, READ_BYTES, 6);
    put_jump(code + 22, READ_FN + 6);

    /* close: "test edi, edi; jne +6; mov eax, -102; ret", with the short
     * jump widened so it still lands past the patched bytes. */
    uint8_t *c = code + 32;
    close_trampoline = c;
    c[0] = 0x85, c[1] = 0xff;
    c[2] = 0x0f, c[3] = 0x85;
    *(int32_t *)(c + 4) = (int32_t)((CLOSE_FN + 10) - (c + 8));
    memcpy(c + 8, CLOSE_BYTES + 4, 6);

    DWORD old;
    struct { uint8_t *at; size_t len; void *to; } sites[] = {
        {OPEN_FN, 5, (void *)open_stub},
        {READ_FN, 6, (void *)read_stub},
        {CLOSE_FN, 10, (void *)close_stub},
    };
    for (size_t i = 0; i < sizeof sites / sizeof *sites; i++) {
        VirtualProtect(sites[i].at, sites[i].len, PAGE_EXECUTE_READWRITE, &old);
        memset(sites[i].at, 0x90, sites[i].len);
        put_jump(sites[i].at, sites[i].to);
        VirtualProtect(sites[i].at, sites[i].len, old, &old);
    }
    FlushInstructionCache(GetCurrentProcess(), NULL, 0);
    return 1;
}

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, LPVOID reserved) {
    (void)instance, (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        InitializeCriticalSection(&lock);
        log_file = fopen("cod2minify-hook.log", "w");
        debug = getenv("COD2MINIFY_HOOK_DEBUG") != NULL;
        log_line(install() ? "installed: zstd (method %d)" : "not installed", METHOD_ZSTD);
    } else if (reason == DLL_PROCESS_DETACH && log_file) {
        log_line("decompressed %lu entries, %lu failures", stats_opened, stats_failed);
        fclose(log_file);
    }
    return TRUE;
}
