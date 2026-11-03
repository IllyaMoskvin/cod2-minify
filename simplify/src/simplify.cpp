// Simplifies meshes read from stdin with meshoptimizer, writing the new index buffers to stdout.
//
// Each request (little-endian):
//   u32 vertex_count, u32 index_count, u32 attribute_count, f32 target_error, u32 options,
//   f32 positions[vertex_count * 3], f32 attributes[vertex_count * attribute_count],
//   f32 attribute_weights[attribute_count], u8 vertex_lock[vertex_count], u32 indices[index_count]
// Each response:
//   u32 index_count, f32 result_error, u32 indices[index_count]
// Runs until stdin ends.

#include <cstdio>
#include <cstdint>
#include <cstring>
#include <vector>
#include <fcntl.h>
#include <io.h>

#include "meshoptimizer.h"

template <typename T>
static bool read(std::vector<T>& out, size_t count) {
    out.resize(count);
    return count == 0 || fread(out.data(), sizeof(T), count, stdin) == count;
}

int main() {
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    for (;;) {
        uint32_t header[5];
        if (fread(header, 4, 5, stdin) != 5) return 0;
        uint32_t vertex_count = header[0], index_count = header[1], attribute_count = header[2], options = header[4];
        float target_error;
        static_assert(sizeof(float) == 4, "float");
        memcpy(&target_error, &header[3], 4);

        std::vector<float> positions, attributes, weights;
        std::vector<unsigned char> lock;
        std::vector<unsigned int> indices;
        if (!read(positions, vertex_count * 3) || !read(attributes, vertex_count * attribute_count) ||
            !read(weights, attribute_count) || !read(lock, vertex_count) || !read(indices, index_count))
            return 1;

        std::vector<unsigned int> out(index_count);
        float result_error = 0;
        size_t count = meshopt_simplifyWithAttributes(
            out.data(), indices.data(), index_count, positions.data(), vertex_count, 12,
            attribute_count ? attributes.data() : nullptr, attribute_count * 4, attribute_count ? weights.data() : nullptr,
            attribute_count, lock.data(), 0, target_error, options, &result_error);

        uint32_t reply[2] = {uint32_t(count)};
        memcpy(&reply[1], &result_error, 4);
        fwrite(reply, 4, 2, stdout);
        fwrite(out.data(), 4, count, stdout);
        fflush(stdout);
    }
}
