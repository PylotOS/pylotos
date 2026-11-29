/**
 * @file axp2101.c
 * @brief X-Powers `AXP2101` PMIC driver (`0x34`) for M5Stack Core2 v1.1 & CoreS3.
 *
 * Separates the board-specific LDO maps cleanly:
 * - **Core2 v1.1 (`HAL_AXP_VAR_CORE2`)**:
 *   `ALDO2` = LCD/Touch reset, `ALDO3` = NS4168 speaker enable, `ALDO4` = TF/LCD 3.3V,
 *   `BLDO1` = LCD backlight (`2500..3300 mV`), `DLDO1` = vibration motor (OFF at boot!),
 *   plus optional `INA3221` (`0x40`) shunt-current telemetry.
 * - **CoreS3 (`HAL_AXP_VAR_CORES3`)**:
 *   `ALDO1` = `1.8V` (`0x0D`), `ALDO2..4` = `3.3V`, `BLDO1` = `2.8V`,
 *   `DLDO1` = LCD backlight (`2500..3300 mV`), plus `AW9523B` (`0x58`) I/O expander.
 */

#include "hal_power_cfg.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"

static hal_power_cfg_t s_axp2101_cfg;

bool hal_axp2101_probe(int i2c_port, uint8_t addr) {
    if (!hal_i2c_bus_is_ready(i2c_port) || addr == 0) {
        return false;
    }
    int id = hal_i2c_read_reg8(i2c_port, addr, 0x03);
    return (id >= 0) && ((id & 0xCF) == 0x4A);
}

static esp_err_t axp2101_set_lcd_reset(bool active) {
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;

    /* CoreS3 routes LCD_RST through AW9523B (`0x58`) P1_5 */
    if (s_axp2101_cfg.axp_variant == HAL_AXP_VAR_CORES3 && s_axp2101_cfg.ioexp_i2c_addr != 0) {
        uint8_t io = s_axp2101_cfg.ioexp_i2c_addr;
        int p1 = hal_i2c_read_reg8(port, io, 0x03);
        if (p1 < 0) {
            return ESP_FAIL;
        }
        uint8_t next = active ? (uint8_t)(p1 & ~0x20u) : (uint8_t)(p1 | 0x20u);
        return hal_i2c_write_reg8(port, io, 0x03, next);
    }

    /* Core2 v1.1 routes LCD/Touch reset via ALDO2 (bit 1 of reg 0x90) */
    int ldo0 = hal_i2c_read_reg8(port, addr, 0x90);
    if (ldo0 < 0) {
        return ESP_FAIL;
    }
    uint8_t next = active ? (uint8_t)(ldo0 & ~0x02u) : (uint8_t)(ldo0 | 0x02u);
    return hal_i2c_write_reg8(port, addr, 0x90, next);
}

static esp_err_t axp2101_set_lcd_power(bool on) {
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;
    int ldo0 = hal_i2c_read_reg8(port, addr, 0x90);
    if (ldo0 < 0) {
        return ESP_FAIL;
    }
    /* ALDO4 (bit 3 of 0x90) powers LCD/TF/Touch 3.3V */
    uint8_t next = on ? (uint8_t)(ldo0 | 0x08u) : (uint8_t)(ldo0 & ~0x08u);
    return hal_i2c_write_reg8(port, addr, 0x90, next);
}

static esp_err_t axp2101_set_backlight(uint8_t pct) {
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;
    if (pct > 100) {
        pct = 100;
    }
    /* 2500..3300 mV -> reg code 20..28 (500 mV + code * 100 mV) */
    uint8_t code = (uint8_t)(20u + ((uint32_t)pct * 8u) / 100u);

    if (s_axp2101_cfg.axp_variant == HAL_AXP_VAR_CORES3) {
        /* CoreS3 backlight is wired to DLDO1 (reg 0x99, enable bit 0 of 0x91) */
        int ldo1 = hal_i2c_read_reg8(port, addr, 0x91);
        if (ldo1 < 0) {
            return ESP_FAIL;
        }
        if (pct == 0) {
            return hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 & ~0x01u));
        }
        (void)hal_i2c_write_reg8(port, addr, 0x99, code);
        return hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 | 0x01u));
    }

    /* Core2 v1.1 backlight is wired to BLDO1 (reg 0x96, enable bit 4 of 0x90) */
    int ldo0 = hal_i2c_read_reg8(port, addr, 0x90);
    if (ldo0 < 0) {
        return ESP_FAIL;
    }
    if (pct == 0) {
        return hal_i2c_write_reg8(port, addr, 0x90, (uint8_t)(ldo0 & ~0x10u));
    }
    (void)hal_i2c_write_reg8(port, addr, 0x96, code);
    return hal_i2c_write_reg8(port, addr, 0x90, (uint8_t)(ldo0 | 0x10u));
}

static esp_err_t axp2101_set_vibration(uint8_t pct) {
    if (s_axp2101_cfg.axp_variant != HAL_AXP_VAR_CORE2) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;
    if (pct > 100) {
        pct = 100;
    }
    int ldo1 = hal_i2c_read_reg8(port, addr, 0x91);
    if (ldo1 < 0) {
        return ESP_FAIL;
    }
    if (pct == 0) {
        return hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 & ~0x01u));
    }
    /* Core2 v1.1 vibration motor on DLDO1 (reg 0x99): 1200..3300 mV -> code 7..28 */
    uint8_t code = (uint8_t)(7u + ((uint32_t)pct * 21u) / 100u);
    (void)hal_i2c_write_reg8(port, addr, 0x99, code);
    return hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 | 0x01u));
}

static esp_err_t axp2101_init(void) {
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;

    /* Enable VBAT, VBUS, VSYS, and internal die temperature ADCs */
    (void)hal_i2c_write_reg8(port, addr, 0x30, 0x1D);

    if (s_axp2101_cfg.axp_variant == HAL_AXP_VAR_CORES3) {
        /* CoreS3: ALDO1=1.8V (0x0D), ALDO2..4=3.3V (0x1C), BLDO1=2.8V (0x17), DLDO1=2.8V (BL) */
        (void)hal_i2c_write_reg8(port, addr, 0x92, 0x0D);
        (void)hal_i2c_write_reg8(port, addr, 0x93, 0x1C);
        (void)hal_i2c_write_reg8(port, addr, 0x94, 0x1C);
        (void)hal_i2c_write_reg8(port, addr, 0x95, 0x1C);
        (void)hal_i2c_write_reg8(port, addr, 0x96, 0x17);
        (void)hal_i2c_write_reg8(port, addr, 0x99, 0x17);

        int ldo0 = hal_i2c_read_reg8(port, addr, 0x90);
        if (ldo0 < 0) {
            ldo0 = 0;
        }
        (void)hal_i2c_write_reg8(port, addr, 0x90, (uint8_t)(ldo0 | 0x1Fu));

        int ldo1 = hal_i2c_read_reg8(port, addr, 0x91);
        if (ldo1 < 0) {
            ldo1 = 0;
        }
        (void)hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 | 0x01u));

        /* AW9523B (`0x58`): configure LCD_RST, TOUCH_RST, and BUS_OUT_EN */
        uint8_t io = s_axp2101_cfg.ioexp_i2c_addr;
        if (io != 0 && hal_i2c_probe(port, io) == ESP_OK) {
            (void)hal_i2c_write_reg8(port, io, 0x11, 0x10);
            (void)hal_i2c_write_reg8(port, io, 0x04, 0x18);
            (void)hal_i2c_write_reg8(port, io, 0x05, 0x0C);
            (void)hal_i2c_write_reg8(port, io, 0x02, 0x02);
            (void)hal_i2c_write_reg8(port, io, 0x03, 0x83); /* Pulse LCD_RST low */
            vTaskDelay(pdMS_TO_TICKS(15));
            (void)hal_i2c_write_reg8(port, io, 0x03, 0xA3); /* Release LCD_RST high */
            vTaskDelay(pdMS_TO_TICKS(20));
        }
        return ESP_OK;
    }

    /* Core2 v1.1: ALDO2=3.3V (RST), ALDO3=3.3V (SPK), ALDO4=3.3V (LCD/TF), BLDO1=2.8V (BL) */
    (void)hal_i2c_write_reg8(port, addr, 0x93, 0x1C);
    (void)hal_i2c_write_reg8(port, addr, 0x94, 0x1C);
    (void)hal_i2c_write_reg8(port, addr, 0x95, 0x1C);
    (void)hal_i2c_write_reg8(port, addr, 0x96, 0x17);

    /* Ensure DLDO1 (Vibration motor on Core2 v1.1!) is OFF at boot */
    int ldo1 = hal_i2c_read_reg8(port, addr, 0x91);
    if (ldo1 >= 0) {
        (void)hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 & ~0x01u));
    }
    (void)hal_i2c_write_reg8(port, addr, 0x99, 0x00);

    int ldo0 = hal_i2c_read_reg8(port, addr, 0x90);
    if (ldo0 < 0) {
        ldo0 = 0;
    }
    /* Enable ALDO2, ALDO3, ALDO4, BLDO1, BLDO2 (5V boost) */
    (void)hal_i2c_write_reg8(port, addr, 0x90, (uint8_t)(ldo0 | 0x3Eu));

    /* Pulse ALDO2 to cleanly reset ILI9342C + FT6336U */
    (void)axp2101_set_lcd_reset(true);
    vTaskDelay(pdMS_TO_TICKS(15));
    (void)axp2101_set_lcd_reset(false);
    vTaskDelay(pdMS_TO_TICKS(20));
    return ESP_OK;
}

static esp_err_t axp2101_get_battery_mv(uint16_t *mv) {
    if (mv == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;
    int r00 = hal_i2c_read_reg8(port, addr, 0x00);
    if (r00 < 0 || (r00 & 0x08) == 0) {
        *mv = 0;
        return ESP_ERR_NOT_FOUND;
    }
    uint8_t buf[2] = { 0 };
    if (hal_i2c_read_regs(port, addr, 0x34, buf, 2) != ESP_OK) {
        return ESP_FAIL;
    }
    *mv = (uint16_t)(((uint16_t)(buf[0] & 0x3Fu) << 8) | buf[1]);
    return ESP_OK;
}

static esp_err_t axp2101_get_battery_pct(uint8_t *pct) {
    if (pct == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    uint16_t mv = 0;
    esp_err_t err = axp2101_get_battery_mv(&mv);
    if (err != ESP_OK) {
        *pct = 0;
        return err;
    }
    int soc = hal_i2c_read_reg8(s_axp2101_cfg.i2c_port, s_axp2101_cfg.pmic_i2c_addr, 0xA4);
    if (soc >= 0 && soc <= 100) {
        *pct = (uint8_t)soc;
        return ESP_OK;
    }
    *pct = hal_pmic_lipo_mv_to_pct(mv);
    return ESP_OK;
}

static esp_err_t axp2101_is_charging(bool *charging) {
    if (charging == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    int r01 = hal_i2c_read_reg8(s_axp2101_cfg.i2c_port, s_axp2101_cfg.pmic_i2c_addr, 0x01);
    *charging = (r01 >= 0) && (((r01 >> 5) & 0x03) == 0x01);
    return ESP_OK;
}

/** Read battery shunt current (mA) from TI `INA3221` (`0x40`) on Core2 v1.1 if present. */
static int16_t read_ina3221_current_ma(int port, uint8_t ina_addr) {
    if (ina_addr == 0 || hal_i2c_probe(port, ina_addr) != ESP_OK) {
        return 0;
    }
    uint8_t b[2] = { 0 };
    /* Channel 1 Shunt Voltage (`0x01`): big-endian 13-bit signed (`>> 3`), 40 uV/LSB, 0.05 ohm */
    if (hal_i2c_read_regs(port, ina_addr, 0x01, b, 2) != ESP_OK) {
        return 0;
    }
    int16_t raw = (int16_t)(((uint16_t)b[0] << 8) | b[1]);
    int32_t steps = (int32_t)(raw >> 3);
    /* 40 uV / 0.05 ohm = 0.8 mA per LSB */
    return (int16_t)((steps * 4) / 5);
}

static esp_err_t axp2101_get_telemetry(hal_power_telemetry_t *out) {
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;

    int r00 = hal_i2c_read_reg8(port, addr, 0x00);
    int r01 = hal_i2c_read_reg8(port, addr, 0x01);
    if (r00 < 0 || r01 < 0) {
        return ESP_FAIL;
    }

    out->vbus_present = (r00 & 0x20) != 0;
    out->battery_present = (r00 & 0x08) != 0;
    out->charging = (((r01 >> 5) & 0x03) == 0x01);
    out->battery_mv = 0;
    out->battery_pct = 0;
    out->vbus_mv = 0;
    out->current_ma = 0;
    out->temp_c_x10 = HAL_PMIC_TEMP_UNAVAILABLE;

    uint8_t b[2];
    if (out->battery_present && hal_i2c_read_regs(port, addr, 0x34, b, 2) == ESP_OK) {
        out->battery_mv = (uint16_t)(((uint16_t)(b[0] & 0x3Fu) << 8) | b[1]);
        int soc = hal_i2c_read_reg8(port, addr, 0xA4);
        out->battery_pct = (soc >= 0 && soc <= 100)
                               ? (uint8_t)soc
                               : hal_pmic_lipo_mv_to_pct(out->battery_mv);
    }
    if (out->vbus_present && hal_i2c_read_regs(port, addr, 0x38, b, 2) == ESP_OK) {
        out->vbus_mv = (uint16_t)(((uint16_t)(b[0] & 0x3Fu) << 8) | b[1]);
    }
    if (s_axp2101_cfg.ina_i2c_addr != 0) {
        out->current_ma = read_ina3221_current_ma(port, s_axp2101_cfg.ina_i2c_addr);
    }
    if (hal_i2c_read_regs(port, addr, 0x3C, b, 2) == ESP_OK) {
        uint16_t raw = (uint16_t)(((uint16_t)(b[0] & 0x3Fu) << 8) | b[1]);
        if (raw > 0) {
            /* AXP2101 internal die temp (`0x3C..0x3D`): 22.0 C + (7274 - raw) / 20 -> 0.1 C */
            out->temp_c_x10 = (int16_t)(220 + ((7274 - (int32_t)raw) / 2));
        }
    }
    return ESP_OK;
}

static esp_err_t axp2101_set_charge_ma(uint16_t ma) {
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;
    uint8_t code = 0;
    if (ma == 0) {
        code = 0;
    } else if (ma <= 200) {
        code = (uint8_t)(ma / 25u);
    } else if (ma <= 1000) {
        code = (uint8_t)(8u + (ma - 200u) / 100u);
    } else {
        code = 16;
    }
    return hal_i2c_write_reg8(port, addr, 0x62, code);
}

static esp_err_t axp2101_power_off(void) {
    int port = s_axp2101_cfg.i2c_port;
    uint8_t addr = s_axp2101_cfg.pmic_i2c_addr;
    int r10 = hal_i2c_read_reg8(port, addr, 0x10);
    if (r10 < 0) {
        return ESP_FAIL;
    }
    return hal_i2c_write_reg8(port, addr, 0x10, (uint8_t)(r10 | 0x01u));
}

static const hal_pmic_ops_t s_axp2101_ops = {
    .name = "AXP2101",
    .init = axp2101_init,
    .set_lcd_power = axp2101_set_lcd_power,
    .set_backlight = axp2101_set_backlight,
    .set_lcd_reset = axp2101_set_lcd_reset,
    .set_vibration = axp2101_set_vibration,
    .get_battery_mv = axp2101_get_battery_mv,
    .get_battery_pct = axp2101_get_battery_pct,
    .is_charging = axp2101_is_charging,
    .power_off = axp2101_power_off,
    .get_telemetry = axp2101_get_telemetry,
    .set_charge_ma = axp2101_set_charge_ma,
};

const hal_pmic_ops_t *hal_axp2101_bind(const hal_power_cfg_t *cfg) {
    if (cfg == NULL) {
        return NULL;
    }
    s_axp2101_cfg = *cfg;
    return &s_axp2101_ops;
}
