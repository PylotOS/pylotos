/**
 * @file hal_bus.c
 * @brief Shared FreeRTOS-synchronized I2C (`driver/i2c_master.h`) and SPI bus manager.
 *
 * Features:
 * - Zero-churn LRU cache of `i2c_master_dev_handle_t` handles per port (eliminating
 *   per-transaction `calloc`/`free` inside high-rate keyboard/touch/PMIC polling).
 * - Automatic 9-clock SCL + STOP stuck-SDA recovery prior to `i2c_new_master_bus`
 *   plus runtime `i2c_master_bus_reset` support.
 * - Pre-init SPI CS pull-high guard for shared LCD + microSD buses.
 */

#include "hal_bus.h"

#include <stdlib.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "driver/spi_master.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "soc/soc_caps.h"

#define MAX_I2C_PORTS   2
#define MAX_SPI_HOSTS   3
#define MAX_CACHED_DEVS 8
#define I2C_TIMEOUT_MS  50

#ifdef SOC_HP_I2C_NUM
#define HW_I2C_PORTS SOC_HP_I2C_NUM
#else
#define HW_I2C_PORTS 2
#endif

typedef struct {
    bool used;
    uint8_t addr;
    uint32_t last_seq;
    i2c_master_dev_handle_t dev;
} i2c_dev_entry_t;

typedef struct {
    bool initialized;
    int sda_gpio;
    int scl_gpio;
    uint32_t freq_hz;
    uint32_t tx_count;
    uint32_t err_count;
    uint32_t use_seq;
    uint16_t recover_count;
    i2c_master_bus_handle_t handle;
    SemaphoreHandle_t mutex;
    i2c_dev_entry_t devs[MAX_CACHED_DEVS];
} i2c_slot_t;

typedef struct {
    bool initialized;
    int sck_gpio;
    int mosi_gpio;
    int miso_gpio;
    int max_transfer_bytes;
    uint32_t lock_count;
    SemaphoreHandle_t mutex;
} spi_slot_t;

static i2c_slot_t s_i2c[MAX_I2C_PORTS];
static spi_slot_t s_spi[MAX_SPI_HOSTS];

/** If a slave holds SDA low across a warm reset, clock up to 9 SCL pulses + STOP. */
static bool i2c_unstick_gpio_lines(int sda_gpio, int scl_gpio) {
    if (sda_gpio < 0 || scl_gpio < 0) {
        return false;
    }
    gpio_set_direction((gpio_num_t)sda_gpio, GPIO_MODE_INPUT);
    gpio_pullup_en((gpio_num_t)sda_gpio);
    esp_rom_delay_us(5);
    if (gpio_get_level((gpio_num_t)sda_gpio) != 0) {
        return false;
    }

    gpio_set_level((gpio_num_t)sda_gpio, 1);
    gpio_set_level((gpio_num_t)scl_gpio, 1);
    gpio_set_direction((gpio_num_t)sda_gpio, GPIO_MODE_INPUT_OUTPUT_OD);
    gpio_set_direction((gpio_num_t)scl_gpio, GPIO_MODE_INPUT_OUTPUT_OD);
    gpio_pullup_en((gpio_num_t)sda_gpio);
    gpio_pullup_en((gpio_num_t)scl_gpio);
    esp_rom_delay_us(5);

    for (int i = 0; i < 9; ++i) {
        if (gpio_get_level((gpio_num_t)sda_gpio) != 0) {
            break;
        }
        gpio_set_level((gpio_num_t)scl_gpio, 0);
        esp_rom_delay_us(5);
        gpio_set_level((gpio_num_t)scl_gpio, 1);
        esp_rom_delay_us(5);
    }

    /* Emit I2C STOP condition (SDA LOW -> HIGH while SCL HIGH) */
    gpio_set_level((gpio_num_t)sda_gpio, 0);
    esp_rom_delay_us(5);
    gpio_set_level((gpio_num_t)scl_gpio, 1);
    esp_rom_delay_us(5);
    gpio_set_level((gpio_num_t)sda_gpio, 1);
    esp_rom_delay_us(5);

    gpio_reset_pin((gpio_num_t)sda_gpio);
    gpio_reset_pin((gpio_num_t)scl_gpio);
    return true;
}

esp_err_t hal_i2c_bus_init(int port, int sda_gpio, int scl_gpio, uint32_t freq_hz) {
    if (port < 0 || port >= MAX_I2C_PORTS || port >= HW_I2C_PORTS ||
        sda_gpio < 0 || scl_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_i2c[port].initialized) {
        return ESP_OK;
    }

    bool unstuck = i2c_unstick_gpio_lines(sda_gpio, scl_gpio);

    i2c_master_bus_config_t bus_cfg = {
        .i2c_port = (i2c_port_num_t)port,
        .sda_io_num = (gpio_num_t)sda_gpio,
        .scl_io_num = (gpio_num_t)scl_gpio,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };

    esp_err_t err = i2c_new_master_bus(&bus_cfg, &s_i2c[port].handle);
    if (err != ESP_OK) {
        return err;
    }

    s_i2c[port].mutex = xSemaphoreCreateMutex();
    s_i2c[port].sda_gpio = sda_gpio;
    s_i2c[port].scl_gpio = scl_gpio;
    s_i2c[port].freq_hz = (freq_hz > 0) ? freq_hz : 400000;
    s_i2c[port].tx_count = 0;
    s_i2c[port].err_count = 0;
    s_i2c[port].use_seq = 0;
    s_i2c[port].recover_count = unstuck ? 1 : 0;
    memset(s_i2c[port].devs, 0, sizeof(s_i2c[port].devs));
    s_i2c[port].initialized = true;
    return ESP_OK;
}

bool hal_i2c_bus_is_ready(int port) {
    return (port >= 0 && port < MAX_I2C_PORTS && s_i2c[port].initialized);
}

bool hal_i2c_bus_get_info(int port, hal_i2c_bus_info_t *out_info) {
    if (port < 0 || port >= MAX_I2C_PORTS || out_info == NULL) {
        return false;
    }
    const i2c_slot_t *s = &s_i2c[port];
    uint8_t cached = 0;
    for (size_t i = 0; i < MAX_CACHED_DEVS; ++i) {
        if (s->devs[i].used) {
            ++cached;
        }
    }
    out_info->initialized = s->initialized;
    out_info->sda_gpio = s->initialized ? s->sda_gpio : -1;
    out_info->scl_gpio = s->initialized ? s->scl_gpio : -1;
    out_info->freq_hz = s->freq_hz;
    out_info->tx_count = s->tx_count;
    out_info->err_count = s->err_count;
    out_info->recover_count = s->recover_count;
    out_info->cached_devs = cached;
    return true;
}

esp_err_t hal_i2c_bus_recover(int port) {
    if (!hal_i2c_bus_is_ready(port)) {
        return ESP_ERR_INVALID_STATE;
    }
    xSemaphoreTake(s_i2c[port].mutex, portMAX_DELAY);
    esp_err_t err = i2c_master_bus_reset(s_i2c[port].handle);
    s_i2c[port].recover_count++;
    xSemaphoreGive(s_i2c[port].mutex);
    return err;
}

/** Look up or register a persistent `i2c_master_dev_handle_t` (caller holds `s->mutex`). */
static esp_err_t get_or_add_dev_locked(i2c_slot_t *s, uint8_t addr,
                                       i2c_master_dev_handle_t *out_dev) {
    int free_idx = -1;
    int lru_idx = 0;
    uint32_t lru_seq = UINT32_MAX;

    for (int i = 0; i < MAX_CACHED_DEVS; ++i) {
        if (s->devs[i].used) {
            if (s->devs[i].addr == addr) {
                s->devs[i].last_seq = ++s->use_seq;
                *out_dev = s->devs[i].dev;
                return ESP_OK;
            }
            if (s->devs[i].last_seq < lru_seq) {
                lru_seq = s->devs[i].last_seq;
                lru_idx = i;
            }
        } else if (free_idx < 0) {
            free_idx = i;
        }
    }

    int slot_idx = (free_idx >= 0) ? free_idx : lru_idx;
    if (s->devs[slot_idx].used && s->devs[slot_idx].dev != NULL) {
        (void)i2c_master_bus_rm_device(s->devs[slot_idx].dev);
        s->devs[slot_idx].used = false;
        s->devs[slot_idx].dev = NULL;
    }

    i2c_device_config_t dev_cfg = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = addr,
        .scl_speed_hz = s->freq_hz,
    };
    i2c_master_dev_handle_t dev = NULL;
    esp_err_t err = i2c_master_bus_add_device(s->handle, &dev_cfg, &dev);
    if (err != ESP_OK) {
        return err;
    }

    s->devs[slot_idx].used = true;
    s->devs[slot_idx].addr = addr;
    s->devs[slot_idx].last_seq = ++s->use_seq;
    s->devs[slot_idx].dev = dev;
    *out_dev = dev;
    return ESP_OK;
}

static esp_err_t i2c_xfer(int port, uint8_t addr, const uint8_t *tx, size_t tx_len,
                          uint8_t *rx, size_t rx_len) {
    if (!hal_i2c_bus_is_ready(port)) {
        return ESP_ERR_INVALID_STATE;
    }
    i2c_slot_t *s = &s_i2c[port];
    xSemaphoreTake(s->mutex, portMAX_DELAY);

    i2c_master_dev_handle_t dev = NULL;
    esp_err_t err = get_or_add_dev_locked(s, addr, &dev);
    if (err == ESP_OK) {
        if (tx != NULL && tx_len > 0 && rx != NULL && rx_len > 0) {
            err = i2c_master_transmit_receive(dev, tx, tx_len, rx, rx_len, I2C_TIMEOUT_MS);
        } else if (tx != NULL && tx_len > 0) {
            err = i2c_master_transmit(dev, tx, tx_len, I2C_TIMEOUT_MS);
        } else if (rx != NULL && rx_len > 0) {
            err = i2c_master_receive(dev, rx, rx_len, I2C_TIMEOUT_MS);
        } else {
            err = i2c_master_probe(s->handle, addr, 15);
        }
    }

    if (err == ESP_OK) {
        s->tx_count++;
    } else {
        s->err_count++;
    }

    xSemaphoreGive(s->mutex);
    return err;
}

esp_err_t hal_i2c_probe(int port, uint8_t addr) {
    if (!hal_i2c_bus_is_ready(port)) {
        return ESP_ERR_INVALID_STATE;
    }
    xSemaphoreTake(s_i2c[port].mutex, portMAX_DELAY);
    esp_err_t err = i2c_master_probe(s_i2c[port].handle, addr, 15);
    xSemaphoreGive(s_i2c[port].mutex);
    return err;
}

size_t hal_i2c_scan(int port, uint8_t *out_addrs, size_t max_addrs) {
    if (!hal_i2c_bus_is_ready(port) || out_addrs == NULL || max_addrs == 0) {
        return 0;
    }
    size_t count = 0;
    xSemaphoreTake(s_i2c[port].mutex, portMAX_DELAY);
    for (uint8_t addr = 0x08; addr <= 0x77 && count < max_addrs; ++addr) {
        if (i2c_master_probe(s_i2c[port].handle, addr, 12) == ESP_OK) {
            out_addrs[count++] = addr;
        }
    }
    xSemaphoreGive(s_i2c[port].mutex);
    return count;
}

esp_err_t hal_i2c_writeto(int port, uint8_t addr, const uint8_t *data, size_t len) {
    if (len > 0 && data == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    return i2c_xfer(port, addr, data, len, NULL, 0);
}

esp_err_t hal_i2c_readfrom(int port, uint8_t addr, uint8_t *out_buf, size_t len) {
    if (len == 0 || out_buf == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    return i2c_xfer(port, addr, NULL, 0, out_buf, len);
}

esp_err_t hal_i2c_write_mem(int port, uint8_t addr, uint16_t reg, uint8_t reg_bits,
                            const uint8_t *data, size_t len) {
    if ((reg_bits != 8 && reg_bits != 16) || (len > 0 && data == NULL)) {
        return ESP_ERR_INVALID_ARG;
    }
    size_t hdr_len = (reg_bits == 16) ? 2u : 1u;
    uint8_t stack_buf[66];
    uint8_t *buf = stack_buf;
    if (hdr_len + len > sizeof(stack_buf)) {
        buf = (uint8_t *)malloc(hdr_len + len);
        if (buf == NULL) {
            return ESP_ERR_NO_MEM;
        }
    }
    if (reg_bits == 16) {
        buf[0] = (uint8_t)((reg >> 8) & 0xFFu);
        buf[1] = (uint8_t)(reg & 0xFFu);
    } else {
        buf[0] = (uint8_t)(reg & 0xFFu);
    }
    if (len > 0) {
        memcpy(buf + hdr_len, data, len);
    }
    esp_err_t err = i2c_xfer(port, addr, buf, hdr_len + len, NULL, 0);
    if (buf != stack_buf) {
        free(buf);
    }
    return err;
}

esp_err_t hal_i2c_read_mem(int port, uint8_t addr, uint16_t reg, uint8_t reg_bits,
                           uint8_t *out_buf, size_t len) {
    if ((reg_bits != 8 && reg_bits != 16) || len == 0 || out_buf == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    uint8_t hdr[2];
    size_t hdr_len = 1u;
    if (reg_bits == 16) {
        hdr[0] = (uint8_t)((reg >> 8) & 0xFFu);
        hdr[1] = (uint8_t)(reg & 0xFFu);
        hdr_len = 2u;
    } else {
        hdr[0] = (uint8_t)(reg & 0xFFu);
    }
    return i2c_xfer(port, addr, hdr, hdr_len, out_buf, len);
}

esp_err_t hal_i2c_write_reg8(int port, uint8_t addr, uint8_t reg, uint8_t value) {
    return hal_i2c_write_mem(port, addr, reg, 8, &value, 1);
}

esp_err_t hal_i2c_read_regs(int port, uint8_t addr, uint8_t reg, uint8_t *out_buf, size_t len) {
    return hal_i2c_read_mem(port, addr, reg, 8, out_buf, len);
}

int hal_i2c_read_reg8(int port, uint8_t addr, uint8_t reg) {
    uint8_t val = 0;
    if (hal_i2c_read_regs(port, addr, reg, &val, 1) != ESP_OK) {
        return -1;
    }
    return (int)val;
}

void hal_spi_preinit_cs(int cs_gpio) {
    if (cs_gpio < 0) {
        return;
    }
    gpio_reset_pin((gpio_num_t)cs_gpio);
    gpio_set_level((gpio_num_t)cs_gpio, 1);
    gpio_set_direction((gpio_num_t)cs_gpio, GPIO_MODE_OUTPUT);
    gpio_pullup_en((gpio_num_t)cs_gpio);
}

esp_err_t hal_spi_bus_init(int host_id, int sck_gpio, int mosi_gpio, int miso_gpio,
                           int max_transfer_bytes) {
    if (host_id < 0 || host_id >= MAX_SPI_HOSTS) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_spi[host_id].initialized) {
        return ESP_OK;
    }

    int max_sz = (max_transfer_bytes > 0) ? max_transfer_bytes : (320 * 24 * 2);
    spi_bus_config_t bus_cfg = {
        .sclk_io_num = sck_gpio,
        .mosi_io_num = mosi_gpio,
        .miso_io_num = miso_gpio,
        .quadwp_io_num = -1,
        .quadhd_io_num = -1,
        .max_transfer_sz = max_sz,
    };

    esp_err_t err = spi_bus_initialize((spi_host_device_t)host_id, &bus_cfg, SPI_DMA_CH_AUTO);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return err;
    }

    s_spi[host_id].mutex = xSemaphoreCreateMutex();
    s_spi[host_id].sck_gpio = sck_gpio;
    s_spi[host_id].mosi_gpio = mosi_gpio;
    s_spi[host_id].miso_gpio = miso_gpio;
    s_spi[host_id].max_transfer_bytes = max_sz;
    s_spi[host_id].lock_count = 0;
    s_spi[host_id].initialized = true;
    return ESP_OK;
}

void hal_spi_bus_lock(int host_id) {
    if (host_id >= 0 && host_id < MAX_SPI_HOSTS && s_spi[host_id].mutex != NULL) {
        xSemaphoreTake(s_spi[host_id].mutex, portMAX_DELAY);
        s_spi[host_id].lock_count++;
    }
}

bool hal_spi_bus_try_lock(int host_id, uint32_t timeout_ms) {
    if (host_id < 0 || host_id >= MAX_SPI_HOSTS || s_spi[host_id].mutex == NULL) {
        return false;
    }
    if (xSemaphoreTake(s_spi[host_id].mutex, pdMS_TO_TICKS(timeout_ms)) == pdTRUE) {
        s_spi[host_id].lock_count++;
        return true;
    }
    return false;
}

void hal_spi_bus_unlock(int host_id) {
    if (host_id >= 0 && host_id < MAX_SPI_HOSTS && s_spi[host_id].mutex != NULL) {
        xSemaphoreGive(s_spi[host_id].mutex);
    }
}

bool hal_spi_bus_get_info(int host_id, hal_spi_bus_info_t *out_info) {
    if (host_id < 0 || host_id >= MAX_SPI_HOSTS || out_info == NULL) {
        return false;
    }
    const spi_slot_t *s = &s_spi[host_id];
    out_info->initialized = s->initialized;
    out_info->sck_gpio = s->initialized ? s->sck_gpio : -1;
    out_info->mosi_gpio = s->initialized ? s->mosi_gpio : -1;
    out_info->miso_gpio = s->initialized ? s->miso_gpio : -1;
    out_info->max_transfer_bytes = s->max_transfer_bytes;
    out_info->lock_count = s->lock_count;
    return true;
}
