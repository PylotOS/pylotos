/**
 * @file hal_wireless_ring.h
 * @brief Portable C11 zero-allocation SPSC packet ringbuffer for PylotOS wireless C HAL.
 *
 * Design guarantees:
 * - ISR / FreeRTOS producer writes into pre-allocated static C memory (zero MicroPython GC).
 * - MicroPython consumer drains directly into a caller-supplied buffer (`recv_into`) with
 *   zero intermediate heap copies.
 * - Tail-drop overflow policy preserves already-queued complete frames while atomically
 *   incrementing `rx_dropped` and setting `overrun`.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/** @brief Per-packet metadata captured at reception time in C ISR/task context. */
typedef struct {
    uint16_t len;         /**< Payload length in bytes */
    int16_t rssi;         /**< Received signal strength indicator (dBm, 0 if N/A) */
    int8_t snr;           /**< Signal-to-noise ratio (dB * 4 for LoRa, 0 if N/A) */
    uint8_t flags;        /**< Driver-specific status flags (CRC ok, channel, etc.) */
    uint8_t src_addr[6];  /**< Source MAC / UID prefix (zero-padded if unused) */
    uint32_t ts_ms;       /**< Monotonic capture timestamp in milliseconds */
} hal_wpkt_meta_t;

/** @brief Single-producer / single-consumer fixed-slot packet ringbuffer. */
typedef struct {
    uint8_t *storage;          /**< Contiguous backing memory (`slot_count * slot_stride`) */
    uint16_t slot_count;       /**< Power-of-two or arbitrary slot count (>= 2) */
    uint16_t max_payload;      /**< Maximum payload bytes per slot */
    uint16_t slot_stride;      /**< Byte stride per slot (`sizeof(hal_wpkt_meta_t) + max_payload`) */
    volatile uint32_t head;    /**< Producer write cursor (monotonic) */
    volatile uint32_t tail;    /**< Consumer read cursor (monotonic) */
    volatile uint32_t rx_total;   /**< Cumulative accepted frames */
    volatile uint32_t rx_dropped; /**< Cumulative tail-dropped frames on full ring */
    volatile bool overrun;        /**< Latched overflow flag (cleared on stats read/reset) */
} hal_wring_t;

/** @brief Compute backing storage size in bytes for `slot_count` slots of `max_payload` bytes. */
static inline size_t hal_wring_storage_size(uint16_t slot_count, uint16_t max_payload) {
    size_t stride = (sizeof(hal_wpkt_meta_t) + (size_t)max_payload + 3u) & ~(size_t)3u;
    return (size_t)slot_count * stride;
}

/** @brief Initialize a packet ringbuffer over caller-provided backing memory. */
static inline bool hal_wring_init(
    hal_wring_t *r, uint8_t *storage, uint16_t slot_count, uint16_t max_payload) {
    if (!r || !storage || slot_count < 2 || max_payload == 0) {
        return false;
    }
    memset(r, 0, sizeof(*r));
    r->storage = storage;
    r->slot_count = slot_count;
    r->max_payload = max_payload;
    r->slot_stride = (uint16_t)((sizeof(hal_wpkt_meta_t) + (size_t)max_payload + 3u) & ~(size_t)3u);
    return true;
}

/** @brief Reset cursors and counters without releasing backing storage. */
static inline void hal_wring_reset(hal_wring_t *r) {
    if (!r) {
        return;
    }
    r->head = 0;
    r->tail = 0;
    r->rx_total = 0;
    r->rx_dropped = 0;
    r->overrun = false;
}

/** @brief Return the number of unread packets currently queued in `r`. */
static inline uint32_t hal_wring_count(const hal_wring_t *r) {
    if (!r || !r->storage) {
        return 0;
    }
    return r->head - r->tail;
}

/** @brief Producer push (safe from single ISR / FreeRTOS callback). Tail-drops when full. */
static inline bool hal_wring_push(
    hal_wring_t *r, const uint8_t *payload, uint16_t len, const hal_wpkt_meta_t *meta) {
    if (!r || !r->storage) {
        return false;
    }
    if ((uint32_t)(r->head - r->tail) >= (uint32_t)r->slot_count) {
        r->rx_dropped++;
        r->overrun = true;
        return false;
    }
    uint16_t copy_len = (len > r->max_payload) ? r->max_payload : len;
    uint32_t idx = r->head % (uint32_t)r->slot_count;
    uint8_t *slot = r->storage + (size_t)idx * (size_t)r->slot_stride;

    hal_wpkt_meta_t m;
    if (meta) {
        m = *meta;
    } else {
        memset(&m, 0, sizeof(m));
    }
    m.len = copy_len;
    memcpy(slot, &m, sizeof(m));
    if (copy_len > 0 && payload) {
        memcpy(slot + sizeof(m), payload, copy_len);
    }

    __sync_synchronize();
    r->head = r->head + 1u;
    r->rx_total++;
    return true;
}

/**
 * @brief Consumer zero-copy pop directly into caller's destination buffer.
 *
 * @param r        Ringbuffer pointer.
 * @param dst      Caller buffer (`mp_buffer_info_t.buf`); may be NULL if `dst_cap == 0`.
 * @param dst_cap  Destination capacity in bytes.
 * @param out_meta Optional pointer receiving captured packet metadata (`meta.len` = full stored len).
 * @return Number of payload bytes written into `dst`, or `-1` if ringbuffer is empty.
 */
static inline int32_t hal_wring_pop_into(
    hal_wring_t *r, uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *out_meta) {
    if (!r || !r->storage || r->head == r->tail) {
        return -1;
    }
    __sync_synchronize();
    uint32_t idx = r->tail % (uint32_t)r->slot_count;
    const uint8_t *slot = r->storage + (size_t)idx * (size_t)r->slot_stride;

    hal_wpkt_meta_t m;
    memcpy(&m, slot, sizeof(m));
    size_t n = m.len;
    if (n > dst_cap) {
        n = dst_cap;
    }
    if (n > 0 && dst) {
        memcpy(dst, slot + sizeof(m), n);
    }
    if (out_meta) {
        *out_meta = m;
    }
    __sync_synchronize();
    r->tail = r->tail + 1u;
    return (int32_t)n;
}

#ifdef __cplusplus
}
#endif
