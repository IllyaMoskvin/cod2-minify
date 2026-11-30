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
 *          serve every read from that buffer. A read into a NULL buffer
 *          skips ahead: that's how the game seeks forward, and Miles
 *          seeks to the end of every streamed sound to learn its length.
 *   close  Free the buffer.
 *
 * Methods (IDs below 100 are the zip spec's; the others are ours):
 *
 *   93   zstd
 *   14   LZMA, in the zip spec's layout
 *   200  DXT texture with each block's fields split into streams, then zstd
 *   201  16-bit PCM WAV with the samples as FLAC; the rest kept verbatim
 *
 * Entries with any other method go through the game's code unchanged.
 * The archive writer stores our entries with the real method in the
 * central directory and "stored" in the local header; CRCs and
 * uncompressed sizes are untouched, so archive checksums don't change.
 *
 * Nothing is patched unless the code at every hook site matches the
 * expected bytes, so an unknown executable is left alone.
 *
 * With the crispy preset, it also fixes the texture filtering that
 * --modify crispy builds are made for (see crispy.c).
 */

#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

#define ZSTD_STATIC_LINKING_ONLY
#include "zstd.h"
#include "LzmaDec.h"
#define DR_FLAC_IMPLEMENTATION
#define DR_FLAC_NO_STDIO
#define DR_FLAC_NO_OGG
#include "dr_flac.h"

#include "hook.h"

#define METHOD_STORED 0
#define METHOD_LZMA 14
#define METHOD_ZSTD 93
#define METHOD_ZSTD_DXT 200
#define METHOD_FLAC_WAV 201

#define IWI_HEADER 0x1c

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
static unsigned long stats_failed;
/* Per method: entries decoded, bytes out, and time spent decoding. */
static struct { uint32_t method; unsigned long entries; unsigned long long bytes, ticks; } stats[] = {
    {METHOD_ZSTD}, {METHOD_LZMA}, {METHOD_ZSTD_DXT}, {METHOD_FLAC_WAV},
};
static int debug;  /* set COD2MINIFY_HOOK_DEBUG=1 to log every entry we decode */

void log_line(const char *fmt, ...) {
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

/* Decoders. Each fills out (size bytes) from in (length bytes), or returns 0. */

static int decode_zstd(const uint8_t *in, uint32_t length, uint8_t *out, uint32_t size) {
    size_t n = ZSTD_decompress(out, size, in, length);
    return !ZSTD_isError(n) && n == size;
}

static void *lzma_alloc(ISzAllocPtr p, size_t size) { (void)p; return malloc(size); }
static void lzma_free(ISzAllocPtr p, void *address) { (void)p; free(address); }
static const ISzAlloc lzma_allocator = {lzma_alloc, lzma_free};

static int decode_lzma(const uint8_t *in, uint32_t length, uint8_t *out, uint32_t size) {
    /* version (2 bytes), properties size (2), properties, raw LZMA */
    if (length < 4) return 0;
    uint32_t props = in[2] | in[3] << 8;
    if (props != LZMA_PROPS_SIZE || length < 4 + props) return 0;
    SizeT out_length = size, in_length = length - 4 - props;
    ELzmaStatus status;
    SRes result = LzmaDecode(out, &out_length, in + 4 + props, &in_length, in + 4, props, LZMA_FINISH_ANY, &status, &lzma_allocator);
    return result == SZ_OK && out_length == size;
}

/* DXT1 blocks are 8 bytes: color endpoints (4), color indices (4). DXT3/5
 * blocks are 16: alpha endpoints (2), alpha indices (6), color endpoints
 * (4), color indices (4). The split form stores each field for every block
 * in turn; joining interleaves them again. Fixed widths let the copies inline. */
static int decode_zstd_dxt(const uint8_t *in, uint32_t length, uint8_t *out, uint32_t size) {
    uint8_t *split = malloc(size ? size : 1);
    if (!split || !decode_zstd(in, length, split, size) || size < IWI_HEADER) goto fail;
    uint32_t block;
    switch (split[4]) {
    case 0x0b: block = 8; break;
    case 0x0c: case 0x0d: block = 16; break;
    default: goto fail;
    }
    uint32_t count = (size - IWI_HEADER) / block;
    const uint8_t *from = split + IWI_HEADER;
    uint8_t *to = out + IWI_HEADER;
    memcpy(out, split, IWI_HEADER);
    if (block == 8) {
        const uint8_t *endpoints = from, *indices = from + 4 * count;
        for (uint32_t i = 0; i < count; i++, to += 8) {
            memcpy(to, endpoints + 4 * i, 4);
            memcpy(to + 4, indices + 4 * i, 4);
        }
    } else {
        const uint8_t *alpha = from, *alpha_indices = from + 2 * count;
        const uint8_t *endpoints = from + 8 * count, *indices = from + 12 * count;
        for (uint32_t i = 0; i < count; i++, to += 16) {
            memcpy(to, alpha + 2 * i, 2);
            memcpy(to + 2, alpha_indices + 6 * i, 6);
            memcpy(to + 8, endpoints + 4 * i, 4);
            memcpy(to + 12, indices + 4 * i, 4);
        }
    }
    memcpy(to, from + count * block, size - IWI_HEADER - count * block);
    free(split);
    return 1;
fail:
    free(split);
    return 0;
}

static int decode_flac_wav(const uint8_t *in, uint32_t length, uint8_t *out, uint32_t size) {
    /* prefix length (4), prefix, suffix length (4), suffix, FLAC stream */
    uint32_t prefix, suffix;
    if (length < 4) return 0;
    memcpy(&prefix, in, 4);
    if (prefix > size || length - 4 < prefix + 4) return 0;
    memcpy(&suffix, in + 4 + prefix, 4);
    uint32_t stream = 8 + prefix + suffix;
    if (suffix > size - prefix || length < stream) return 0;
    drflac *flac = drflac_open_memory(in + stream, length - stream, NULL);
    if (!flac) return 0;
    uint32_t frame = 2 * flac->channels, samples = size - prefix - suffix;
    int ok = frame && samples % frame == 0 &&
             drflac_read_pcm_frames_s16(flac, samples / frame, (drflac_int16 *)(out + prefix)) == samples / frame;
    drflac_close(flac);
    if (!ok) return 0;
    memcpy(out, in + 4, prefix);
    memcpy(out + size - suffix, in + 8 + prefix, suffix);
    return 1;
}

static int handled(uint32_t method) {
    return method == METHOD_ZSTD || method == METHOD_LZMA || method == METHOD_ZSTD_DXT || method == METHOD_FLAC_WAV;
}

static int decode(uint32_t method, const uint8_t *in, uint32_t length, uint8_t *out, uint32_t size) {
    switch (method) {
    case METHOD_ZSTD: return decode_zstd(in, length, out, size);
    case METHOD_LZMA: return decode_lzma(in, length, out, size);
    case METHOD_ZSTD_DXT: return decode_zstd_dxt(in, length, out, size);
    case METHOD_FLAC_WAV: return decode_flac_wav(in, length, out, size);
    }
    return 0;
}

/* Hook bodies (cdecl), called from the register-convention stubs below. */

int __cdecl hook_open(void *file) {
    if (!file || !handled(AT(file, FILE_METHOD, uint32_t))) return original_open(file);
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
    LARGE_INTEGER start, stop;
    QueryPerformanceCounter(&start);
    if (!decode(e->method, compressed, e->compressed, data, e->uncompressed)) goto fail;
    QueryPerformanceCounter(&stop);
    free(compressed);
    e->data = data;
    EnterCriticalSection(&lock);
    for (size_t i = 0; i < sizeof stats / sizeof *stats; i++) {
        if (stats[i].method != e->method) continue;
        stats[i].entries++;
        stats[i].bytes += e->uncompressed;
        stats[i].ticks += stop.QuadPart - start.QuadPart;
    }
    LeaveCriticalSection(&lock);
    if (debug) {
        LARGE_INTEGER frequency;
        QueryPerformanceFrequency(&frequency);
        log_line("decode method %lu %lu->%lu in %.3f ms", (unsigned long)e->method, (unsigned long)e->compressed,
                 (unsigned long)e->uncompressed, (stop.QuadPart - start.QuadPart) * 1000.0 / frequency.QuadPart);
    }
    return 1;
fail:
    stats_failed++;
    log_line("failed to decompress an entry (method %lu, %lu bytes -> %lu bytes)", (unsigned long)e->method, (unsigned long)e->compressed, (unsigned long)e->uncompressed);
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
    if (buffer) memcpy(buffer, e->data + e->position, n);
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
        log_line(install() ? "installed: methods %d, %d, %d, %d" : "not installed", METHOD_ZSTD, METHOD_LZMA, METHOD_ZSTD_DXT, METHOD_FLAC_WAV);
        crispy_install();
    } else if (reason == DLL_PROCESS_DETACH && log_file) {
        LARGE_INTEGER frequency;
        QueryPerformanceFrequency(&frequency);
        for (size_t i = 0; i < sizeof stats / sizeof *stats; i++)
            log_line("method %lu: decoded %lu entries, %.1f MiB in %.0f ms", (unsigned long)stats[i].method, stats[i].entries,
                     stats[i].bytes / 1048576.0, stats[i].ticks * 1000.0 / frequency.QuadPart);
        log_line("%lu failures", stats_failed);
        fclose(log_file);
    }
    return TRUE;
}
