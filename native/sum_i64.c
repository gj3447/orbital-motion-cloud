/* Fixed K01 omc-i64le/1 kernel.  It accepts no host-endian or packed structs. */
#include <stddef.h>
#include <stdint.h>

enum {
    OMC_SUM_OK = 0,
    OMC_SUM_DOMAIN_ERROR = 1,
    OMC_SUM_INVALID_INPUT = 2,
    OMC_HEADER_BYTES = 8,
    OMC_PREFIX_BYTES = 12,
    OMC_MAX_ITEMS = 65536
};

static uint32_t omc_read_u32le(const unsigned char *data) {
    return (uint32_t)data[0] |
           ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) |
           ((uint32_t)data[3] << 24);
}

static uint64_t omc_read_u64le(const unsigned char *data) {
    uint64_t value = 0;
    unsigned int index;

    for (index = 0; index < 8; ++index) {
        value |= (uint64_t)data[index] << (index * 8);
    }
    return value;
}

/*
 * ABI:
 *   0: success (out_sum and out_count written)
 *   1: valid input whose exact sum is outside int64_t (out_count written)
 *   2: invalid ABI argument or non-K01 wire input (no outputs written)
 */
int omc_sum_i64(const unsigned char *payload, size_t bytes, int64_t *out_sum,
                uint32_t *out_count) {
    static const unsigned char header[OMC_HEADER_BYTES] = {
        0x4f, 0x4d, 0x43, 0x49, 0x36, 0x34, 0x00, 0x01
    };
    uint32_t count;
    size_t expected;
    unsigned int index;
    __int128 total = 0;

    if (payload == NULL || out_sum == NULL || out_count == NULL ||
        bytes < OMC_PREFIX_BYTES) {
        return OMC_SUM_INVALID_INPUT;
    }
    for (index = 0; index < OMC_HEADER_BYTES; ++index) {
        if (payload[index] != header[index]) {
            return OMC_SUM_INVALID_INPUT;
        }
    }
    count = omc_read_u32le(payload + OMC_HEADER_BYTES);
    if (count > OMC_MAX_ITEMS) {
        return OMC_SUM_INVALID_INPUT;
    }
    expected = OMC_PREFIX_BYTES + (size_t)count * 8;
    if (bytes != expected) {
        return OMC_SUM_INVALID_INPUT;
    }

    for (index = 0; index < count; ++index) {
        uint64_t raw = omc_read_u64le(payload + OMC_PREFIX_BYTES + (size_t)index * 8);
        __int128 value = (__int128)raw;
        if ((raw & (UINT64_C(1) << 63)) != 0) {
            value -= ((__int128)1 << 64);
        }
        total += value;
    }
    if (total < (__int128)INT64_MIN || total > (__int128)INT64_MAX) {
        *out_count = count;
        return OMC_SUM_DOMAIN_ERROR;
    }
    *out_sum = (int64_t)total;
    *out_count = count;
    return OMC_SUM_OK;
}

#ifdef OMC_STANDALONE_TEST
#include <stdio.h>

static int omc_expect(int condition, const char *label) {
    if (!condition) {
        (void)fprintf(stderr, "omc standalone test failed: %s\n", label);
        return 0;
    }
    return 1;
}

int main(void) {
    const unsigned char empty[] = {
        0x4f, 0x4d, 0x43, 0x49, 0x36, 0x34, 0x00, 0x01,
        0x00, 0x00, 0x00, 0x00
    };
    const unsigned char cancellation[] = {
        0x4f, 0x4d, 0x43, 0x49, 0x36, 0x34, 0x00, 0x01,
        0x03, 0x00, 0x00, 0x00,
        0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x7f,
        0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x80
    };
    int64_t sum = INT64_C(17);
    uint32_t count = 19;

    if (!omc_expect(omc_sum_i64(empty, sizeof(empty), &sum, &count) == OMC_SUM_OK, "empty status") ||
        !omc_expect(sum == 0 && count == 0, "empty output") ||
        !omc_expect(omc_sum_i64(cancellation, sizeof(cancellation), &sum, &count) == OMC_SUM_OK,
                    "cancellation status") ||
        !omc_expect(sum == 0 && count == 3, "cancellation output") ||
        !omc_expect(omc_sum_i64(NULL, 0, &sum, &count) == OMC_SUM_INVALID_INPUT, "null payload")) {
        return 1;
    }
    return 0;
}
#endif
