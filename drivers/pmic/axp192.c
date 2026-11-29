/**
 * @file axp192.c
 * @brief X-Powers `AXP192` PMIC driver (`0x34`) for M5Stack Core2 v1.0.
 *
 * Implements the full @ref hal_pmic_ops_t vtable:
 * - Strict IC Type verification (`(reg[0x03] & 0xCF) == 0x03`).
 * - Rail bring-up (`DC-DC1`, `LDO2` LCD/SD 3.3V, `DC-DC3` backlight, `EXTEN` 5V Grove).
 * - `AXP GPIO2` NMOS open-drain `SPK_EN` un-mute for the `NS4168` speaker amplifier.
 * - `AXP GPIO4` hardware `LCD_RST` control (`set_lcd_reset`).
 * - `LDO3` haptic vibration motor control (`set_vibration`, strictly OFF at boot).
 * - Full VBAT, VBUS, charge/discharge current (`mA`), and die temperature telemetry.
 */

#include "hal_power_cfg.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"

static hal_power_cfg_t s_axp192_cfg;

bool hal_axp192_probe(int i2c_port, uint8_t addr) {
    if (!hal_i2c_bus_is_ready(i2c_port) || addr == 0) {
        return false;
    }
    int id = hal_i2c_read_reg8(i2c_port, addr, 0x03);
    return (id >= 0) && ((id & 0xCF) == 0x03);
}

static esp_err_t axp192_set_lcd_reset(bool active) {
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    int reg95 = hal_i2c_read_reg8(port, addr, 0x95);
    if (reg95 >= 0) {
        (void)hal_i2c_write_reg8(port, addr, 0x95, (uint8_t)((reg95 & 0x72u) | 0x84u));
    }
    int reg96 = hal_i2c_read_reg8(port, addr, 0x96);
    if (reg96 < 0) {
        return ESP_FAIL;
    }
    uint8_t next = active ? (uint8_t)(reg96 & ~0x02u) : (uint8_t)(reg96 | 0x02u);
    return hal_i2c_write_reg8(port, addr, 0x96, next);
}

static esp_err_t axp192_set_lcd_power(bool on) {
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    int r12 = hal_i2c_read_reg8(port, addr, 0x12);
    if (r12 < 0) {
        return ESP_FAIL;
    }
    /* Bit 2 controls LDO2 (Periph / LCD VDD 3.3V) */
    uint8_t next = on ? (uint8_t)(r12 | 0x04u) : (uint8_t)(r12 & ~0x04u);
    return hal_i2c_write_reg8(port, addr, 0x12, next);
}

static esp_err_t axp192_set_backlight(uint8_t pct) {
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    if (pct > 100) {
        pct = 100;
    }
    int r12 = hal_i2c_read_reg8(port, addr, 0x12);
    if (r12 < 0) {
        return ESP_FAIL;
    }
    if (pct == 0) {
        return hal_i2c_write_reg8(port, addr, 0x12, (uint8_t)(r12 & ~0x02u));
    }
    uint16_t mv = (uint16_t)(2500u + ((uint32_t)pct * 800u) / 100u);
    (void)hal_i2c_write_reg8(port, addr, 0x27, (uint8_t)((mv - 700u) / 25u));
    return hal_i2c_write_reg8(port, addr, 0x12, (uint8_t)(r12 | 0x02u));
}

static esp_err_t axp192_set_vibration(uint8_t pct) {
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    if (pct > 100) {
        pct = 100;
    }
    int r12 = hal_i2c_read_reg8(port, addr, 0x12);
    if (r12 < 0) {
        return ESP_FAIL;
    }
    if (pct == 0) {
        return hal_i2c_write_reg8(port, addr, 0x12, (uint8_t)(r12 & ~0x08u));
    }
    /* LDO3 low nibble in reg 0x28: 1.8V..3.0V (100mV/step from 1.8V -> nibble 0..12) */
    uint8_t nib = (uint8_t)(((uint32_t)pct * 12u) / 100u);
    int r28 = hal_i2c_read_reg8(port, addr, 0x28);
    if (r28 < 0) {
        r28 = 0xF0;
    }
    (void)hal_i2c_write_reg8(port, addr, 0x28, (uint8_t)((r28 & 0xF0u) | (nib & 0x0Fu)));
    return hal_i2c_write_reg8(port, addr, 0x12, (uint8_t)(r12 | 0x08u));
}

static esp_err_t axp192_init(void) {
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;

    /* Voff = 3.0V */
    (void)hal_i2c_write_reg8(port, addr, 0x31, 0x04);
    /* LDO2 (LCD/SD VDD) = 3.3V, LDO3 (Vibration) = 2.0V pre-set */
    (void)hal_i2c_write_reg8(port, addr, 0x28, 0xF2);
    /* DC-DC3 (Backlight) = 2.8V (~80%) */
    (void)hal_i2c_write_reg8(port, addr, 0x27, (uint8_t)((2800 - 700) / 25));

    /* Enable EXTEN (5V Grove), LDO2, DC-DC3, DC-DC1; keep LDO3 (Vib bit 3) OFF */
    int reg12 = hal_i2c_read_reg8(port, addr, 0x12);
    if (reg12 < 0) {
        reg12 = 0x00;
    }
    (void)hal_i2c_write_reg8(port, addr, 0x12, (uint8_t)((reg12 | 0x47u) & ~0x08u));

    /* Enable VBAT, VBUS, charge/discharge current, and internal die temp ADCs */
    (void)hal_i2c_write_reg8(port, addr, 0x82, 0xFF);
    int reg83 = hal_i2c_read_reg8(port, addr, 0x83);
    if (reg83 >= 0) {
        (void)hal_i2c_write_reg8(port, addr, 0x83, (uint8_t)(reg83 | 0x80u));
    }

    /* Enable NS4168 speaker amp via AXP GPIO2 (NMOS open-drain output released HIGH) */
    (void)hal_i2c_write_reg8(port, addr, 0x93, 0x00);
    int reg94 = hal_i2c_read_reg8(port, addr, 0x94);
    if (reg94 >= 0) {
        (void)hal_i2c_write_reg8(port, addr, 0x94, (uint8_t)(reg94 | 0x04u));
    }

    /* Hardware-reset ILI9342C display via AXP GPIO4 */
    (void)axp192_set_lcd_reset(true);
    vTaskDelay(pdMS_TO_TICKS(15));
    (void)axp192_set_lcd_reset(false);
    vTaskDelay(pdMS_TO_TICKS(20));
    return ESP_OK;
}

static esp_err_t axp192_get_battery_mv(uint16_t *mv) {
    if (mv == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    int r01 = hal_i2c_read_reg8(port, addr, 0x01);
    if (r01 < 0 || (r01 & 0x20) == 0) {
        *mv = 0;
        return ESP_ERR_NOT_FOUND;
    }
    uint8_t buf[2] = { 0 };
    if (hal_i2c_read_regs(port, addr, 0x78, buf, 2) != ESP_OK) {
        return ESP_FAIL;
    }
    uint16_t raw = (uint16_t)(((uint16_t)buf[0] << 4) | (buf[1] & 0x0Fu));
    *mv = (uint16_t)((raw * 11u) / 10u);
    return ESP_OK;
}

static esp_err_t axp192_get_battery_pct(uint8_t *pct) {
    if (pct == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    uint16_t mv = 0;
    esp_err_t err = axp192_get_battery_mv(&mv);
    if (err != ESP_OK) {
        *pct = 0;
        return err;
    }
    *pct = hal_pmic_lipo_mv_to_pct(mv);
    return ESP_OK;
}

static esp_err_t axp192_is_charging(bool *charging) {
    if (charging == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    int r01 = hal_i2c_read_reg8(s_axp192_cfg.i2c_port, s_axp192_cfg.pmic_i2c_addr, 0x01);
    *charging = (r01 >= 0) && ((r01 & 0x40) != 0);
    return ESP_OK;
}

static esp_err_t axp192_get_telemetry(hal_power_telemetry_t *out) {
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;

    int r00 = hal_i2c_read_reg8(port, addr, 0x00);
    int r01 = hal_i2c_read_reg8(port, addr, 0x01);
    if (r00 < 0 || r01 < 0) {
        return ESP_FAIL;
    }

    out->vbus_present = (r00 & 0x20) != 0;
    out->battery_present = (r01 & 0x20) != 0;
    out->charging = (r01 & 0x40) != 0;
    out->battery_mv = 0;
    out->battery_pct = 0;
    out->vbus_mv = 0;
    out->current_ma = 0;
    out->temp_c_x10 = HAL_PMIC_TEMP_UNAVAILABLE;

    uint8_t b[2];
    if (out->battery_present && hal_i2c_read_regs(port, addr, 0x78, b, 2) == ESP_OK) {
        uint16_t raw = (uint16_t)(((uint16_t)b[0] << 4) | (b[1] & 0x0Fu));
        out->battery_mv = (uint16_t)((raw * 11u) / 10u);
        out->battery_pct = hal_pmic_lipo_mv_to_pct(out->battery_mv);
    }
    if (out->vbus_present && hal_i2c_read_regs(port, addr, 0x5A, b, 2) == ESP_OK) {
        uint16_t raw = (uint16_t)(((uint16_t)b[0] << 4) | (b[1] & 0x0Fu));
        out->vbus_mv = (uint16_t)((raw * 17u) / 10u);
    }
    uint8_t cur_buf[4];
    if (hal_i2c_read_regs(port, addr, 0x7A, cur_buf, 4) == ESP_OK) {
        int16_t ichg = (int16_t)((((uint16_t)cur_buf[0] << 5) | (cur_buf[1] & 0x1Fu)) / 2u);
        int16_t idis = (int16_t)((((uint16_t)cur_buf[2] << 5) | (cur_buf[3] & 0x1Fu)) / 2u);
        out->current_ma = (int16_t)(ichg - idis);
    }
    if (hal_i2c_read_regs(port, addr, 0x5E, b, 2) == ESP_OK) {
        uint16_t raw = (uint16_t)(((uint16_t)b[0] << 4) | (b[1] & 0x0Fu));
        if (raw > 0) {
            out->temp_c_x10 = (int16_t)((int32_t)raw - 1447);
        }
    }
    return ESP_OK;
}

static esp_err_t axp192_set_charge_ma(uint16_t ma) {
    static const uint16_t s_table[16] = {
        100, 190, 280, 360, 450, 550, 630, 700,
        780, 880, 960, 1000, 1080, 1160, 1240, 1320
    };
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    int r33 = hal_i2c_read_reg8(port, addr, 0x33);
    if (r33 < 0) {
        return ESP_FAIL;
    }
    if (ma == 0) {
        return hal_i2c_write_reg8(port, addr, 0x33, (uint8_t)(r33 & ~0x80u));
    }
    uint8_t idx = 0;
    for (uint8_t i = 0; i < 16; ++i) {
        if (ma >= s_table[i]) {
            idx = i;
        }
    }
    return hal_i2c_write_reg8(port, addr, 0x33, (uint8_t)((r33 & 0x70u) | 0x80u | idx));
}

static esp_err_t axp192_power_off(void) {
    int port = s_axp192_cfg.i2c_port;
    uint8_t addr = s_axp192_cfg.pmic_i2c_addr;
    int r32 = hal_i2c_read_reg8(port, addr, 0x32);
    if (r32 < 0) {
        return ESP_FAIL;
    }
    return hal_i2c_write_reg8(port, addr, 0x32, (uint8_t)(r32 | 0x80u));
}

static const hal_pmic_ops_t s_axp192_ops = {
    .name = "AXP192",
    .init = axp192_init,
    .set_lcd_power = axp192_set_lcd_power,
    .set_backlight = axp192_set_backlight,
    .set_lcd_reset = axp192_set_lcd_reset,
    .set_vibration = axp192_set_vibration,
    .get_battery_mv = axp192_get_battery_mv,
    .get_battery_pct = axp192_get_battery_pct,
    .is_charging = axp192_is_charging,
    .power_off = axp192_power_off,
    .get_telemetry = axp192_get_telemetry,
    .set_charge_ma = axp192_set_charge_ma,
};

const hal_pmic_ops_t *hal_axp192_bind(const hal_power_cfg_t *cfg) {
    if (cfg == NULL) {
        return NULL;
    }
    s_axp192_cfg = *cfg;
    return &s_axp192_ops;
}
