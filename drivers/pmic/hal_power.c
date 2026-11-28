/**
 * @file hal_power.c
 * @brief Reusable PMIC (`AXP192` / `AXP2101`) and discrete GPIO/LEDC/ADC power drivers.
 *
 * Implements @ref hal_pmic_ops_t across the entire M5Stack ESP32/S3/C6 portfolio:
 * - Runtime `AXP192` vs. `AXP2101` auto-detection on M5Stack Core2 (v1.0 vs. v1.1) & CoreS3.
 * - `AW9523B` I/O expander bring-up on M5Stack CoreS3 (enables LCD/touch reset & boost).
 * - Conflict-free short-lived `adc_oneshot` battery voltage measurement on Cardputer ADV,
 *   Cardputer, and StickC Plus2 (releasing `ADC_UNIT_1` immediately so user `machine.ADC`
 *   scripts never collide with the OS!).
 * - Flicker-free `LEDC` PWM backlight brightness control (`0..100%`).
 */

#include "hal_power_cfg.h"

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"

#define PYLOT_BL_LEDC_TIMER   LEDC_TIMER_1
#define PYLOT_BL_LEDC_CHANNEL LEDC_CHANNEL_4
#define PYLOT_BL_LEDC_MODE    LEDC_LOW_SPEED_MODE

typedef enum {
    PMIC_CHIP_NONE = 0,
    PMIC_CHIP_GPIO_ADC,
    PMIC_CHIP_AXP192,
    PMIC_CHIP_AXP2101,
} detected_pmic_t;

static hal_power_cfg_t s_cfg;
static detected_pmic_t s_chip = PMIC_CHIP_NONE;
static bool s_bl_pwm_ready = false;
static uint16_t s_cached_mv = 0;
static int64_t s_last_adc_us = -10000000;

/** Estimate single-cell LiPo state-of-charge (`0..100%`) from terminal millivolts. */
static uint8_t lipo_mv_to_pct(uint16_t mv) {
    if (mv >= 4180) {
        return 100;
    }
    if (mv <= 3300) {
        return 0;
    }
    /* Smooth piecewise linear approximation between 3.30V (0%) and 4.18V (100%) */
    if (mv >= 3700) {
        return (uint8_t)(40 + ((uint32_t)(mv - 3700) * 60) / (4180 - 3700));
    }
    return (uint8_t)(((uint32_t)(mv - 3300) * 40) / (3700 - 3300));
}

static void setup_backlight_pwm(int gpio) {
    if (gpio < 0) {
        return;
    }
    ledc_timer_config_t tcfg = {
        .speed_mode = PYLOT_BL_LEDC_MODE,
        .duty_resolution = LEDC_TIMER_8_BIT,
        .timer_num = PYLOT_BL_LEDC_TIMER,
        /* 256 Hz matches M5Stack Cardputer ADV / StickC Plus2 / Dial LED driver spec */
        .freq_hz = 256,
        .clk_cfg = LEDC_AUTO_CLK,
    };
    (void)ledc_timer_config(&tcfg);

    ledc_channel_config_t ccfg = {
        .gpio_num = gpio,
        .speed_mode = PYLOT_BL_LEDC_MODE,
        .channel = PYLOT_BL_LEDC_CHANNEL,
        .intr_type = LEDC_INTR_DISABLE,
        .timer_sel = PYLOT_BL_LEDC_TIMER,
        .duty = 0,
        .hpoint = 0,
    };
    if (ledc_channel_config(&ccfg) == ESP_OK) {
        s_bl_pwm_ready = true;
    }
}

/** Initialize M5Stack Core2 v1.0 `AXP192` rails for LCD, SD, touch, and speaker power. */
static esp_err_t axp192_init_rails(int port, uint8_t addr) {
    /* Voff = 3.0V */
    (void)hal_i2c_write_reg8(port, addr, 0x31, 0x04);
    /* LDO2 (Periph/LCD VDD) = 3.3V, LDO3 (Vib) = 0V off */
    (void)hal_i2c_write_reg8(port, addr, 0x28, 0xF0);
    /* DC-DC3 (Core2 LCD Backlight) = 2.8V (~80% brightness) */
    (void)hal_i2c_write_reg8(port, addr, 0x27, (uint8_t)((2800 - 700) / 25));
    /* Enable LDO2, DC-DC1, DC-DC3, EXTEN (bit 6, 3, 2, 1, 0 -> 0x4F & ~LDO3 = 0x47 | 0x04) */
    int reg12 = hal_i2c_read_reg8(port, addr, 0x12);
    if (reg12 < 0) {
        reg12 = 0x00;
    }
    (void)hal_i2c_write_reg8(port, addr, 0x12, (uint8_t)((reg12 | 0x47) & ~0x08));
    /* Enable battery voltage & current ADC channels (0x82 = 0xFF) */
    (void)hal_i2c_write_reg8(port, addr, 0x82, 0xFF);
    /* Configure AXP GPIO4 as push-pull output to pulse Core2 LCD_RST */
    int reg95 = hal_i2c_read_reg8(port, addr, 0x95);
    if (reg95 >= 0) {
        (void)hal_i2c_write_reg8(port, addr, 0x95, (uint8_t)((reg95 & 0x72) | 0x84));
    }
    /* Pulse LCD_RST (AXP GPIO4 bit 1 in reg 0x96) LOW -> HIGH */
    int reg96 = hal_i2c_read_reg8(port, addr, 0x96);
    if (reg96 < 0) {
        reg96 = 0;
    }
    (void)hal_i2c_write_reg8(port, addr, 0x96, (uint8_t)(reg96 & ~0x02));
    vTaskDelay(pdMS_TO_TICKS(15));
    (void)hal_i2c_write_reg8(port, addr, 0x96, (uint8_t)(reg96 | 0x02));
    vTaskDelay(pdMS_TO_TICKS(20));
    return ESP_OK;
}

/** Initialize M5Stack Core2 v1.1 / CoreS3 `AXP2101` (+ optional CoreS3 `AW9523B`) rails. */
static esp_err_t axp2101_init_rails(int port, uint8_t addr, uint8_t ioexp_addr) {
    /* Enable battery voltage ADC + fuel gauge */
    (void)hal_i2c_write_reg8(port, addr, 0x30, 0x01);
    /* ALDO2=3.3V (0x1C), ALDO3=3.3V (0x1C), ALDO4=3.3V (0x1C), BLDO1=2.8V (0x17), DLDO1=3.3V */
    (void)hal_i2c_write_reg8(port, addr, 0x93, 0x1C);
    (void)hal_i2c_write_reg8(port, addr, 0x94, 0x1C);
    (void)hal_i2c_write_reg8(port, addr, 0x95, 0x1C);
    (void)hal_i2c_write_reg8(port, addr, 0x96, 0x17);
    (void)hal_i2c_write_reg8(port, addr, 0x99, 0x1C);

    /* Enable ALDO1..4 + BLDO1 + DLDO1 */
    int ldo0 = hal_i2c_read_reg8(port, addr, 0x90);
    if (ldo0 < 0) {
        ldo0 = 0;
    }
    (void)hal_i2c_write_reg8(port, addr, 0x90, (uint8_t)(ldo0 | 0x9F));
    int ldo1 = hal_i2c_read_reg8(port, addr, 0x91);
    if (ldo1 < 0) {
        ldo1 = 0;
    }
    (void)hal_i2c_write_reg8(port, addr, 0x91, (uint8_t)(ldo1 | 0x01));

    /* On CoreS3, AW9523B (`0x58`) controls LCD_RST, TOUCH_RST, and BUS_OUT_EN */
    if (ioexp_addr != 0 && hal_i2c_probe(port, ioexp_addr) == ESP_OK) {
        /* Set Port 0 push-pull mode (GCR reg 0x11 bit 4 = 1) */
        (void)hal_i2c_write_reg8(port, ioexp_addr, 0x11, 0x10);
        /* Configure P0_1 (BUS), P0_5 (TOUCH_RST), P1_5 (LCD_RST) as outputs (0 = output) */
        (void)hal_i2c_write_reg8(port, ioexp_addr, 0x04, 0x18);
        (void)hal_i2c_write_reg8(port, ioexp_addr, 0x05, 0x0C);
        /* Drive reset lines HIGH */
        (void)hal_i2c_write_reg8(port, ioexp_addr, 0x02, 0x02);
        (void)hal_i2c_write_reg8(port, ioexp_addr, 0x03, 0xA3);
        vTaskDelay(pdMS_TO_TICKS(20));
    }
    return ESP_OK;
}

static esp_err_t pwr_op_init(void) {
    if (s_cfg.power_hold_gpio >= 0) {
        gpio_reset_pin((gpio_num_t)s_cfg.power_hold_gpio);
        gpio_set_direction((gpio_num_t)s_cfg.power_hold_gpio, GPIO_MODE_OUTPUT);
        gpio_set_level((gpio_num_t)s_cfg.power_hold_gpio, 1);
    }

    if (s_cfg.backlight_gpio >= 0) {
        setup_backlight_pwm(s_cfg.backlight_gpio);
    }

    /* AtomS3R I2C backlight driver (`0x30` LP5562) */
    if (s_cfg.bl_i2c_addr != 0 && hal_i2c_bus_is_ready(s_cfg.i2c_port)) {
        if (hal_i2c_probe(s_cfg.i2c_port, s_cfg.bl_i2c_addr) == ESP_OK) {
            (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.bl_i2c_addr, 0x00, 0x40);
            (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.bl_i2c_addr, 0x08, 0x01);
            (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.bl_i2c_addr, 0x70, 0x00);
            (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.bl_i2c_addr, 0x0E, 200);
        }
    }

    if (s_chip == PMIC_CHIP_AXP192) {
        return axp192_init_rails(s_cfg.i2c_port, s_cfg.pmic_i2c_addr);
    }
    if (s_chip == PMIC_CHIP_AXP2101) {
        return axp2101_init_rails(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, s_cfg.ioexp_i2c_addr);
    }
    return ESP_OK;
}

static esp_err_t pwr_op_set_backlight(uint8_t pct) {
    if (pct > 100) {
        pct = 100;
    }

    if (s_cfg.backlight_gpio >= 0) {
        if (!s_bl_pwm_ready) {
            setup_backlight_pwm(s_cfg.backlight_gpio);
        }
        uint32_t duty = (pct == 0) ? 0 : (16 + ((uint32_t)pct * 239) / 100);
        if (duty > 255) {
            duty = 255;
        }
        if (s_cfg.backlight_active_low) {
            duty = 255 - duty;
        }
        (void)ledc_set_duty(PYLOT_BL_LEDC_MODE, PYLOT_BL_LEDC_CHANNEL, duty);
        return ledc_update_duty(PYLOT_BL_LEDC_MODE, PYLOT_BL_LEDC_CHANNEL);
    }

    if (s_cfg.bl_i2c_addr != 0 && hal_i2c_bus_is_ready(s_cfg.i2c_port)) {
        uint8_t val = (uint8_t)(((uint32_t)pct * 255) / 100);
        return hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.bl_i2c_addr, 0x0E, val);
    }

    if (s_chip == PMIC_CHIP_AXP192) {
        if (pct == 0) {
            int r12 = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x12);
            if (r12 >= 0) {
                (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x12,
                                         (uint8_t)(r12 & ~0x02));
            }
            return ESP_OK;
        }
        uint16_t mv = (uint16_t)(2500 + ((uint32_t)pct * 800) / 100);
        (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x27,
                                 (uint8_t)((mv - 700) / 25));
        int r12 = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x12);
        if (r12 >= 0) {
            (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x12,
                                     (uint8_t)(r12 | 0x02));
        }
        return ESP_OK;
    }

    if (s_chip == PMIC_CHIP_AXP2101) {
        /* BLDO1 / DLDO1 range 500..3500 mV in 100 mV steps (2500..3300 mV active) */
        uint8_t reg_val = (pct == 0) ? 0x00 : (uint8_t)(20 + (pct * 8) / 100);
        (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x96, reg_val);
        (void)hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x99, reg_val);
        return ESP_OK;
    }

    return ESP_ERR_NOT_SUPPORTED;
}

static esp_err_t read_gpio_adc_battery_mv(uint16_t *out_mv) {
    if (s_cfg.bat_adc_gpio < 0) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    int64_t now_us = esp_timer_get_time();
    if (s_cached_mv > 0 && (now_us - s_last_adc_us) < 1000000) {
        *out_mv = s_cached_mv;
        return ESP_OK;
    }

    adc_unit_t unit = ADC_UNIT_1;
    adc_channel_t chan = ADC_CHANNEL_0;
    if (adc_oneshot_io_to_channel(s_cfg.bat_adc_gpio, &unit, &chan) != ESP_OK) {
        return ESP_ERR_INVALID_ARG;
    }

    adc_oneshot_unit_init_cfg_t init_cfg = { .unit_id = unit };
    adc_oneshot_unit_handle_t handle = NULL;
    esp_err_t err = adc_oneshot_new_unit(&init_cfg, &handle);
    if (err != ESP_OK) {
        if (s_cached_mv > 0) {
            *out_mv = s_cached_mv;
            return ESP_OK;
        }
        return err;
    }

    adc_oneshot_chan_cfg_t chan_cfg = {
        .atten = ADC_ATTEN_DB_12,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    (void)adc_oneshot_config_channel(handle, chan, &chan_cfg);

    int raw_sum = 0;
    int valid_samples = 0;
    for (int i = 0; i < 4; ++i) {
        int raw = 0;
        if (adc_oneshot_read(handle, chan, &raw) == ESP_OK) {
            raw_sum += raw;
            ++valid_samples;
        }
    }

    int pin_mv = 0;
    bool calibrated = false;
#if ADC_CALI_SCHEME_CURVE_FITTING_SUPPORTED
    adc_cali_curve_fitting_config_t cal_cfg = {
        .unit_id = unit,
        .chan = chan,
        .atten = ADC_ATTEN_DB_12,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    adc_cali_handle_t cal_handle = NULL;
    if (valid_samples > 0 && adc_cali_create_scheme_curve_fitting(&cal_cfg, &cal_handle) == ESP_OK) {
        if (adc_cali_raw_to_voltage(cal_handle, raw_sum / valid_samples, &pin_mv) == ESP_OK) {
            calibrated = true;
        }
        (void)adc_cali_delete_scheme_curve_fitting(cal_handle);
    }
#elif ADC_CALI_SCHEME_LINE_FITTING_SUPPORTED
    adc_cali_line_fitting_config_t cal_cfg = {
        .unit_id = unit,
        .atten = ADC_ATTEN_DB_12,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    adc_cali_handle_t cal_handle = NULL;
    if (valid_samples > 0 && adc_cali_create_scheme_line_fitting(&cal_cfg, &cal_handle) == ESP_OK) {
        if (adc_cali_raw_to_voltage(cal_handle, raw_sum / valid_samples, &pin_mv) == ESP_OK) {
            calibrated = true;
        }
        (void)adc_cali_delete_scheme_line_fitting(cal_handle);
    }
#endif

    (void)adc_oneshot_del_unit(handle);

    if (valid_samples == 0) {
        return ESP_FAIL;
    }
    if (!calibrated) {
        pin_mv = ((raw_sum / valid_samples) * 3100) / 4095;
    }

    uint16_t num = (s_cfg.bat_divider_num > 0) ? s_cfg.bat_divider_num : 2;
    uint16_t den = (s_cfg.bat_divider_den > 0) ? s_cfg.bat_divider_den : 1;
    s_cached_mv = (uint16_t)(((uint32_t)pin_mv * num) / den);
    s_last_adc_us = now_us;
    *out_mv = s_cached_mv;
    return ESP_OK;
}

static esp_err_t pwr_op_get_battery_mv(uint16_t *mv) {
    if (mv == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_chip == PMIC_CHIP_AXP192) {
        uint8_t buf[2] = { 0 };
        if (hal_i2c_read_regs(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x78, buf, 2) != ESP_OK) {
            return ESP_FAIL;
        }
        uint16_t raw = (uint16_t)(((uint16_t)buf[0] << 4) | (buf[1] & 0x0F));
        *mv = (uint16_t)((raw * 11) / 10);
        return ESP_OK;
    }
    if (s_chip == PMIC_CHIP_AXP2101) {
        uint8_t buf[2] = { 0 };
        if (hal_i2c_read_regs(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x34, buf, 2) != ESP_OK) {
            return ESP_FAIL;
        }
        *mv = (uint16_t)(((uint16_t)(buf[0] & 0x3F) << 8) | buf[1]);
        return ESP_OK;
    }
    return read_gpio_adc_battery_mv(mv);
}

static esp_err_t pwr_op_get_battery_pct(uint8_t *pct) {
    if (pct == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_chip == PMIC_CHIP_AXP2101) {
        int soc = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0xA4);
        if (soc >= 0 && soc <= 100) {
            *pct = (uint8_t)soc;
            return ESP_OK;
        }
    }
    uint16_t mv = 0;
    esp_err_t err = pwr_op_get_battery_mv(&mv);
    if (err != ESP_OK) {
        return err;
    }
    *pct = lipo_mv_to_pct(mv);
    return ESP_OK;
}

static esp_err_t pwr_op_is_charging(bool *charging) {
    if (charging == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_chip == PMIC_CHIP_AXP192) {
        int r01 = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x01);
        *charging = (r01 >= 0) && ((r01 & 0x40) != 0);
        return ESP_OK;
    }
    if (s_chip == PMIC_CHIP_AXP2101) {
        int r01 = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x01);
        *charging = (r01 >= 0) && (((r01 >> 5) & 0x03) == 0x01);
        return ESP_OK;
    }
    *charging = false;
    return ESP_OK;
}

static esp_err_t pwr_op_power_off(void) {
    if (s_chip == PMIC_CHIP_AXP192) {
        int r32 = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x32);
        if (r32 >= 0) {
            return hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x32,
                                      (uint8_t)(r32 | 0x80));
        }
    }
    if (s_chip == PMIC_CHIP_AXP2101) {
        int r10 = hal_i2c_read_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x10);
        if (r10 >= 0) {
            return hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.pmic_i2c_addr, 0x10,
                                      (uint8_t)(r10 | 0x01));
        }
    }
    if (s_cfg.power_hold_gpio >= 0) {
        gpio_set_level((gpio_num_t)s_cfg.power_hold_gpio, 0);
        return ESP_OK;
    }
    return ESP_ERR_NOT_SUPPORTED;
}

static hal_pmic_ops_t s_pmic_ops = {
    .name = "NONE",
    .init = pwr_op_init,
    .set_lcd_power = NULL,
    .set_backlight = pwr_op_set_backlight,
    .set_lcd_reset = NULL,
    .set_vibration = NULL,
    .get_battery_mv = pwr_op_get_battery_mv,
    .get_battery_pct = pwr_op_get_battery_pct,
    .is_charging = pwr_op_is_charging,
    .power_off = pwr_op_power_off,
};

const hal_pmic_ops_t *hal_power_bind(const hal_power_cfg_t *cfg, const char **out_hw_rev) {
    if (cfg == NULL) {
        return NULL;
    }
    s_cfg = *cfg;
    s_chip = PMIC_CHIP_NONE;
    s_pmic_ops.name = "USB_DIRECT";

    if (cfg->kind == HAL_PWR_AXP_AUTODETECT && hal_i2c_bus_is_ready(cfg->i2c_port)) {
        int id = hal_i2c_read_reg8(cfg->i2c_port, cfg->pmic_i2c_addr, 0x03);
        if ((id & 0xCF) == 0x4A) {
            s_chip = PMIC_CHIP_AXP2101;
            s_pmic_ops.name = "AXP2101";
            if (out_hw_rev != NULL) {
                *out_hw_rev = "v1.1";
            }
        } else if (id >= 0) {
            s_chip = PMIC_CHIP_AXP192;
            s_pmic_ops.name = "AXP192";
            if (out_hw_rev != NULL) {
                *out_hw_rev = "v1.0";
            }
        }
    } else if (cfg->kind == HAL_PWR_GPIO_ADC) {
        s_chip = PMIC_CHIP_GPIO_ADC;
        s_pmic_ops.name = (cfg->bat_adc_gpio >= 0) ? "GPIO_ADC" : "GPIO_BL";
    }

    (void)pwr_op_init();
    if (cfg->backlight_gpio >= 0 || cfg->bl_i2c_addr != 0 || s_chip == PMIC_CHIP_AXP192 ||
        s_chip == PMIC_CHIP_AXP2101) {
        (void)pwr_op_set_backlight(80);
    }
    return &s_pmic_ops;
}
