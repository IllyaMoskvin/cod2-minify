/*
 * Runs the hook's decoders over every entry they handle in the given
 * archives and checks each result against the entry's CRC, without the
 * game. Usage: decode-check ARCHIVE...
 */

#include "hook.c"

/* Outside the game there's no filtering to fix. */
void crispy_install(void) {}

static uint32_t crc_table[256];

static uint32_t crc32(const uint8_t *p, size_t n) {
    if (!crc_table[1])
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >> 1) : c >> 1;
            crc_table[i] = c;
        }
    uint32_t c = 0xffffffff;
    while (n--) c = crc_table[(c ^ *p++) & 0xff] ^ (c >> 8);
    return ~c;
}

static uint16_t u16(const uint8_t *p) { return p[0] | p[1] << 8; }
static uint32_t u32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

static double seconds[256];

static int check(const char *path, unsigned long counts[256]) {
    FILE *f = fopen(path, "rb");
    if (!f) return fprintf(stderr, "%s: can't open\n", path), 1;
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *data = malloc(size);
    if (!data || fread(data, 1, size, f) != (size_t)size) return fprintf(stderr, "%s: can't read\n", path), 1;
    fclose(f);

    long end = size - 22;
    while (end >= 0 && u32(data + end) != 0x06054b50) end--;
    if (end < 0) return fprintf(stderr, "%s: not a zip\n", path), 1;
    uint32_t count = u16(data + end + 10), offset = u32(data + end + 16);
    int failures = 0;
    for (uint32_t i = 0; i < count; i++) {
        const uint8_t *record = data + offset;
        uint32_t method = u16(record + 10), crc = u32(record + 16);
        uint32_t compressed = u32(record + 20), uncompressed = u32(record + 24);
        uint32_t name_length = u16(record + 28), header = u32(record + 42);
        offset += 46 + name_length + u16(record + 30) + u16(record + 32);
        if (!handled(method)) continue;
        const uint8_t *in = data + header + 30 + u16(data + header + 26) + u16(data + header + 28);
        uint8_t *out = malloc(uncompressed ? uncompressed : 1);
        LARGE_INTEGER start, stop, frequency;
        QueryPerformanceCounter(&start);
        int ok = decode(method, in, compressed, out, uncompressed);
        QueryPerformanceCounter(&stop);
        QueryPerformanceFrequency(&frequency);
        seconds[method] += (double)(stop.QuadPart - start.QuadPart) / frequency.QuadPart;
        if (!ok || crc32(out, uncompressed) != crc) {
            printf("%s: %.*s (method %lu) doesn't decode\n", path, (int)name_length, record + 46, (unsigned long)method);
            failures++;
        }
        counts[method]++;
        free(out);
    }
    free(data);
    return failures;
}

int main(int argc, char **argv) {
    unsigned long counts[256] = {0};
    int failures = 0;
    for (int i = 1; i < argc; i++) failures += check(argv[i], counts);
    for (int m = 0; m < 256; m++)
        if (counts[m]) printf("method %d: %lu entries, %.0f ms decoding\n", m, counts[m], seconds[m] * 1000);
    printf(failures ? "%d failures\n" : "all entries decode\n", failures);
    return failures != 0;
}
