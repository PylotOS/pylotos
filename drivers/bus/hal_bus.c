/**
 * @file hal_bus.c
 * @brief Shared FreeRTOS-synchronized I2C (`driver/i2c_master.h`) and SPI bus manager.
 */

#include "hal_bus.h"

#include <string.h>
#include "driver/i2c_master.h"
#include "driver/spi_master.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

#define MAX_I2C_PORTS 2
#define MAX_SPI_HOSTS 3

typedef struct {
    bool initialized;
    i2c_master_bus_handle_t handle;
    SemaphoreHandle_t mutex;
    uint32_t freq_hz;
} i2c_slot_t;

typedef struct {
    bool initialized;
    SemaphoreHandle_t mutex;
} spi_slot_t;

static i2c_slot_t s_i2c[MAX_I2C_PORTS];
static spi_slot_t s_spi[MAX_SPI_HOSTS];

esp_err_t hal_i2c_bus_init(int port, int sda_gpio, int scl_gpio, uint32_t freq_hz) {
    if (port < 0 || port >= MAX_I2C_PORTS || sda_gpio < 0 || scl_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_i2c[port].initialized) {
        return ESP_OK;
    }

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
    s_i2c[port].freq_hz = (freq_hz > 0) ? freq_hz : 400000;
    s_i2c[port].initialized = true;
    return ESP_OK;
}

bool hal_i2c_bus_is_ready(int port) {
    return (port >= 0 && port < MAX_I2C_PORTS && s_i2c[port].initialized);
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

static esp_err_t i2c_with_temp_dev(int port, uint8_t addr, const uint8_t *tx, size_t tx_len,
                                   uint8_t *rx, size_t rx_len) {
    if (!hal_i2c_bus_is_ready(port)) {
        return ESP_ERR_INVALID_STATE;
    }
    xSemaphoreTake(s_i2c[port].mutex, portMAX_DELAY);

    i2c_device_config_t dev_cfg = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = addr,
        .scl_speed_hz = s_i2c[port].freq_hz,
    };
    i2c_master_dev_handle_t dev = NULL;
    esp_err_t err = i2c_master_bus_add_device(s_i2c[port].handle, &dev_cfg, &dev);
    if (err == ESP_OK) {
        if (tx != NULL && rx != NULL && rx_len > 0) {
            err = i2c_master_transmit_receive(dev, tx, tx_len, rx, rx_len, 40);
        } else if (tx != NULL && tx_len > 0) {
            err = i2c_master_transmit(dev, tx, tx_len, 40);
        } else if (rx != NULL && rx_len > 0) {
            err = i2c_master_receive(dev, rx, rx_len, 40);
        }
        (void)i2c_master_bus_rm_device(dev);
    }

    xSemaphoreGive(s_i2c[port].mutex);
    return err;
}

esp_err_t hal_i2c_write_reg8(int port, uint8_t addr, uint8_t reg, uint8_t value) {
    uint8_t payload[2] = { reg, value };
    return i2c_with_temp_dev(port, addr, payload, sizeof(payload), NULL, 0);
}

esp_err_t hal_i2c_read_regs(int port, uint8_t addr, uint8_t reg, uint8_t *out_buf, size_t len) {
    return i2c_with_temp_dev(port, addr, &reg, 1, out_buf, len);
}

int hal_i2c_read_reg8(int port, uint8_t addr, uint8_t reg) {
    uint8_t val = 0;
    if (hal_i2c_read_regs(port, addr, reg, &val, 1) != ESP_OK) {
        return -1;
    }
    return (int)val;
}

esp_err_t hal_spi_bus_init(int host_id, int sck_gpio, int mosi_gpio, int miso_gpio,
                           int max_transfer_bytes) {
    if (host_id < 0 || host_id >= MAX_SPI_HOSTS) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_spi[host_id].initialized) {
        return ESP_OK;
    }

    spi_bus_config_t bus_cfg = {
        .sclk_io_num = sck_gpio,
        .mosi_io_num = mosi_gpio,
        .miso_io_num = miso_gpio,
        .quadwp_io_num = -1,
        .quadhd_io_num = -1,
        .max_transfer_sz = (max_transfer_bytes > 0) ? max_transfer_bytes : (320 * 24 * 2),
    };

    esp_err_t err = spi_bus_initialize((spi_host_device_t)host_id, &bus_cfg, SPI_DMA_CH_AUTO);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return err;
    }

    s_spi[host_id].mutex = xSemaphoreCreateMutex();
    s_spi[host_id].initialized = true;
    return ESP_OK;
}

void hal_spi_bus_lock(int host_id) {
    if (host_id >= 0 && host_id < MAX_SPI_HOSTS && s_spi[host_id].mutex != NULL) {
        xSemaphoreTake(s_spi[host_id].mutex, portMAX_DELAY);
    }
}

void hal_spi_bus_unlock(int host_id) {
    if (host_id >= 0 && host_id < MAX_SPI_HOSTS && s_spi[host_id].mutex != NULL) {
        xSemaphoreGive(s_spi[host_id].mutex);
    }
}
