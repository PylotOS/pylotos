/**
 * @file hal_gnss_parser.h
 * @brief Portable C11 zero-allocation streaming NMEA-0183 (`GGA`/`RMC`) & `UBX-NAV-PVT` parser.
 *
 * Runs inside the C HAL (`hal.gnss`) so MicroPython applications receive compact fixed-point
 * @ref hal_gnss_fix_t snapshots without per-second string splitting or GC pressure.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/** @brief Atomic GNSS fix snapshot exposed to MicroPython via `hal.gnss`. */
typedef struct {
    int32_t lat_e7;       /**< Latitude in degrees * 1e7 */
    int32_t lon_e7;       /**< Longitude in degrees * 1e7 */
    int32_t alt_mm;       /**< Altitude above MSL in millimeters */
    uint32_t speed_mms;   /**< Ground speed in mm/s */
    uint16_t hdop_x100;   /**< Horizontal DOP * 100 */
    uint8_t sats;         /**< Number of satellites in solution */
    uint8_t fix_quality;  /**< 0=none, 1=GPS/2D, 2=DGPS/3D */
    uint16_t year;        /**< UTC year (e.g. 2026) */
    uint8_t month;        /**< UTC month 1..12 */
    uint8_t day;          /**< UTC day 1..31 */
    uint8_t hour;         /**< UTC hour 0..23 */
    uint8_t minute;       /**< UTC minute 0..59 */
    uint8_t second;       /**< UTC second 0..59 */
    bool fix_valid;       /**< True when position fix is valid */
    uint32_t sentences_ok; /**< Cumulative valid NMEA/UBX frames parsed */
    uint32_t checksum_err; /**< Cumulative checksum rejections */
} hal_gnss_fix_t;

/** @brief Streaming byte-by-byte parser state (supports NMEA-0183 and UBX-NAV-PVT). */
typedef struct {
    char nmea_buf[128];
    uint8_t nmea_len;
    bool in_nmea;

    uint8_t ubx_state; /* 0=idle, 1=0xB5, 2=cls, 3=id, 4=lenL, 5=lenH, 6=pay, 7=ckA, 8=ckB */
    uint8_t ubx_cls;
    uint8_t ubx_id;
    uint16_t ubx_len;
    uint16_t ubx_idx;
    uint8_t ubx_ck_a;
    uint8_t ubx_ck_b;
    uint8_t ubx_buf[96];

    hal_gnss_fix_t fix;
} hal_gnss_parser_t;

static inline void hal_gnss_parser_init(hal_gnss_parser_t *p) {
    if (p) {
        memset(p, 0, sizeof(*p));
    }
}

static inline int hal_gnss_hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static inline uint32_t hal_gnss_parse_uint(const char *s, size_t max_chars) {
    uint32_t v = 0;
    for (size_t i = 0; i < max_chars && s[i] >= '0' && s[i] <= '9'; ++i) {
        v = v * 10u + (uint32_t)(s[i] - '0');
    }
    return v;
}

/** @brief Parse NMEA `DDMM.MMMM` (or `DDDMM.MMMM`) into signed degrees * 1e7. */
static inline int32_t hal_gnss_parse_nmea_coord(const char *field, char hemi) {
    if (!field || !field[0]) {
        return 0;
    }
    const char *dot = strchr(field, '.');
    size_t int_len = dot ? (size_t)(dot - field) : strlen(field);
    if (int_len < 3) {
        return 0;
    }
    size_t deg_digits = int_len - 2;
    uint32_t deg = hal_gnss_parse_uint(field, deg_digits);
    uint32_t min_int = hal_gnss_parse_uint(field + deg_digits, 2);
    uint32_t min_frac = 0;
    uint32_t scale = 1000000UL;
    if (dot) {
        const char *f = dot + 1;
        while (*f >= '0' && *f <= '9' && scale > 1UL) {
            min_frac = min_frac * 10u + (uint32_t)(*f - '0');
            scale /= 10u;
            f++;
        }
        min_frac *= scale;
    }
    /* total minutes * 1e6 -> degrees * 1e7 = (minutes_e6 * 10) / 60 = minutes_e6 / 6 */
    uint64_t mins_e6 = (uint64_t)min_int * 1000000ULL + (uint64_t)min_frac;
    int64_t deg_e7 = (int64_t)deg * 10000000LL + (int64_t)((mins_e6 + 3ULL) / 6ULL);
    if (hemi == 'S' || hemi == 'W') {
        deg_e7 = -deg_e7;
    }
    return (int32_t)deg_e7;
}

/** @brief Parse signed decimal string scaled by `mult` (e.g., `1000` for meters -> mm). */
static inline int32_t hal_gnss_parse_scaled(const char *s, int32_t mult) {
    if (!s || !s[0]) {
        return 0;
    }
    bool neg = false;
    if (*s == '-') {
        neg = true;
        s++;
    }
    int64_t whole = 0;
    while (*s >= '0' && *s <= '9') {
        whole = whole * 10 + (*s - '0');
        s++;
    }
    int64_t frac = 0;
    int64_t fscale = mult;
    if (*s == '.') {
        s++;
        while (*s >= '0' && *s <= '9' && fscale > 1) {
            fscale /= 10;
            frac += (*s - '0') * fscale;
            s++;
        }
    }
    int64_t out = whole * mult + frac;
    return (int32_t)(neg ? -out : out);
}

static inline bool hal_gnss_process_nmea(hal_gnss_parser_t *p) {
    char *star = strchr(p->nmea_buf, '*');
    if (!star || star[1] == '\0' || star[2] == '\0') {
        return false;
    }
    uint8_t csum = 0;
    for (char *c = p->nmea_buf + 1; c < star; ++c) {
        csum ^= (uint8_t)(*c);
    }
    int hi = hal_gnss_hex_nibble(star[1]);
    int lo = hal_gnss_hex_nibble(star[2]);
    if (hi < 0 || lo < 0 || (uint8_t)((hi << 4) | lo) != csum) {
        p->fix.checksum_err++;
        return false;
    }
    *star = '\0';

    char *fields[16];
    int nf = 0;
    char *cur = p->nmea_buf;
    while (nf < 16) {
        fields[nf++] = cur;
        char *comma = strchr(cur, ',');
        if (!comma) {
            break;
        }
        *comma = '\0';
        cur = comma + 1;
    }
    if (nf < 6 || strlen(fields[0]) < 6) {
        return false;
    }
    const char *talker_msg = fields[0] + 3; /* GGA / RMC */
    if (strcmp(talker_msg, "GGA") == 0 && nf >= 10) {
        if (strlen(fields[1]) >= 6) {
            p->fix.hour = (uint8_t)hal_gnss_parse_uint(fields[1], 2);
            p->fix.minute = (uint8_t)hal_gnss_parse_uint(fields[1] + 2, 2);
            p->fix.second = (uint8_t)hal_gnss_parse_uint(fields[1] + 4, 2);
        }
        uint8_t q = (uint8_t)hal_gnss_parse_uint(fields[6], 2);
        p->fix.fix_quality = q;
        p->fix.fix_valid = (q > 0);
        p->fix.sats = (uint8_t)hal_gnss_parse_uint(fields[7], 3);
        p->fix.hdop_x100 = (uint16_t)hal_gnss_parse_scaled(fields[8], 100);
        if (q > 0 && fields[2][0] && fields[4][0]) {
            p->fix.lat_e7 = hal_gnss_parse_nmea_coord(fields[2], fields[3][0]);
            p->fix.lon_e7 = hal_gnss_parse_nmea_coord(fields[4], fields[5][0]);
            p->fix.alt_mm = hal_gnss_parse_scaled(fields[9], 1000);
        }
        p->fix.sentences_ok++;
        return true;
    }
    if (strcmp(talker_msg, "RMC") == 0 && nf >= 10) {
        if (strlen(fields[1]) >= 6) {
            p->fix.hour = (uint8_t)hal_gnss_parse_uint(fields[1], 2);
            p->fix.minute = (uint8_t)hal_gnss_parse_uint(fields[1] + 2, 2);
            p->fix.second = (uint8_t)hal_gnss_parse_uint(fields[1] + 4, 2);
        }
        bool active = (fields[2][0] == 'A');
        p->fix.fix_valid = active;
        if (active && fields[3][0] && fields[5][0]) {
            p->fix.lat_e7 = hal_gnss_parse_nmea_coord(fields[3], fields[4][0]);
            p->fix.lon_e7 = hal_gnss_parse_nmea_coord(fields[5], fields[6][0]);
            /* Knots * 1000 -> mm/s (1 knot = 514.444 mm/s) */
            int32_t knots_milli = hal_gnss_parse_scaled(fields[7], 1000);
            p->fix.speed_mms = (uint32_t)(((int64_t)knots_milli * 514444LL) / 1000000LL);
        }
        if (strlen(fields[9]) >= 6) {
            p->fix.day = (uint8_t)hal_gnss_parse_uint(fields[9], 2);
            p->fix.month = (uint8_t)hal_gnss_parse_uint(fields[9] + 2, 2);
            p->fix.year = (uint16_t)(2000u + hal_gnss_parse_uint(fields[9] + 4, 2));
        }
        p->fix.sentences_ok++;
        return true;
    }
    return false;
}

static inline uint16_t hal_gnss_le16(const uint8_t *b) {
    return (uint16_t)((uint16_t)b[0] | ((uint16_t)b[1] << 8));
}

static inline int32_t hal_gnss_le32s(const uint8_t *b) {
    uint32_t u = (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) |
                 ((uint32_t)b[3] << 24);
    return (int32_t)u;
}

/** @brief Feed one byte from UART into the dual NMEA-0183 / UBX-NAV-PVT parser. Returns true on new fix. */
static inline bool hal_gnss_parser_feed(hal_gnss_parser_t *p, uint8_t b) {
    if (!p) {
        return false;
    }
    /* UBX binary framing (`0xB5 0x62 cls id len[2] payload ckA ckB`) */
    if (p->ubx_state > 0 || b == 0xB5) {
        switch (p->ubx_state) {
            case 0:
                if (b == 0xB5) {
                    p->ubx_state = 1;
                    p->in_nmea = false;
                }
                return false;
            case 1:
                p->ubx_state = (b == 0x62) ? 2 : 0;
                p->ubx_ck_a = 0;
                p->ubx_ck_b = 0;
                return false;
            case 2:
                p->ubx_cls = b;
                p->ubx_ck_a += b;
                p->ubx_ck_b += p->ubx_ck_a;
                p->ubx_state = 3;
                return false;
            case 3:
                p->ubx_id = b;
                p->ubx_ck_a += b;
                p->ubx_ck_b += p->ubx_ck_a;
                p->ubx_state = 4;
                return false;
            case 4:
                p->ubx_len = b;
                p->ubx_ck_a += b;
                p->ubx_ck_b += p->ubx_ck_a;
                p->ubx_state = 5;
                return false;
            case 5:
                p->ubx_len |= (uint16_t)((uint16_t)b << 8);
                p->ubx_ck_a += b;
                p->ubx_ck_b += p->ubx_ck_a;
                p->ubx_idx = 0;
                p->ubx_state = (p->ubx_len == 0) ? 7 : 6;
                return false;
            case 6:
                p->ubx_ck_a += b;
                p->ubx_ck_b += p->ubx_ck_a;
                if (p->ubx_idx < sizeof(p->ubx_buf)) {
                    p->ubx_buf[p->ubx_idx] = b;
                }
                p->ubx_idx++;
                if (p->ubx_idx >= p->ubx_len) {
                    p->ubx_state = 7;
                }
                return false;
            case 7:
                if (b != p->ubx_ck_a) {
                    p->fix.checksum_err++;
                    p->ubx_state = 0;
                    return false;
                }
                p->ubx_state = 8;
                return false;
            case 8: {
                p->ubx_state = 0;
                if (b != p->ubx_ck_b) {
                    p->fix.checksum_err++;
                    return false;
                }
                /* UBX-NAV-PVT: class 0x01, id 0x07, payload 92 bytes */
                if (p->ubx_cls == 0x01 && p->ubx_id == 0x07 && p->ubx_len >= 92) {
                    const uint8_t *u = p->ubx_buf;
                    p->fix.year = hal_gnss_le16(u + 4);
                    p->fix.month = u[6];
                    p->fix.day = u[7];
                    p->fix.hour = u[8];
                    p->fix.minute = u[9];
                    p->fix.second = u[10];
                    uint8_t fix_type = u[20];
                    uint8_t flags = u[21];
                    p->fix.sats = u[23];
                    p->fix.lon_e7 = hal_gnss_le32s(u + 24);
                    p->fix.lat_e7 = hal_gnss_le32s(u + 28);
                    p->fix.alt_mm = hal_gnss_le32s(u + 36);
                    int32_t gspeed = hal_gnss_le32s(u + 60);
                    p->fix.speed_mms = (gspeed > 0) ? (uint32_t)gspeed : 0u;
                    p->fix.hdop_x100 = hal_gnss_le16(u + 76);
                    p->fix.fix_quality = (fix_type >= 3) ? 2 : (fix_type >= 2 ? 1 : 0);
                    p->fix.fix_valid = ((flags & 0x01u) != 0u) && (fix_type >= 2);
                    p->fix.sentences_ok++;
                    return true;
                }
                return false;
            }
            default:
                p->ubx_state = 0;
                break;
        }
    }

    /* NMEA-0183 ASCII framing (`$...*HH\r\n`) */
    if (b == '$') {
        p->in_nmea = true;
        p->nmea_len = 0;
        p->nmea_buf[p->nmea_len++] = '$';
        return false;
    }
    if (!p->in_nmea) {
        return false;
    }
    if (b == '\r' || b == '\n') {
        p->in_nmea = false;
        p->nmea_buf[p->nmea_len] = '\0';
        return hal_gnss_process_nmea(p);
    }
    if (p->nmea_len + 1u < sizeof(p->nmea_buf)) {
        p->nmea_buf[p->nmea_len++] = (char)b;
    } else {
        p->in_nmea = false;
    }
    return false;
}

#ifdef __cplusplus
}
#endif
