/**
 * @file mod_hal.c
 * @brief MicroPython C module (`import hal`) bridging Python to PylotOS's pure-C HAL.
 *
 * Exposes a uniform, board-independent Python API across all 12 supported M5Stack
 * ESP32 / ESP32-S3 / ESP32-C6 boards:
 * - Board & telemetry: `board_info()`, `has_cap(name)`, `describe()`
 * - Display (`framebuf.RGB565` DMA bridge): `display_info()`, `display_backlight(pct)`,
 *   `display_fill(rgb565)`, `display_blit(buf, x, y, w, h)`
 * - Power & battery: `power_status()`, `power_off()`, `vibrate(pct[, ms])`,
 *   `power_set_charge_ma(ma)`
 * - Shared Bus Manager: `bus_info()`, `i2c_init(...)`, `i2c_recover([port])`,
 *   `i2c_scan([port=0])`, `i2c_writeto(...)`, `i2c_readfrom(...)`,
 *   `i2c_writeto_mem(...)`, `i2c_readfrom_mem(...)`
 * - Input (QWERTY / Touch / Encoder / Buttons): `input_poll()`, `input_matrix()`,
 *   `boot_btn_pressed()`
 * - Audio tone: `beep([freq_hz, duration_ms, volume_pct])`
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "esp_sleep.h"
#include "esp_system.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "sdkconfig.h"
#if CONFIG_SPIRAM
#include "esp_psram.h"
#endif
#if defined(__has_include)
#if __has_include("mdns.h")
#include "mdns.h"
#define PYLOTOS_HAS_MDNS 1
#endif
#if CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH && __has_include("esp_core_dump.h")
#include "esp_core_dump.h"
#define PYLOTOS_HAS_COREDUMP 1
#endif
#if CONFIG_PM_ENABLE && __has_include("esp_pm.h")
#include "esp_pm.h"
#define PYLOTOS_HAS_PM 1
#endif
#endif

#include "hal_audio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_pin_guard.h"
#include "hal_sdcard.h"
#include "hal_wireless.h"
#include "py/misc.h"
#include "py/mperrno.h"
#include "py/mphal.h"
#include "py/obj.h"
#include "py/runtime.h"

#ifndef PYLOTOS_VERSION
#define PYLOTOS_VERSION "0.1.0-dev"
#endif
#ifndef PYLOTOS_HAS_DISPLAY
#define PYLOTOS_HAS_DISPLAY 1
#endif
#ifndef CONFIG_PYLOT_HAL_DYNAMIC_DISPLAY
#define CONFIG_PYLOT_HAL_DYNAMIC_DISPLAY PYLOTOS_HAS_DISPLAY
#endif
#ifndef PYLOTOS_HAS_SDCARD
#define PYLOTOS_HAS_SDCARD 1
#endif

mp_obj_t hal_str(const char *s) {
    return mp_obj_new_str(s, strlen(s));
}

void hal_dict_put_cstr(mp_obj_t d, const char *key, mp_obj_t val) {
    mp_obj_dict_store(d, hal_str(key), val);
}

#if defined(__has_include) && __has_include("pylotos_fw_meta.h")
#include "pylotos_fw_meta.h"
#endif

#ifndef PYLOTOS_BUILD_PROFILE
#define PYLOTOS_BUILD_PROFILE "default"
#endif
#ifndef PYLOTOS_BOARD_ID_STR
#define PYLOTOS_BOARD_ID_STR "unknown"
#endif
#ifndef PYLOTOS_CHIP_STR
#define PYLOTOS_CHIP_STR "unknown"
#endif
#ifndef PYLOTOS_MODULES_CSV
#define PYLOTOS_MODULES_CSV ""
#endif
#ifndef PYLOTOS_FW_META_JSON
#define PYLOTOS_FW_META_JSON \
    "{\"board_id\":\"" PYLOTOS_BOARD_ID_STR "\",\"chip\":\"" PYLOTOS_CHIP_STR \
    "\",\"version\":\"" PYLOTOS_VERSION "\",\"profile\":\"" PYLOTOS_BUILD_PROFILE "\",\"modules\":[]}"
#endif

#ifndef PYLOTOS_MOD_MDNS
#define PYLOTOS_MOD_MDNS 1
#endif

/* Embedded self-describing metadata scanned by OTA tools and Web Flasher. */
static const char s_pylotos_fw_meta[] __attribute__((used)) =
    "@@PYLOT_FW_META_V1:" PYLOTOS_FW_META_JSON "\n";

extern const mp_obj_module_t hal_submod_net;
extern const mp_obj_module_t hal_submod_ble;
extern const mp_obj_module_t hal_submod_espnow;
extern const mp_obj_module_t hal_submod_rf;
extern const mp_obj_module_t hal_submod_nfc;
extern const mp_obj_module_t hal_submod_ir;
extern const mp_obj_module_t hal_submod_gnss;
extern const mp_obj_module_t hal_submod_ieee802154;
extern const mp_obj_fun_builtin_fixed_t hal_py_wireless_reset_app_handles_obj;
extern const mp_obj_fun_builtin_var_t hal_py_audio_open_obj;
extern const mp_obj_fun_builtin_var_t hal_py_audio_write_obj;
extern const mp_obj_fun_builtin_var_t hal_py_audio_read_into_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_audio_set_volume_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_audio_close_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_audio_info_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_ulp_info_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_ulp_load_obj;
extern const mp_obj_fun_builtin_var_t hal_py_ulp_run_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_ulp_stop_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_ulp_write_shared_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_ulp_read_shared_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_usb_info_obj;
extern const mp_obj_fun_builtin_var_t hal_py_can_init_obj;
extern const mp_obj_fun_builtin_fixed_t hal_py_can_deinit_obj;
extern const mp_obj_fun_builtin_var_t hal_py_can_send_obj;
extern const mp_obj_fun_builtin_var_t hal_py_can_recv_into_obj;
extern const mp_obj_module_t hal_submod_can;
extern const mp_obj_module_t hal_submod_rs485;
extern const mp_obj_fun_builtin_fixed_t hal_py_wired_reset_app_handles_obj;
extern mp_obj_t hal_build_wireless_dict(void);
extern mp_obj_t hal_build_wired_dict(void);
extern mp_obj_t hal_build_exp_ports_list(void);
extern mp_obj_t hal_build_usb_dict(void);

typedef struct {
    hal_cap_flags_t flag;
    const char *name;
} cap_entry_t;

static const cap_entry_t s_cap_table[] = {
    { HAL_CAP_DISPLAY,    "display"    },
    { HAL_CAP_TOUCH,      "touch"      },
    { HAL_CAP_KEYBOARD,   "keyboard"   },
    { HAL_CAP_SDCARD,     "sdcard"     },
    { HAL_CAP_BATTERY,    "battery"    },
    { HAL_CAP_IMU,        "imu"        },
    { HAL_CAP_RTC,        "rtc"        },
    { HAL_CAP_AUDIO,      "audio"      },
    { HAL_CAP_PSRAM,      "psram"      },
    { HAL_CAP_WIFI,       "wifi"       },
    { HAL_CAP_BLE,        "ble"        },
    { HAL_CAP_LORA,       "lora"       },
    { HAL_CAP_NFC,        "nfc"        },
    { HAL_CAP_IR,         "ir"         },
    { HAL_CAP_IEEE802154, "ieee802154" },
    { HAL_CAP_USB_OTG,    "usb_otg"    },
    { HAL_CAP_CAN,        "can"        },
    { HAL_CAP_CAMERA,     "camera"     },
};

static mp_obj_t hal_modules_to_py_list(void) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    const char *p = PYLOTOS_MODULES_CSV;
    while (*p != '\0') {
        while (*p == ',') {
            ++p;
        }
        if (*p == '\0') {
            break;
        }
        const char *start = p;
        while (*p != '\0' && *p != ',') {
            ++p;
        }
        if (p > start) {
            mp_obj_list_append(list, mp_obj_new_str(start, (size_t)(p - start)));
        }
    }
    return list;
}

static mp_obj_t caps_to_py_list(uint32_t caps) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (size_t i = 0; i < sizeof(s_cap_table) / sizeof(s_cap_table[0]); ++i) {
        if ((caps & s_cap_table[i].flag) != 0) {
            mp_obj_list_append(list, hal_str(s_cap_table[i].name));
        }
    }
    return list;
}

static void hal_fill_board_fields(mp_obj_t d, const hal_board_desc_t *desc) {
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_board_id), hal_str(desc->board_id));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_board_name), hal_str(desc->board_name));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_chip), hal_str(desc->chip_name));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_hw_revision), hal_str(desc->hw_revision));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_kernel_version), hal_str(PYLOTOS_VERSION));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_caps), caps_to_py_list(desc->capabilities));
    mp_obj_dict_store(d, hal_str("build_profile"), hal_str(PYLOTOS_BUILD_PROFILE));
    mp_obj_dict_store(d, hal_str("modules"), hal_modules_to_py_list());
}

static mp_obj_t hal_py_board_info(void) {
    mp_obj_t d = mp_obj_new_dict(8);
    hal_fill_board_fields(d, hal_board_get_desc());
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_board_info_obj, hal_py_board_info);

static mp_obj_t hal_py_has_cap(mp_obj_t cap_obj) {
    const char *cap_name = mp_obj_str_get_str(cap_obj);
    const hal_board_desc_t *desc = hal_board_get_desc();
    for (size_t i = 0; i < sizeof(s_cap_table) / sizeof(s_cap_table[0]); ++i) {
        if (strcmp(cap_name, s_cap_table[i].name) == 0) {
            return mp_obj_new_bool((desc->capabilities & s_cap_table[i].flag) != 0);
        }
    }
    return mp_const_false;
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_has_cap_obj, hal_py_has_cap);

static volatile uint32_t s_oom_count = 0;
static volatile uint32_t s_oom_last_size = 0;
static volatile uint32_t s_oom_last_caps = 0;
static bool s_oom_hook_registered = false;

static void hal_oom_failed_hook(size_t requested_size, uint32_t caps, const char *function_name) {
    (void)function_name;
    s_oom_count++;
    s_oom_last_size = (uint32_t)requested_size;
    s_oom_last_caps = caps;
}

static void hal_ensure_oom_hook(void) {
    if (!s_oom_hook_registered) {
        s_oom_hook_registered = true;
        (void)heap_caps_register_failed_alloc_callback(hal_oom_failed_hook);
    }
}

static mp_obj_t hal_build_mem_dict(void) {
    hal_ensure_oom_hook();
    size_t psram_bytes = 0;
#if CONFIG_SPIRAM
    if (esp_psram_is_initialized()) {
        psram_bytes = esp_psram_get_size();
    }
#endif
    mp_obj_t mem = mp_obj_new_dict(9);
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_heap_free_bytes),
        mp_obj_new_int_from_uint(heap_caps_get_free_size(MALLOC_CAP_INTERNAL)));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_heap_min_free_bytes),
        mp_obj_new_int_from_uint(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL)));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_heap_largest_block_bytes),
        mp_obj_new_int_from_uint(heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL)));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_dma_free_bytes),
        mp_obj_new_int_from_uint(heap_caps_get_free_size(MALLOC_CAP_DMA)));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_dma_largest_block_bytes),
        mp_obj_new_int_from_uint(heap_caps_get_largest_free_block(MALLOC_CAP_DMA)));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_psram_bytes),
        mp_obj_new_int_from_uint((mp_uint_t)psram_bytes));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_oom_count),
        mp_obj_new_int_from_uint(s_oom_count));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_oom_last_size),
        mp_obj_new_int_from_uint(s_oom_last_size));
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_oom_last_caps),
        mp_obj_new_int_from_uint(s_oom_last_caps));
    return mem;
}

static mp_obj_t hal_py_mem_info(void) {
    return hal_build_mem_dict();
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_mem_info_obj, hal_py_mem_info);

static mp_obj_t hal_py_buf_hash(size_t n_args, const mp_obj_t *args) {
    /* args: (buf[, offset[, length]]) -> 32-bit FNV-1a hash */
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(args[0], &bufinfo, MP_BUFFER_READ);
    mp_int_t off_arg = (n_args >= 2) ? mp_obj_get_int(args[1]) : 0;
    if (off_arg < 0 || (size_t)off_arg > bufinfo.len) {
        mp_raise_ValueError(MP_ERROR_TEXT("offset out of range"));
    }
    size_t off = (size_t)off_arg;
    size_t max_len = bufinfo.len - off;
    size_t len = max_len;
    if (n_args >= 3) {
        mp_int_t len_arg = mp_obj_get_int(args[2]);
        if (len_arg < 0 || (size_t)len_arg > max_len) {
            mp_raise_ValueError(MP_ERROR_TEXT("length out of range"));
        }
        len = (size_t)len_arg;
    }
    const uint8_t *p = ((const uint8_t *)bufinfo.buf) + off;
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < len; ++i) {
        h ^= p[i];
        h *= 16777619u;
    }
    return mp_obj_new_int_from_uint(h);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_buf_hash_obj, 1, 3, hal_py_buf_hash);

static mp_obj_t hal_build_bus_dict(const hal_board_desc_t *desc) {
    mp_obj_t i2c_list = mp_obj_new_list(0, NULL);
    for (int port = 0; port < 2; ++port) {
        hal_i2c_bus_info_t info;
        if (hal_i2c_bus_get_info(port, &info)) {
            mp_obj_t entry = mp_obj_new_dict(9);
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_port), MP_OBJ_NEW_SMALL_INT(port));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_ready),
                mp_obj_new_bool(info.initialized));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_sda),
                MP_OBJ_NEW_SMALL_INT(info.sda_gpio));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_scl),
                MP_OBJ_NEW_SMALL_INT(info.scl_gpio));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_freq_hz),
                mp_obj_new_int_from_uint(info.freq_hz));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_tx_count),
                mp_obj_new_int_from_uint(info.tx_count));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_err_count),
                mp_obj_new_int_from_uint(info.err_count));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_recover_count),
                MP_OBJ_NEW_SMALL_INT(info.recover_count));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_cached_devs),
                MP_OBJ_NEW_SMALL_INT(info.cached_devs));
            mp_obj_list_append(i2c_list, entry);
        }
    }

    mp_obj_t spi_list = mp_obj_new_list(0, NULL);
    for (int host = 1; host <= 2; ++host) {
        hal_spi_bus_info_t sinfo;
        if (hal_spi_bus_get_info(host, &sinfo) && sinfo.initialized) {
            mp_obj_t entry = mp_obj_new_dict(7);
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_host), MP_OBJ_NEW_SMALL_INT(host));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_ready), mp_const_true);
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_sck),
                MP_OBJ_NEW_SMALL_INT(sinfo.sck_gpio));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_mosi),
                MP_OBJ_NEW_SMALL_INT(sinfo.mosi_gpio));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_miso),
                MP_OBJ_NEW_SMALL_INT(sinfo.miso_gpio));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_max_transfer_bytes),
                mp_obj_new_int(sinfo.max_transfer_bytes));
            mp_obj_dict_store(entry, MP_OBJ_NEW_QSTR(MP_QSTR_lock_count),
                mp_obj_new_int_from_uint(sinfo.lock_count));
            mp_obj_list_append(spi_list, entry);
        }
    }

    bool grove_present = (desc->grove_sda_gpio >= 0 && desc->grove_scl_gpio >= 0 &&
                          desc->grove_sda_gpio != desc->grove_scl_gpio);
    mp_obj_t grove = mp_obj_new_dict(4);
    mp_obj_dict_store(grove, MP_OBJ_NEW_QSTR(MP_QSTR_present), mp_obj_new_bool(grove_present));
    mp_obj_dict_store(grove, MP_OBJ_NEW_QSTR(MP_QSTR_port),
        MP_OBJ_NEW_SMALL_INT(grove_present ? desc->grove_i2c_port : -1));
    mp_obj_dict_store(grove, MP_OBJ_NEW_QSTR(MP_QSTR_sda),
        MP_OBJ_NEW_SMALL_INT(grove_present ? desc->grove_sda_gpio : -1));
    mp_obj_dict_store(grove, MP_OBJ_NEW_QSTR(MP_QSTR_scl),
        MP_OBJ_NEW_SMALL_INT(grove_present ? desc->grove_scl_gpio : -1));

    bool sd_present = ((desc->capabilities & HAL_CAP_SDCARD) != 0 && desc->sd_cs_gpio >= 0);
    mp_obj_t sdcard = mp_obj_new_dict(3);
    mp_obj_dict_store(sdcard, MP_OBJ_NEW_QSTR(MP_QSTR_present), mp_obj_new_bool(sd_present));
    mp_obj_dict_store(sdcard, MP_OBJ_NEW_QSTR(MP_QSTR_spi_host),
        MP_OBJ_NEW_SMALL_INT(sd_present ? desc->sd_spi_host : 0));
    mp_obj_dict_store(sdcard, MP_OBJ_NEW_QSTR(MP_QSTR_cs),
        MP_OBJ_NEW_SMALL_INT(sd_present ? desc->sd_cs_gpio : -1));

    mp_obj_t buses = mp_obj_new_dict(4);
    mp_obj_dict_store(buses, MP_OBJ_NEW_QSTR(MP_QSTR_i2c), i2c_list);
    mp_obj_dict_store(buses, MP_OBJ_NEW_QSTR(MP_QSTR_spi), spi_list);
    mp_obj_dict_store(buses, MP_OBJ_NEW_QSTR(MP_QSTR_grove), grove);
    mp_obj_dict_store(buses, MP_OBJ_NEW_QSTR(MP_QSTR_sdcard), sdcard);
    return buses;
}

static mp_obj_t hal_py_bus_info(void) {
    return hal_build_bus_dict(hal_board_get_desc());
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_bus_info_obj, hal_py_bus_info);

static mp_obj_t hal_py_describe(void) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t ota_state = ESP_OTA_IMG_UNDEFINED;
    bool rollback_pending = false;

    if (running != NULL && esp_ota_get_state_partition(running, &ota_state) == ESP_OK) {
        rollback_pending = (ota_state == ESP_OTA_IMG_PENDING_VERIFY);
    }

    mp_obj_t root = mp_obj_new_dict(16);
    hal_fill_board_fields(root, desc);
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_api_version), MP_OBJ_NEW_SMALL_INT(4));

    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_memory), hal_build_mem_dict());
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_buses), hal_build_bus_dict(desc));
    hal_dict_put_cstr(root, "wireless", hal_build_wireless_dict());
    hal_dict_put_cstr(root, "wired", hal_build_wired_dict());
    hal_dict_put_cstr(root, "expansion_ports", hal_build_exp_ports_list());
    hal_dict_put_cstr(root, "usb", hal_build_usb_dict());

    mp_obj_t ota = mp_obj_new_dict(2);
    const char *slot = (running != NULL) ? running->label : "unknown";
    mp_obj_dict_store(ota, MP_OBJ_NEW_QSTR(MP_QSTR_running_slot), hal_str(slot));
    mp_obj_dict_store(ota, MP_OBJ_NEW_QSTR(MP_QSTR_rollback_pending),
        mp_obj_new_bool(rollback_pending));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_ota), ota);

    return root;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_describe_obj, hal_py_describe);

/* --- Display Bindings --- */

static const hal_display_ops_t *s_dyn_display = NULL;
static hal_panel_cfg_t s_dyn_panel_cfg;

static inline const hal_display_ops_t *hal_active_display(const hal_board_desc_t *desc) {
    return (s_dyn_display != NULL) ? s_dyn_display : ((desc != NULL) ? desc->display : NULL);
}

static bool hal_disp_is_mono(const char *ctrl) {
    return ctrl != NULL && (strcmp(ctrl, "SSD1306") == 0 ||
                            strcmp(ctrl, "SH1106") == 0 ||
                            strcmp(ctrl, "SH1107") == 0 ||
                            strcmp(ctrl, "SSD1315") == 0);
}

static mp_obj_t hal_py_display_info(void) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    const hal_display_ops_t *disp = hal_active_display(desc);
    mp_obj_t d = mp_obj_new_dict(7);
    bool present = (disp != NULL);
    const char *ctrl = present ? disp->name : "NONE";
    const char *color_mode = !present ? "none" : (hal_disp_is_mono(ctrl) ? "mono" : "rgb565");
    const char *shape = (present && strcmp(ctrl, "GC9A01") == 0) ? "round" : "rect";
    int width = (s_dyn_display != NULL && s_dyn_panel_cfg.width > 0) ? s_dyn_panel_cfg.width : desc->display_width;
    int height = (s_dyn_display != NULL && s_dyn_panel_cfg.height > 0) ? s_dyn_panel_cfg.height : desc->display_height;
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_present), mp_obj_new_bool(present));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_controller), hal_str(ctrl));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_width), MP_OBJ_NEW_SMALL_INT(width));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_height), MP_OBJ_NEW_SMALL_INT(height));
    hal_dict_put_cstr(d, "color_mode", hal_str(color_mode));
    hal_dict_put_cstr(d, "shape", hal_str(shape));
    hal_dict_put_cstr(d, "dynamic", mp_obj_new_bool(s_dyn_display != NULL));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_display_info_obj, hal_py_display_info);

static mp_obj_t hal_py_display_attach(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_controller,
        ARG_width,
        ARG_height,
        ARG_color_mode,
        ARG_shape,
        ARG_bus,
        ARG_addr,
        ARG_i2c_port,
        ARG_spi_host,
        ARG_sclk,
        ARG_mosi,
        ARG_miso,
        ARG_cs,
        ARG_dc,
        ARG_rst,
        ARG_pclk_hz,
        ARG_col_offset,
        ARG_row_offset,
        ARG_invert,
        ARG_madctl,
    };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_controller, MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_width,      MP_ARG_REQUIRED | MP_ARG_INT, {.u_int = 128} },
        { MP_QSTR_height,     MP_ARG_REQUIRED | MP_ARG_INT, {.u_int = 64} },
        { MP_QSTR_color_mode, MP_ARG_KW_ONLY | MP_ARG_OBJ,  {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_shape,      MP_ARG_KW_ONLY | MP_ARG_OBJ,  {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_bus,        MP_ARG_KW_ONLY | MP_ARG_OBJ,  {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_addr,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0x3C} },
        { MP_QSTR_i2c_port,   MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_spi_host,   MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 1} },
        { MP_QSTR_sclk,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_mosi,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_miso,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_cs,         MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_dc,         MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_rst,        MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_pclk_hz,    MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 40000000} },
        { MP_QSTR_col_offset, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_row_offset, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_invert,     MP_ARG_KW_ONLY | MP_ARG_BOOL, {.u_bool = false} },
        { MP_QSTR_madctl,     MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0x08} },
    };
    mp_arg_val_t vals[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, vals);

#if !CONFIG_PYLOT_HAL_DYNAMIC_DISPLAY
    (void)vals;
    mp_raise_OSError(MP_ENODEV);
#else
    const char *ctrl = mp_obj_str_get_str(vals[ARG_controller].u_obj);
    int w = (int)vals[ARG_width].u_int;
    int h = (int)vals[ARG_height].u_int;
    if (w <= 0 || h <= 0 || w > 1024 || h > 1024) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid display dimensions"));
    }

    hal_panel_kind_t kind = HAL_PANEL_NONE;
    if (strcmp(ctrl, "SSD1306") == 0 || strcmp(ctrl, "SSD1315") == 0) {
        kind = HAL_PANEL_SSD1306_I2C;
    } else if (strcmp(ctrl, "SH1106") == 0) {
        kind = HAL_PANEL_SH1106_I2C;
    } else if (strcmp(ctrl, "SH1107") == 0) {
        kind = HAL_PANEL_SH1107_I2C;
    } else if (strcmp(ctrl, "ST7789") == 0 || strcmp(ctrl, "ST7789V2") == 0) {
        kind = HAL_PANEL_ST7789V2;
    } else if (strcmp(ctrl, "ILI9342C") == 0) {
        kind = HAL_PANEL_ILI9342C;
    } else if (strcmp(ctrl, "ILI9341") == 0) {
        kind = HAL_PANEL_ILI9341;
    } else if (strcmp(ctrl, "GC9107") == 0) {
        kind = HAL_PANEL_GC9107;
    } else if (strcmp(ctrl, "GC9A01") == 0) {
        kind = HAL_PANEL_GC9A01;
    } else {
        mp_raise_ValueError(MP_ERROR_TEXT("unsupported display controller"));
    }

    (void)vals[ARG_color_mode].u_obj;
    (void)vals[ARG_shape].u_obj;
    (void)vals[ARG_bus].u_obj;

    hal_panel_cfg_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.kind = kind;
    cfg.width = (uint16_t)w;
    cfg.height = (uint16_t)h;
    cfg.i2c_port = (int)vals[ARG_i2c_port].u_int;
    cfg.i2c_addr = (uint8_t)vals[ARG_addr].u_int;
    cfg.spi_host = (int)vals[ARG_spi_host].u_int;
    cfg.sclk_gpio = (int)vals[ARG_sclk].u_int;
    cfg.mosi_gpio = (int)vals[ARG_mosi].u_int;
    cfg.miso_gpio = (int)vals[ARG_miso].u_int;
    cfg.cs_gpio = (int)vals[ARG_cs].u_int;
    cfg.dc_gpio = (int)vals[ARG_dc].u_int;
    cfg.rst_gpio = (int)vals[ARG_rst].u_int;
    cfg.pclk_hz = (int)vals[ARG_pclk_hz].u_int;
    cfg.col_offset = (int)vals[ARG_col_offset].u_int;
    cfg.row_offset = (int)vals[ARG_row_offset].u_int;
    cfg.invert_colors = vals[ARG_invert].u_bool;
    cfg.madctl = (uint8_t)vals[ARG_madctl].u_int;

    if (s_dyn_display != NULL) {
        hal_panel_unbind();
        s_dyn_display = NULL;
    }
    hal_pin_guard_t *guard = hal_wireless_pin_guard();
    hal_pin_guard_release(guard, HAL_PIN_GUARD_DISPLAY_SLOT);

    uint64_t claim = hal_gpio_bit(cfg.sclk_gpio) | hal_gpio_bit(cfg.mosi_gpio) |
                     hal_gpio_bit(cfg.miso_gpio) | hal_gpio_bit(cfg.cs_gpio) |
                     hal_gpio_bit(cfg.dc_gpio) | hal_gpio_bit(cfg.rst_gpio);
    if (claim != 0ULL && !hal_pin_guard_claim(guard, HAL_PIN_GUARD_DISPLAY_SLOT, claim, false)) {
        mp_raise_ValueError(MP_ERROR_TEXT("display GPIO pin conflict with active peripheral"));
    }

    const hal_display_ops_t *ops = hal_panel_bind(&cfg);
    if (ops == NULL) {
        hal_pin_guard_release(guard, HAL_PIN_GUARD_DISPLAY_SLOT);
        mp_raise_OSError(MP_EIO);
    }
    s_dyn_panel_cfg = cfg;
    s_dyn_display = ops;
    return mp_const_true;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_KW(hal_py_display_attach_obj, 3, hal_py_display_attach);

static mp_obj_t hal_py_display_detach(void) {
    bool was_attached = (s_dyn_display != NULL);
#if CONFIG_PYLOT_HAL_DYNAMIC_DISPLAY
    if (was_attached) {
        hal_panel_unbind();
    }
#endif
    s_dyn_display = NULL;
    memset(&s_dyn_panel_cfg, 0, sizeof(s_dyn_panel_cfg));
    hal_pin_guard_release(hal_wireless_pin_guard(), HAL_PIN_GUARD_DISPLAY_SLOT);
    return mp_obj_new_bool(was_attached);
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_display_detach_obj, hal_py_display_detach);

#if PYLOTOS_HAS_DISPLAY
static uint8_t s_last_backlight_pct = 80;
static bool s_display_sleeping = false;

static const uint16_t *hal_parse_rgb565_rect(const mp_obj_t *args, int *x, int *y, int *w, int *h) {
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(args[0], &bufinfo, MP_BUFFER_READ);
    *x = mp_obj_get_int(args[1]);
    *y = mp_obj_get_int(args[2]);
    *w = mp_obj_get_int(args[3]);
    *h = mp_obj_get_int(args[4]);
    if (*w <= 0 || *h <= 0 || bufinfo.len < (size_t)(*w) * (size_t)(*h) * 2u) {
        mp_raise_ValueError(MP_ERROR_TEXT("buffer smaller than w*h*2"));
    }
    return (const uint16_t *)bufinfo.buf;
}

static void hal_usb_stream_tx(const char *data, size_t len) {
    if (data != NULL && len > 0) {
        mp_hal_stdout_tx_strn(data, len);
    }
}

static vstr_t *s_encode_vstr = NULL;

static void hal_vstr_stream_tx(const char *data, size_t len) {
    if (s_encode_vstr != NULL && data != NULL && len > 0) {
        vstr_add_strn(s_encode_vstr, data, len);
    }
}
#endif /* PYLOTOS_HAS_DISPLAY */

static mp_obj_t hal_py_display_backlight(mp_obj_t pct_obj) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    int pct = mp_obj_get_int(pct_obj);
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
#if PYLOTOS_HAS_DISPLAY
    if (pct > 0) {
        s_last_backlight_pct = (uint8_t)pct;
    }
#endif
    if (desc->pmic != NULL && desc->pmic->set_backlight != NULL) {
        (void)desc->pmic->set_backlight((uint8_t)pct);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_display_backlight_obj, hal_py_display_backlight);

static mp_obj_t hal_py_display_sleep(mp_obj_t enable_obj) {
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    const hal_display_ops_t *disp = hal_active_display(desc);
    bool enable = mp_obj_is_true(enable_obj);
    if (disp == NULL) {
        return mp_const_false;
    }
    if (enable) {
        if (desc->pmic != NULL && desc->pmic->set_backlight != NULL) {
            (void)desc->pmic->set_backlight(0);
        }
        if (disp->sleep != NULL) {
            (void)disp->sleep(true);
        }
        s_display_sleeping = true;
    } else {
        if (disp->sleep != NULL) {
            (void)disp->sleep(false);
        }
        if (desc->pmic != NULL && desc->pmic->set_backlight != NULL) {
            (void)desc->pmic->set_backlight(s_last_backlight_pct);
        }
        s_display_sleeping = false;
    }
    return mp_const_true;
#else
    (void)enable_obj;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_display_sleep_obj, hal_py_display_sleep);

static mp_obj_t hal_py_display_fill(mp_obj_t col_obj) {
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    const hal_display_ops_t *disp = hal_active_display(desc);
    if (disp != NULL && disp->fill != NULL) {
        (void)disp->fill((uint16_t)mp_obj_get_int(col_obj));
    }
#else
    (void)col_obj;
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_display_fill_obj, hal_py_display_fill);

static mp_obj_t hal_py_display_blit(size_t n_args, const mp_obj_t *args) {
    /* args: (buf, x, y, w, h) */
    (void)n_args;
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (hal_active_display(desc) == NULL) {
        return mp_const_none;
    }
    int x, y, w, h;
    const uint16_t *px = hal_parse_rgb565_rect(args, &x, &y, &w, &h);
    (void)hal_panel_blit_rgb565_le(x, y, w, h, px);
#else
    (void)args;
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_display_blit_obj, 5, 5, hal_py_display_blit);

static mp_obj_t hal_py_display_stream(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (hal_active_display(desc) == NULL) {
        hal_panel_set_stream_sink(NULL);
        return mp_const_false;
    }
    if (n_args >= 1) {
        hal_panel_set_stream_sink(mp_obj_is_true(args[0]) ? hal_usb_stream_tx : NULL);
    }
    return mp_obj_new_bool(hal_panel_stream_enabled());
#else
    (void)n_args;
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_display_stream_obj, 0, 1, hal_py_display_stream);

static mp_obj_t hal_py_display_emit_frame(size_t n_args, const mp_obj_t *args) {
    /* args: (buf, x, y, w, h) */
    (void)n_args;
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (desc->display == NULL) {
        return mp_const_false;
    }
    int x, y, w, h;
    const uint16_t *px = hal_parse_rgb565_rect(args, &x, &y, &w, &h);
    hal_panel_stream_emit_rect_to(hal_usb_stream_tx, x, y, w, h, px);
    return mp_const_true;
#else
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_display_emit_frame_obj, 5, 5,
                                           hal_py_display_emit_frame);

static mp_obj_t hal_py_display_emit_snap(void) {
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (desc->display == NULL) {
        return mp_const_false;
    }
    hal_panel_stream_emit_snap_to(hal_usb_stream_tx);
    return mp_const_true;
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_display_emit_snap_obj, hal_py_display_emit_snap);

static mp_obj_t hal_py_display_encode_rle(size_t n_args, const mp_obj_t *args) {
    /* args: (buf, x, y, w, h) -> bytes (`@@PYFB:R,...\r\n`) */
    (void)n_args;
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (desc->display == NULL) {
        return mp_const_empty_bytes;
    }
    int x, y, w, h;
    const uint16_t *px = hal_parse_rgb565_rect(args, &x, &y, &w, &h);
    vstr_t vstr;
    vstr_init(&vstr, 256);
    s_encode_vstr = &vstr;
    hal_panel_stream_emit_rect_to(hal_vstr_stream_tx, x, y, w, h, px);
    s_encode_vstr = NULL;
    mp_obj_t res = mp_obj_new_bytes((const byte *)vstr.buf, vstr.len);
    vstr_clear(&vstr);
    return res;
#else
    (void)args;
    return mp_const_empty_bytes;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_display_encode_rle_obj, 5, 5,
                                           hal_py_display_encode_rle);

static mp_obj_t hal_py_boot_splash(void) {
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    hal_boot_splash_render(desc->display, desc->board_name, PYLOTOS_VERSION);
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_boot_splash_obj, hal_py_boot_splash);

static mp_obj_t hal_py_boot_splash_progress(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_DISPLAY
    const hal_board_desc_t *desc = hal_board_get_desc();
    const char *step = mp_obj_str_get_str(args[0]);
    const char *detail = mp_obj_str_get_str(args[1]);
    int pct = mp_obj_get_int(args[2]);
    bool ok = (n_args >= 4) ? mp_obj_is_true(args[3]) : true;
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    hal_boot_splash_progress(desc->display, step, detail, (uint8_t)pct, ok);
#else
    (void)n_args;
    (void)args;
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_boot_splash_progress_obj, 3, 4,
                                           hal_py_boot_splash_progress);

/* --- Power & Battery Bindings --- */

static mp_obj_t hal_py_power_status(void) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    const char *name = (desc->pmic != NULL) ? desc->pmic->name : "NONE";
    hal_power_telemetry_t tel;
    memset(&tel, 0, sizeof(tel));
    tel.temp_c_x10 = HAL_PMIC_TEMP_UNAVAILABLE;

    if (desc->pmic != NULL) {
        if (desc->pmic->get_telemetry != NULL && desc->pmic->get_telemetry(&tel) == ESP_OK) {
            /* Full telemetry snapshot populated by PMIC/ADC driver */
        } else {
            if (desc->pmic->get_battery_mv != NULL &&
                desc->pmic->get_battery_mv(&tel.battery_mv) == ESP_OK) {
                tel.battery_present = (tel.battery_mv > 2500);
            }
            if (desc->pmic->get_battery_pct != NULL) {
                (void)desc->pmic->get_battery_pct(&tel.battery_pct);
            }
            if (desc->pmic->is_charging != NULL) {
                (void)desc->pmic->is_charging(&tel.charging);
            }
        }
    }

    mp_obj_t d = mp_obj_new_dict(9);
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_pmic), hal_str(name));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_present), mp_obj_new_bool(tel.battery_present));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_battery_mv),
        MP_OBJ_NEW_SMALL_INT(tel.battery_mv));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_battery_pct),
        MP_OBJ_NEW_SMALL_INT(tel.battery_pct));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_charging), mp_obj_new_bool(tel.charging));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_vbus_present),
        mp_obj_new_bool(tel.vbus_present));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_vbus_mv), MP_OBJ_NEW_SMALL_INT(tel.vbus_mv));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_current_ma),
        MP_OBJ_NEW_SMALL_INT(tel.current_ma));
    if (tel.temp_c_x10 == HAL_PMIC_TEMP_UNAVAILABLE) {
        mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_temp_c), mp_const_none);
    } else {
#if MICROPY_PY_BUILTINS_FLOAT
        mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_temp_c),
            mp_obj_new_float((mp_float_t)tel.temp_c_x10 / (mp_float_t)10.0));
#else
        mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_temp_c),
            MP_OBJ_NEW_SMALL_INT(tel.temp_c_x10 / 10));
#endif
    }
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_power_status_obj, hal_py_power_status);

static mp_obj_t hal_py_power_off(void) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (desc->pmic != NULL && desc->pmic->power_off != NULL) {
        (void)desc->pmic->power_off();
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_power_off_obj, hal_py_power_off);

static mp_obj_t hal_py_power_vibrate(size_t n_args, const mp_obj_t *args) {
    /* args: (pct[, duration_ms=0]) -> bool */
    const hal_board_desc_t *desc = hal_board_get_desc();
    int pct = mp_obj_get_int(args[0]);
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    if (desc->pmic == NULL || desc->pmic->set_vibration == NULL) {
        return mp_const_false;
    }
    if (desc->pmic->set_vibration((uint8_t)pct) != ESP_OK) {
        return mp_const_false;
    }
    if (n_args >= 2) {
        int ms = mp_obj_get_int(args[1]);
        if (ms > 0 && pct > 0) {
            mp_hal_delay_ms((mp_uint_t)ms);
            (void)desc->pmic->set_vibration(0);
        }
    }
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_power_vibrate_obj, 1, 2, hal_py_power_vibrate);

static mp_obj_t hal_py_power_set_charge_ma(mp_obj_t ma_obj) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    int ma = mp_obj_get_int(ma_obj);
    if (ma < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("charge_ma < 0"));
    }
    if (desc->pmic == NULL || desc->pmic->set_charge_ma == NULL) {
        return mp_const_false;
    }
    return mp_obj_new_bool(desc->pmic->set_charge_ma((uint16_t)ma) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_power_set_charge_ma_obj, hal_py_power_set_charge_ma);

/* --- Shared I2C Bus Manager Bindings --- */

static uint8_t hal_check_i2c_addr(mp_int_t addr) {
    if (addr < 0x08 || addr > 0x77) {
        mp_raise_ValueError(MP_ERROR_TEXT("I2C addr out of range"));
    }
    return (uint8_t)addr;
}

static NORETURN void hal_raise_i2c_err(esp_err_t err) {
    if (err == ESP_ERR_INVALID_ARG || err == ESP_ERR_INVALID_STATE) {
        mp_raise_OSError(MP_EINVAL);
    }
    mp_raise_OSError(MP_EIO);
}

static mp_obj_t hal_py_i2c_init(size_t n_args, const mp_obj_t *args) {
    /* args: ([port=0, sda=-1, scl=-1, freq=400000]) -> bool */
    const hal_board_desc_t *desc = hal_board_get_desc();
    int port = (n_args >= 1) ? mp_obj_get_int(args[0]) : 0;
    int sda = (n_args >= 2) ? mp_obj_get_int(args[1]) : -1;
    int scl = (n_args >= 3) ? mp_obj_get_int(args[2]) : -1;
    mp_int_t freq_arg = (n_args >= 4) ? mp_obj_get_int(args[3]) : 400000;
    if (freq_arg <= 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid freq"));
    }
    if ((sda < 0 || scl < 0) && hal_i2c_bus_is_ready(port)) {
        return mp_const_true;
    }
    if ((sda < 0 || scl < 0) &&
        desc->grove_sda_gpio >= 0 && desc->grove_scl_gpio >= 0 &&
        desc->grove_sda_gpio != desc->grove_scl_gpio &&
        port == desc->grove_i2c_port) {
        sda = desc->grove_sda_gpio;
        scl = desc->grove_scl_gpio;
    }
    if (sda < 0 || scl < 0 || sda == scl) {
        mp_raise_ValueError(MP_ERROR_TEXT("sda/scl pins required"));
    }
    return mp_obj_new_bool(hal_i2c_bus_init(port, sda, scl, (uint32_t)freq_arg) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_i2c_init_obj, 0, 4, hal_py_i2c_init);

static mp_obj_t hal_py_i2c_recover(size_t n_args, const mp_obj_t *args) {
    int port = (n_args >= 1) ? mp_obj_get_int(args[0]) : 0;
    return mp_obj_new_bool(hal_i2c_bus_recover(port) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_i2c_recover_obj, 0, 1, hal_py_i2c_recover);

static mp_obj_t hal_py_i2c_scan(size_t n_args, const mp_obj_t *args) {
    int port = (n_args >= 1) ? mp_obj_get_int(args[0]) : 0;
    uint8_t addrs[32];
    size_t count = hal_i2c_scan(port, addrs, sizeof(addrs));
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (size_t i = 0; i < count; ++i) {
        mp_obj_list_append(list, MP_OBJ_NEW_SMALL_INT(addrs[i]));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_i2c_scan_obj, 0, 1, hal_py_i2c_scan);

static mp_obj_t hal_py_i2c_writeto(mp_obj_t port_obj, mp_obj_t addr_obj, mp_obj_t buf_obj) {
    int port = mp_obj_get_int(port_obj);
    uint8_t addr = hal_check_i2c_addr(mp_obj_get_int(addr_obj));
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_obj, &bufinfo, MP_BUFFER_READ);
    esp_err_t err = hal_i2c_writeto(port, addr, (const uint8_t *)bufinfo.buf, bufinfo.len);
    if (err != ESP_OK) {
        hal_raise_i2c_err(err);
    }
    return MP_OBJ_NEW_SMALL_INT((mp_int_t)bufinfo.len);
}
static MP_DEFINE_CONST_FUN_OBJ_3(hal_py_i2c_writeto_obj, hal_py_i2c_writeto);

static uint8_t hal_parse_i2c_reg(mp_obj_t reg_obj, size_t n_args, const mp_obj_t *args,
                                 size_t addrsize_idx, uint16_t *reg_out) {
    mp_int_t reg = mp_obj_get_int(reg_obj);
    int addrsize = (n_args > addrsize_idx) ? mp_obj_get_int(args[addrsize_idx]) : 8;
    if (addrsize != 8 && addrsize != 16) {
        mp_raise_ValueError(MP_ERROR_TEXT("addrsize must be 8 or 16"));
    }
    if (reg < 0 || (addrsize == 8 && reg > 0xFF) || reg > 0xFFFF) {
        mp_raise_ValueError(MP_ERROR_TEXT("reg out of range"));
    }
    *reg_out = (uint16_t)reg;
    return (uint8_t)addrsize;
}

static mp_obj_t hal_i2c_read_common(int port, uint8_t addr, bool has_mem, uint16_t reg,
                                    uint8_t addrsize, mp_int_t nbytes) {
    if (nbytes < 0 || nbytes > 4096) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid length"));
    }
    if (nbytes == 0) {
        return mp_const_empty_bytes;
    }
    vstr_t vstr;
    vstr_init_len(&vstr, (size_t)nbytes);
    esp_err_t err = has_mem
        ? hal_i2c_read_mem(port, addr, reg, addrsize, (uint8_t *)vstr.buf, (size_t)nbytes)
        : hal_i2c_readfrom(port, addr, (uint8_t *)vstr.buf, (size_t)nbytes);
    if (err != ESP_OK) {
        vstr_clear(&vstr);
        hal_raise_i2c_err(err);
    }
    mp_obj_t res = mp_obj_new_bytes((const byte *)vstr.buf, vstr.len);
    vstr_clear(&vstr);
    return res;
}

static mp_obj_t hal_py_i2c_readfrom(mp_obj_t port_obj, mp_obj_t addr_obj, mp_obj_t nbytes_obj) {
    int port = mp_obj_get_int(port_obj);
    uint8_t addr = hal_check_i2c_addr(mp_obj_get_int(addr_obj));
    return hal_i2c_read_common(port, addr, false, 0, 8, mp_obj_get_int(nbytes_obj));
}
static MP_DEFINE_CONST_FUN_OBJ_3(hal_py_i2c_readfrom_obj, hal_py_i2c_readfrom);

static mp_obj_t hal_py_i2c_writeto_mem(size_t n_args, const mp_obj_t *args) {
    /* args: (port, addr, reg, buf[, addrsize=8]) -> None */
    int port = mp_obj_get_int(args[0]);
    uint8_t addr = hal_check_i2c_addr(mp_obj_get_int(args[1]));
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(args[3], &bufinfo, MP_BUFFER_READ);
    uint16_t reg = 0;
    uint8_t addrsize = hal_parse_i2c_reg(args[2], n_args, args, 4, &reg);
    esp_err_t err = hal_i2c_write_mem(port, addr, reg, addrsize,
                                      (const uint8_t *)bufinfo.buf, bufinfo.len);
    if (err != ESP_OK) {
        hal_raise_i2c_err(err);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_i2c_writeto_mem_obj, 4, 5,
                                           hal_py_i2c_writeto_mem);

static mp_obj_t hal_py_i2c_readfrom_mem(size_t n_args, const mp_obj_t *args) {
    /* args: (port, addr, reg, nbytes[, addrsize=8]) -> bytes */
    int port = mp_obj_get_int(args[0]);
    uint8_t addr = hal_check_i2c_addr(mp_obj_get_int(args[1]));
    uint16_t reg = 0;
    uint8_t addrsize = hal_parse_i2c_reg(args[2], n_args, args, 4, &reg);
    return hal_i2c_read_common(port, addr, true, reg, addrsize, mp_obj_get_int(args[3]));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_i2c_readfrom_mem_obj, 4, 5,
                                           hal_py_i2c_readfrom_mem);

/* --- Input & Audio Bindings --- */

static mp_obj_t hal_py_input_poll(void) {
    hal_input_event_t evt;
    if (!hal_input_poll(&evt)) {
        return mp_const_none;
    }
    char ch_buf[2] = { evt.ch, '\0' };
    mp_obj_t items[6] = {
        MP_OBJ_NEW_SMALL_INT(evt.type),
        MP_OBJ_NEW_SMALL_INT(evt.code),
        mp_obj_new_str(ch_buf, evt.ch ? 1 : 0),
        MP_OBJ_NEW_SMALL_INT(evt.modifiers),
        MP_OBJ_NEW_SMALL_INT(evt.x),
        MP_OBJ_NEW_SMALL_INT(evt.y),
    };
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_input_poll_obj, hal_py_input_poll);

static mp_obj_t hal_py_input_matrix(void) {
    return mp_obj_new_int_from_ull(hal_input_get_matrix_state());
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_input_matrix_obj, hal_py_input_matrix);

static mp_obj_t hal_py_input_info(void) {
    hal_input_caps_t caps;
    hal_input_get_caps(&caps);
    mp_obj_t d = mp_obj_new_dict(6);
    hal_dict_put_cstr(d, "keyboard", mp_obj_new_bool(caps.keyboard));
    hal_dict_put_cstr(d, "touch", mp_obj_new_bool(caps.touch));
    hal_dict_put_cstr(d, "encoder", mp_obj_new_bool(caps.encoder));
    hal_dict_put_cstr(d, "trackball", mp_obj_new_bool(caps.trackball));
    hal_dict_put_cstr(d, "buttons", MP_OBJ_NEW_SMALL_INT(caps.buttons));
    hal_dict_put_cstr(d, "single_btn", mp_obj_new_bool(caps.single_btn));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_input_info_obj, hal_py_input_info);

static mp_obj_t hal_py_boot_btn_pressed(void) {
    return mp_obj_new_bool(hal_input_is_boot_btn_pressed());
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_boot_btn_pressed_obj, hal_py_boot_btn_pressed);

static mp_obj_t hal_py_beep(size_t n_args, const mp_obj_t *args) {
    uint16_t freq = (n_args >= 1) ? (uint16_t)mp_obj_get_int(args[0]) : 880;
    uint16_t ms   = (n_args >= 2) ? (uint16_t)mp_obj_get_int(args[1]) : 45;
    uint8_t vol   = (n_args >= 3) ? (uint8_t)mp_obj_get_int(args[2])  : 40;
    (void)hal_audio_beep(freq, ms, vol);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_beep_obj, 0, 3, hal_py_beep);

/* --- ESP-IDF NVS String Helpers (compatible with Web Flasher NVS_TYPE_STR) --- */

static esp_err_t hal_nvs_open_ensure(const char *ns, nvs_open_mode_t mode, nvs_handle_t *h) {
    esp_err_t err = nvs_open(ns, mode, h);
    if (err == ESP_ERR_NVS_NOT_INITIALIZED) {
        (void)nvs_flash_init();
        err = nvs_open(ns, mode, h);
    }
    return err;
}

static mp_obj_t hal_py_nvs_get_str(mp_obj_t ns_obj, mp_obj_t key_obj) {
    const char *ns = mp_obj_str_get_str(ns_obj);
    const char *key = mp_obj_str_get_str(key_obj);
    nvs_handle_t h;
    if (hal_nvs_open_ensure(ns, NVS_READONLY, &h) != ESP_OK) {
        return mp_const_none;
    }
    size_t req = 0;
    esp_err_t err = nvs_get_str(h, key, NULL, &req);
    if (err != ESP_OK || req == 0) {
        nvs_close(h);
        return mp_const_none;
    }
    char *buf = m_new(char, req);
    err = nvs_get_str(h, key, buf, &req);
    nvs_close(h);
    if (err != ESP_OK) {
        m_del(char, buf, req);
        return mp_const_none;
    }
    mp_obj_t res = mp_obj_new_str(buf, req - 1);
    m_del(char, buf, req);
    return res;
}
static MP_DEFINE_CONST_FUN_OBJ_2(hal_py_nvs_get_str_obj, hal_py_nvs_get_str);

static mp_obj_t hal_py_nvs_set_str(mp_obj_t ns_obj, mp_obj_t key_obj, mp_obj_t val_obj) {
    const char *ns = mp_obj_str_get_str(ns_obj);
    const char *key = mp_obj_str_get_str(key_obj);
    const char *val = mp_obj_str_get_str(val_obj);
    nvs_handle_t h;
    if (hal_nvs_open_ensure(ns, NVS_READWRITE, &h) != ESP_OK) {
        return mp_const_false;
    }
    esp_err_t err = nvs_set_str(h, key, val);
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    return mp_obj_new_bool(err == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_3(hal_py_nvs_set_str_obj, hal_py_nvs_set_str);

static mp_obj_t hal_py_nvs_erase(mp_obj_t ns_obj, mp_obj_t key_obj) {
    const char *ns = mp_obj_str_get_str(ns_obj);
    const char *key = mp_obj_str_get_str(key_obj);
    nvs_handle_t h;
    if (nvs_open(ns, NVS_READWRITE, &h) != ESP_OK) {
        return mp_const_false;
    }
    esp_err_t err = nvs_erase_key(h, key);
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    return mp_obj_new_bool(err == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_2(hal_py_nvs_erase_obj, hal_py_nvs_erase);

/* --- Thread-Safe SPI microSD Block Device Bindings --- */

static mp_obj_t hal_sd_info_to_dict(const hal_sdcard_info_t *info) {
    mp_obj_t d = mp_obj_new_dict(8);
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_supported), mp_obj_new_bool(info->supported));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_ready), mp_obj_new_bool(info->ready));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_spi_host), MP_OBJ_NEW_SMALL_INT(info->spi_host));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_cs), MP_OBJ_NEW_SMALL_INT(info->cs_gpio));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_sector_size),
        mp_obj_new_int_from_uint(info->sector_size));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_sector_count),
        mp_obj_new_int_from_uint(info->sector_count));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_size_mb),
        mp_obj_new_int_from_uint(info->size_mb));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_name), hal_str(info->name));
    return d;
}

static mp_obj_t hal_py_sd_init(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_SDCARD
    int freq_khz = (n_args >= 1) ? mp_obj_get_int(args[0]) : 16000;
    esp_err_t err = hal_sdcard_init(freq_khz);
    if (err == ESP_ERR_NOT_SUPPORTED) {
        mp_raise_OSError(MP_ENODEV);
    }
    if (err != ESP_OK) {
        mp_raise_OSError(MP_EIO);
    }
    hal_sdcard_info_t info;
    hal_sdcard_get_info(&info);
    return hal_sd_info_to_dict(&info);
#else
    (void)n_args;
    (void)args;
    mp_raise_OSError(MP_ENODEV);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_sd_init_obj, 0, 1, hal_py_sd_init);

static mp_obj_t hal_py_sd_deinit(void) {
#if PYLOTOS_HAS_SDCARD
    hal_sdcard_deinit();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_sd_deinit_obj, hal_py_sd_deinit);

static mp_obj_t hal_py_sd_info(void) {
    hal_sdcard_info_t info;
    hal_sdcard_get_info(&info);
    return hal_sd_info_to_dict(&info);
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_sd_info_obj, hal_py_sd_info);

static mp_obj_t hal_sd_rw_common(mp_obj_t blk_obj, mp_obj_t buf_obj, bool is_write) {
    mp_int_t blk = mp_obj_get_int(blk_obj);
    if (blk < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("block_num < 0"));
    }
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_obj, &bufinfo, is_write ? MP_BUFFER_READ : MP_BUFFER_WRITE);
#if PYLOTOS_HAS_SDCARD
    esp_err_t err = is_write
        ? hal_sdcard_writeblocks((uint32_t)blk, (const uint8_t *)bufinfo.buf, bufinfo.len)
        : hal_sdcard_readblocks((uint32_t)blk, (uint8_t *)bufinfo.buf, bufinfo.len);
    if (err == ESP_ERR_INVALID_ARG) {
        mp_raise_ValueError(MP_ERROR_TEXT("buffer not multiple of sector size"));
    }
    if (err != ESP_OK) {
        mp_raise_OSError(MP_EIO);
    }
    return mp_const_none;
#else
    mp_raise_OSError(MP_EIO);
#endif
}

static mp_obj_t hal_py_sd_readblocks(mp_obj_t blk_obj, mp_obj_t buf_obj) {
    return hal_sd_rw_common(blk_obj, buf_obj, false);
}
static MP_DEFINE_CONST_FUN_OBJ_2(hal_py_sd_readblocks_obj, hal_py_sd_readblocks);

static mp_obj_t hal_py_sd_writeblocks(mp_obj_t blk_obj, mp_obj_t buf_obj) {
    return hal_sd_rw_common(blk_obj, buf_obj, true);
}
static MP_DEFINE_CONST_FUN_OBJ_2(hal_py_sd_writeblocks_obj, hal_py_sd_writeblocks);

/* --- Native ESP-IDF mDNS Service Advertisement (`espressif__mdns`) --- */

static mp_obj_t hal_py_mdns_start(size_t n_args, const mp_obj_t *args) {
    /* args: (hostname[, instance_name[, services]]) -> bool
     * services: iterable of (service_type, proto, port[, ((k, v), ...)])
     */
#if defined(PYLOTOS_HAS_MDNS) && PYLOTOS_MOD_MDNS
    const char *hostname = mp_obj_str_get_str(args[0]);
    const char *instance = (n_args >= 2 && args[1] != mp_const_none)
        ? mp_obj_str_get_str(args[1])
        : hostname;

    esp_err_t err = mdns_init();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return mp_const_false;
    }
    if (hostname[0] != '\0') {
        err = mdns_hostname_set(hostname);
        if (err != ESP_OK) {
            return mp_const_false;
        }
    }
    if (instance[0] != '\0') {
        (void)mdns_instance_name_set(instance);
    }
    (void)mdns_service_remove_all();

    if (n_args >= 3 && args[2] != mp_const_none) {
        mp_obj_t *svc_items = NULL;
        size_t svc_len = 0;
        mp_obj_get_array(args[2], &svc_len, &svc_items);
        for (size_t i = 0; i < svc_len; ++i) {
            mp_obj_t *fields = NULL;
            size_t n_fields = 0;
            mp_obj_get_array(svc_items[i], &n_fields, &fields);
            if (n_fields < 3) {
                continue;
            }
            const char *svc_type = mp_obj_str_get_str(fields[0]);
            const char *proto = mp_obj_str_get_str(fields[1]);
            int port = mp_obj_get_int(fields[2]);
            if (port <= 0 || port > 65535) {
                continue;
            }
            mdns_txt_item_t txt[8];
            size_t txt_cnt = 0;
            if (n_fields >= 4 && fields[3] != mp_const_none) {
                mp_obj_t *pairs = NULL;
                size_t n_pairs = 0;
                mp_obj_get_array(fields[3], &n_pairs, &pairs);
                for (size_t j = 0; j < n_pairs && txt_cnt < 8; ++j) {
                    mp_obj_t *kv = NULL;
                    size_t n_kv = 0;
                    mp_obj_get_array(pairs[j], &n_kv, &kv);
                    if (n_kv == 2) {
                        txt[txt_cnt].key = mp_obj_str_get_str(kv[0]);
                        txt[txt_cnt].value = mp_obj_str_get_str(kv[1]);
                        txt_cnt++;
                    }
                }
            }
            (void)mdns_service_add(NULL, svc_type, proto, (uint16_t)port,
                                   txt_cnt > 0 ? txt : NULL, txt_cnt);
        }
    }
    return mp_const_true;
#else
    (void)n_args;
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_mdns_start_obj, 1, 3, hal_py_mdns_start);

static mp_obj_t hal_py_mdns_stop(void) {
#if defined(PYLOTOS_HAS_MDNS) && PYLOTOS_MOD_MDNS
    (void)mdns_service_remove_all();
    return mp_const_true;
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_mdns_stop_obj, hal_py_mdns_stop);

/* --- Flash ELF Core Dump Diagnostics (`coredump` partition @ 0x13000) --- */

static mp_obj_t hal_py_coredump_info(void) {
    mp_obj_t d = mp_obj_new_dict(9);
    mp_obj_t bt_list = mp_obj_new_list(0, NULL);
#if defined(PYLOTOS_HAS_COREDUMP)
    hal_dict_put_cstr(d, "enabled", mp_const_true);
    size_t cd_addr = 0;
    size_t cd_size = 0;
    bool present = (esp_core_dump_image_check() == ESP_OK &&
                    esp_core_dump_image_get(&cd_addr, &cd_size) == ESP_OK && cd_size > 0);
    hal_dict_put_cstr(d, "present", mp_obj_new_bool(present));
    hal_dict_put_cstr(d, "size", mp_obj_new_int_from_uint(present ? cd_size : 0));

    char task_buf[20] = { 0 };
    char pc_buf[16] = { 0 };
    char sha_buf[68] = { 0 };
    char reason_buf[160] = { 0 };
    mp_int_t cause = 0;

#if CONFIG_ESP_COREDUMP_DATA_FORMAT_ELF
    if (present) {
        esp_core_dump_summary_t *summary =
            (esp_core_dump_summary_t *)calloc(1, sizeof(esp_core_dump_summary_t));
        if (summary != NULL) {
            if (esp_core_dump_get_summary(summary) == ESP_OK) {
                size_t tlen = strnlen(summary->exc_task, sizeof(summary->exc_task));
                if (tlen >= sizeof(task_buf)) {
                    tlen = sizeof(task_buf) - 1;
                }
                memcpy(task_buf, summary->exc_task, tlen);
                task_buf[tlen] = '\0';

                snprintf(pc_buf, sizeof(pc_buf), "0x%08lx", (unsigned long)summary->exc_pc);

                size_t slen =
                    strnlen((const char *)summary->app_elf_sha256, sizeof(summary->app_elf_sha256));
                if (slen >= sizeof(sha_buf)) {
                    slen = sizeof(sha_buf) - 1;
                }
                memcpy(sha_buf, summary->app_elf_sha256, slen);
                sha_buf[slen] = '\0';

#if CONFIG_IDF_TARGET_ARCH_XTENSA
                cause = (mp_int_t)summary->ex_info.exc_cause;
                uint32_t depth = summary->exc_bt_info.depth;
                if (depth > 16) {
                    depth = 16;
                }
                for (uint32_t i = 0; i < depth; ++i) {
                    char addr_s[16];
                    int n = snprintf(addr_s, sizeof(addr_s), "0x%08lx",
                                     (unsigned long)summary->exc_bt_info.bt[i]);
                    if (n > 0) {
                        mp_obj_list_append(bt_list, mp_obj_new_str(addr_s, (size_t)n));
                    }
                }
#elif CONFIG_IDF_TARGET_ARCH_RISCV
                cause = (mp_int_t)summary->ex_info.mcause;
                if (summary->exc_pc != 0) {
                    mp_obj_list_append(bt_list, hal_str(pc_buf));
                }
                if (summary->ex_info.ra != 0 && summary->ex_info.ra != summary->exc_pc) {
                    char ra_s[16];
                    int n = snprintf(ra_s, sizeof(ra_s), "0x%08lx",
                                     (unsigned long)summary->ex_info.ra);
                    if (n > 0) {
                        mp_obj_list_append(bt_list, mp_obj_new_str(ra_s, (size_t)n));
                    }
                }
#endif
            }
            free(summary);
        }
        if (esp_core_dump_get_panic_reason(reason_buf, sizeof(reason_buf)) != ESP_OK) {
            reason_buf[0] = '\0';
        }
    }
#endif

    hal_dict_put_cstr(d, "task", hal_str(task_buf));
    hal_dict_put_cstr(d, "pc", hal_str(pc_buf));
    hal_dict_put_cstr(d, "cause", mp_obj_new_int(cause));
    hal_dict_put_cstr(d, "reason", hal_str(reason_buf));
    hal_dict_put_cstr(d, "sha256", hal_str(sha_buf));
    hal_dict_put_cstr(d, "backtrace", bt_list);
#else
    hal_dict_put_cstr(d, "enabled", mp_const_false);
    hal_dict_put_cstr(d, "present", mp_const_false);
    hal_dict_put_cstr(d, "size", MP_OBJ_NEW_SMALL_INT(0));
    hal_dict_put_cstr(d, "task", mp_obj_new_str("", 0));
    hal_dict_put_cstr(d, "pc", mp_obj_new_str("", 0));
    hal_dict_put_cstr(d, "cause", MP_OBJ_NEW_SMALL_INT(0));
    hal_dict_put_cstr(d, "reason", mp_obj_new_str("", 0));
    hal_dict_put_cstr(d, "sha256", mp_obj_new_str("", 0));
    hal_dict_put_cstr(d, "backtrace", bt_list);
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_coredump_info_obj, hal_py_coredump_info);

static mp_obj_t hal_py_coredump_read(size_t n_args, const mp_obj_t *args) {
    mp_int_t offset = (n_args >= 1 && args[0] != mp_const_none) ? mp_obj_get_int(args[0]) : 0;
    mp_int_t length = (n_args >= 2 && args[1] != mp_const_none) ? mp_obj_get_int(args[1]) : 1024;
    if (offset < 0 || length < 1) {
        mp_raise_ValueError(MP_ERROR_TEXT("offset >= 0 and length >= 1 required"));
    }
    if (length > 4096) {
        length = 4096;
    }
#if defined(PYLOTOS_HAS_COREDUMP)
    size_t cd_addr = 0;
    size_t cd_size = 0;
    if (esp_core_dump_image_get(&cd_addr, &cd_size) != ESP_OK || cd_size == 0 ||
        (size_t)offset >= cd_size) {
        return mp_const_empty_bytes;
    }
    const esp_partition_t *part = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_COREDUMP, NULL);
    if (part == NULL) {
        return mp_const_empty_bytes;
    }
    size_t part_base = (cd_addr >= part->address) ? (cd_addr - part->address) : 0;
    size_t read_off = part_base + (size_t)offset;
    if (read_off >= part->size) {
        return mp_const_empty_bytes;
    }
    size_t avail = cd_size - (size_t)offset;
    if (avail > part->size - read_off) {
        avail = part->size - read_off;
    }
    size_t to_read = ((size_t)length < avail) ? (size_t)length : avail;
    if (to_read == 0) {
        return mp_const_empty_bytes;
    }
    uint8_t *buf = (uint8_t *)malloc(to_read);
    if (buf == NULL) {
        mp_raise_OSError(MP_ENOMEM);
    }
    esp_err_t err = esp_partition_read(part, read_off, buf, to_read);
    if (err != ESP_OK) {
        free(buf);
        mp_raise_OSError(MP_EIO);
    }
    mp_obj_t out = mp_obj_new_bytes(buf, to_read);
    free(buf);
    return out;
#else
    return mp_const_empty_bytes;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_coredump_read_obj, 0, 2, hal_py_coredump_read);

static mp_obj_t hal_py_coredump_erase(void) {
#if defined(PYLOTOS_HAS_COREDUMP)
    return mp_obj_new_bool(esp_core_dump_image_erase() == ESP_OK);
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_coredump_erase_obj, hal_py_coredump_erase);

/* --- Power Management (`esp_pm` DFS + Tickless Idle + Light/Deep Sleep) --- */

static int hal_pm_default_max_mhz(void) {
#if CONFIG_IDF_TARGET_ESP32C3 || CONFIG_IDF_TARGET_ESP32C6
    return 160;
#else
    return 240;
#endif
}

static void hal_pm_fill_dict(mp_obj_t d, bool enabled, int max_mhz, int min_mhz, bool ls) {
    hal_dict_put_cstr(d, "enabled", mp_obj_new_bool(enabled));
    hal_dict_put_cstr(d, "max_mhz", mp_obj_new_int(max_mhz));
    hal_dict_put_cstr(d, "min_mhz", mp_obj_new_int(min_mhz));
    hal_dict_put_cstr(d, "light_sleep", mp_obj_new_bool(ls));
}

static mp_obj_t hal_py_pm_configure(size_t n_args, const mp_obj_t *args) {
    /* args: ([max_mhz[, min_mhz[, light_sleep]]]) -> dict */
    mp_obj_t d = mp_obj_new_dict(4);
    int def_mhz = hal_pm_default_max_mhz();
#if defined(PYLOTOS_HAS_PM)
    esp_pm_config_t pm_cfg;
    memset(&pm_cfg, 0, sizeof(pm_cfg));
    if (n_args >= 1) {
        int max_mhz = (args[0] != mp_const_none) ? mp_obj_get_int(args[0]) : 0;
        int min_mhz = (n_args >= 2 && args[1] != mp_const_none) ? mp_obj_get_int(args[1]) : 0;
        bool ls = (n_args >= 3) ? mp_obj_is_true(args[2]) : false;
        if (max_mhz <= 0) {
            max_mhz = def_mhz;
        }
        if (min_mhz <= 0) {
            min_mhz = 40;
        }
        if (min_mhz > max_mhz) {
            min_mhz = max_mhz;
        }
        pm_cfg.max_freq_mhz = max_mhz;
        pm_cfg.min_freq_mhz = min_mhz;
        pm_cfg.light_sleep_enable = ls;
        esp_err_t err = esp_pm_configure(&pm_cfg);
        if (err != ESP_OK) {
            mp_raise_OSError(err);
        }
    }
    if (esp_pm_get_configuration(&pm_cfg) != ESP_OK) {
        pm_cfg.max_freq_mhz = def_mhz;
        pm_cfg.min_freq_mhz = def_mhz;
        pm_cfg.light_sleep_enable = false;
    }
    hal_pm_fill_dict(d, true, pm_cfg.max_freq_mhz, pm_cfg.min_freq_mhz, pm_cfg.light_sleep_enable);
#else
    (void)n_args;
    (void)args;
    hal_pm_fill_dict(d, false, def_mhz, def_mhz, false);
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_pm_configure_obj, 0, 3, hal_py_pm_configure);

static mp_obj_t hal_py_pm_locks(size_t n_args, const mp_obj_t *args) {
    /* args: ([dump=False]) -> dict */
    bool dump = (n_args >= 1) ? mp_obj_is_true(args[0]) : false;
    mp_obj_t d = mp_obj_new_dict(6);
    int def_mhz = hal_pm_default_max_mhz();
#if defined(PYLOTOS_HAS_PM)
    esp_pm_config_t pm_cfg;
    memset(&pm_cfg, 0, sizeof(pm_cfg));
    bool configured = (esp_pm_get_configuration(&pm_cfg) == ESP_OK);
    if (dump) {
        (void)esp_pm_dump_locks(stdout);
    }
    hal_dict_put_cstr(d, "configured", mp_obj_new_bool(configured));
    hal_pm_fill_dict(d, true,
                     configured ? pm_cfg.max_freq_mhz : def_mhz,
                     configured ? pm_cfg.min_freq_mhz : def_mhz,
                     configured && pm_cfg.light_sleep_enable);
#else
    (void)dump;
    hal_dict_put_cstr(d, "configured", mp_const_false);
    hal_pm_fill_dict(d, false, def_mhz, def_mhz, false);
#endif
#if PYLOTOS_HAS_DISPLAY
    hal_dict_put_cstr(d, "display_sleeping", mp_obj_new_bool(s_display_sleeping));
#else
    hal_dict_put_cstr(d, "display_sleeping", mp_const_false);
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_pm_locks_obj, 0, 1, hal_py_pm_locks);

static mp_obj_t hal_py_light_sleep(mp_obj_t ms_obj) {
    mp_int_t ms = mp_obj_get_int(ms_obj);
    if (ms < 1) {
        mp_raise_ValueError(MP_ERROR_TEXT("ms must be >= 1"));
    }
    (void)esp_sleep_enable_timer_wakeup((uint64_t)ms * 1000ULL);
    (void)esp_light_sleep_start();
    return mp_obj_new_int((mp_int_t)esp_sleep_get_wakeup_cause());
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_light_sleep_obj, hal_py_light_sleep);

static mp_obj_t hal_py_deep_sleep(size_t n_args, const mp_obj_t *args) {
    mp_int_t ms = (n_args >= 1 && args[0] != mp_const_none) ? mp_obj_get_int(args[0]) : 0;
    if (ms > 0) {
        (void)esp_sleep_enable_timer_wakeup((uint64_t)ms * 1000ULL);
    }
    esp_deep_sleep_start();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_deep_sleep_obj, 0, 1, hal_py_deep_sleep);

static const mp_rom_map_elem_t hal_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),          MP_ROM_QSTR(MP_QSTR_hal) },
    { MP_ROM_QSTR(MP_QSTR_board_info),        MP_ROM_PTR(&hal_py_board_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_has_cap),           MP_ROM_PTR(&hal_py_has_cap_obj) },
    { MP_ROM_QSTR(MP_QSTR_describe),          MP_ROM_PTR(&hal_py_describe_obj) },
    { MP_ROM_QSTR(MP_QSTR_mem_info),          MP_ROM_PTR(&hal_py_mem_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_bus_info),          MP_ROM_PTR(&hal_py_bus_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_buf_hash),          MP_ROM_PTR(&hal_py_buf_hash_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_info),      MP_ROM_PTR(&hal_py_display_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_attach),    MP_ROM_PTR(&hal_py_display_attach_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_detach),    MP_ROM_PTR(&hal_py_display_detach_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_backlight), MP_ROM_PTR(&hal_py_display_backlight_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_sleep),     MP_ROM_PTR(&hal_py_display_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_fill),      MP_ROM_PTR(&hal_py_display_fill_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_blit),      MP_ROM_PTR(&hal_py_display_blit_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_stream),    MP_ROM_PTR(&hal_py_display_stream_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_emit_frame), MP_ROM_PTR(&hal_py_display_emit_frame_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_emit_snap), MP_ROM_PTR(&hal_py_display_emit_snap_obj) },
    { MP_ROM_QSTR(MP_QSTR_display_encode_rle), MP_ROM_PTR(&hal_py_display_encode_rle_obj) },
    { MP_ROM_QSTR(MP_QSTR_boot_splash),       MP_ROM_PTR(&hal_py_boot_splash_obj) },
    { MP_ROM_QSTR(MP_QSTR_boot_splash_progress), MP_ROM_PTR(&hal_py_boot_splash_progress_obj) },
    { MP_ROM_QSTR(MP_QSTR_power_status),      MP_ROM_PTR(&hal_py_power_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_power_off),         MP_ROM_PTR(&hal_py_power_off_obj) },
    { MP_ROM_QSTR(MP_QSTR_vibrate),           MP_ROM_PTR(&hal_py_power_vibrate_obj) },
    { MP_ROM_QSTR(MP_QSTR_power_vibrate),     MP_ROM_PTR(&hal_py_power_vibrate_obj) },
    { MP_ROM_QSTR(MP_QSTR_power_set_charge_ma), MP_ROM_PTR(&hal_py_power_set_charge_ma_obj) },
    { MP_ROM_QSTR(MP_QSTR_pm_configure),      MP_ROM_PTR(&hal_py_pm_configure_obj) },
    { MP_ROM_QSTR(MP_QSTR_pm_locks),          MP_ROM_PTR(&hal_py_pm_locks_obj) },
    { MP_ROM_QSTR(MP_QSTR_light_sleep),       MP_ROM_PTR(&hal_py_light_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_deep_sleep),        MP_ROM_PTR(&hal_py_deep_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_init),          MP_ROM_PTR(&hal_py_i2c_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_recover),       MP_ROM_PTR(&hal_py_i2c_recover_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_scan),          MP_ROM_PTR(&hal_py_i2c_scan_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_writeto),       MP_ROM_PTR(&hal_py_i2c_writeto_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_readfrom),      MP_ROM_PTR(&hal_py_i2c_readfrom_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_writeto_mem),   MP_ROM_PTR(&hal_py_i2c_writeto_mem_obj) },
    { MP_ROM_QSTR(MP_QSTR_i2c_readfrom_mem),  MP_ROM_PTR(&hal_py_i2c_readfrom_mem_obj) },
    { MP_ROM_QSTR(MP_QSTR_input_poll),        MP_ROM_PTR(&hal_py_input_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_input_matrix),      MP_ROM_PTR(&hal_py_input_matrix_obj) },
    { MP_ROM_QSTR(MP_QSTR_input_info),        MP_ROM_PTR(&hal_py_input_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_boot_btn_pressed),  MP_ROM_PTR(&hal_py_boot_btn_pressed_obj) },
    { MP_ROM_QSTR(MP_QSTR_beep),              MP_ROM_PTR(&hal_py_beep_obj) },
    { MP_ROM_QSTR(MP_QSTR_nvs_get_str),       MP_ROM_PTR(&hal_py_nvs_get_str_obj) },
    { MP_ROM_QSTR(MP_QSTR_nvs_set_str),       MP_ROM_PTR(&hal_py_nvs_set_str_obj) },
    { MP_ROM_QSTR(MP_QSTR_nvs_erase),         MP_ROM_PTR(&hal_py_nvs_erase_obj) },
    { MP_ROM_QSTR(MP_QSTR_sd_init),           MP_ROM_PTR(&hal_py_sd_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_sd_deinit),         MP_ROM_PTR(&hal_py_sd_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_sd_info),           MP_ROM_PTR(&hal_py_sd_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_sd_readblocks),     MP_ROM_PTR(&hal_py_sd_readblocks_obj) },
    { MP_ROM_QSTR(MP_QSTR_sd_writeblocks),    MP_ROM_PTR(&hal_py_sd_writeblocks_obj) },
    { MP_ROM_QSTR(MP_QSTR_mdns_start),        MP_ROM_PTR(&hal_py_mdns_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_mdns_stop),         MP_ROM_PTR(&hal_py_mdns_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_coredump_info),     MP_ROM_PTR(&hal_py_coredump_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_coredump_read),     MP_ROM_PTR(&hal_py_coredump_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_coredump_erase),    MP_ROM_PTR(&hal_py_coredump_erase_obj) },
    /* Phase 4 Wireless C HAL submodules & soft-reset cleanup */
    { MP_ROM_QSTR(MP_QSTR_net),               MP_ROM_PTR(&hal_submod_net) },
    { MP_ROM_QSTR(MP_QSTR_ble),               MP_ROM_PTR(&hal_submod_ble) },
    { MP_ROM_QSTR(MP_QSTR_espnow),            MP_ROM_PTR(&hal_submod_espnow) },
    { MP_ROM_QSTR(MP_QSTR_rf),                MP_ROM_PTR(&hal_submod_rf) },
    { MP_ROM_QSTR(MP_QSTR_nfc),               MP_ROM_PTR(&hal_submod_nfc) },
    { MP_ROM_QSTR(MP_QSTR_ir),                MP_ROM_PTR(&hal_submod_ir) },
    { MP_ROM_QSTR(MP_QSTR_gnss),              MP_ROM_PTR(&hal_submod_gnss) },
    { MP_ROM_QSTR(MP_QSTR_ieee802154),        MP_ROM_PTR(&hal_submod_ieee802154) },
    { MP_ROM_QSTR(MP_QSTR_wireless_reset_app_handles), MP_ROM_PTR(&hal_py_wireless_reset_app_handles_obj) },
    /* Phase 4 Core 0 DMA Full-Duplex I2S Audio */
    { MP_ROM_QSTR(MP_QSTR_audio_open),        MP_ROM_PTR(&hal_py_audio_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_audio_write),       MP_ROM_PTR(&hal_py_audio_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_audio_read_into),   MP_ROM_PTR(&hal_py_audio_read_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_audio_set_volume),  MP_ROM_PTR(&hal_py_audio_set_volume_obj) },
    { MP_ROM_QSTR(MP_QSTR_audio_close),       MP_ROM_PTR(&hal_py_audio_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_audio_info),        MP_ROM_PTR(&hal_py_audio_info_obj) },
    /* Phase 4 ULP-RISC-V / LP-Core Coprocessor */
    { MP_ROM_QSTR(MP_QSTR_ulp_info),          MP_ROM_PTR(&hal_py_ulp_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_ulp_load),          MP_ROM_PTR(&hal_py_ulp_load_obj) },
    { MP_ROM_QSTR(MP_QSTR_ulp_run),           MP_ROM_PTR(&hal_py_ulp_run_obj) },
    { MP_ROM_QSTR(MP_QSTR_ulp_stop),          MP_ROM_PTR(&hal_py_ulp_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_ulp_write_shared),  MP_ROM_PTR(&hal_py_ulp_write_shared_obj) },
    { MP_ROM_QSTR(MP_QSTR_ulp_read_shared),   MP_ROM_PTR(&hal_py_ulp_read_shared_obj) },
    /* Phase 4 Wired Network & Fieldbus C HAL submodules */
    { MP_ROM_QSTR(MP_QSTR_can),               MP_ROM_PTR(&hal_submod_can) },
    { MP_ROM_QSTR(MP_QSTR_rs485),             MP_ROM_PTR(&hal_submod_rs485) },
    { MP_ROM_QSTR(MP_QSTR_wired_reset_app_handles), MP_ROM_PTR(&hal_py_wired_reset_app_handles_obj) },
    /* Phase 4 USB OTG & Industrial CAN/TWAI (compat) */
    { MP_ROM_QSTR(MP_QSTR_usb_info),          MP_ROM_PTR(&hal_py_usb_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_can_init),          MP_ROM_PTR(&hal_py_can_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_can_deinit),        MP_ROM_PTR(&hal_py_can_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_can_send),          MP_ROM_PTR(&hal_py_can_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_can_recv_into),     MP_ROM_PTR(&hal_py_can_recv_into_obj) },
};
static MP_DEFINE_CONST_DICT(hal_module_globals, hal_module_globals_table);

const mp_obj_module_t mp_module_hal = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_hal, mp_module_hal);
