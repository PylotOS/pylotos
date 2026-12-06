/**
 * @file hal_power.c
 * @brief Power subsystem auto-detect dispatcher & discrete GPIO/LEDC/ADC driver.
 *
 * Dispatches cleanly to:
 * - @ref hal_axp2101_bind (`drivers/pmic/axp2101.c`) when `(reg[0x03] & 0xCF) == 0x4A`
 * - @ref hal_axp192_bind (`drivers/pmic/axp192.c`) when `(reg[0x03] & 0xCF) == 0x03`
 * - Built-in GPIO power-hold + LEDC PWM / `LP5562` I2C backlight + conflict-free
 *   short-lived `adc_oneshot` LiPo battery measurement (`Cardputer ADV`, `StickC Plus2`,
 *   `Dial`, `AtomS3`, `AtomS3R`, `Core Basic`, `Fire`).
 */

#include "hal_power_cfg.h"

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_timer.h"
#include "hal_bus.h"

#define PYLOT_BL_LEDC_TIMER   LEDC_TIMER_1
#define PYLOT_BL_LEDC_CHANNEL LEDC_CHANNEL_4
#define PYLOT_BL_LEDC_MODE    LEDC_LOW_SPEED_MODE

static hal_power_cfg_t s_cfg;
static bool s_bl_pwm_ready = false;
static uint16_t s_cached_mv = 0;
static int64_t s_last_adc_us = -10000000;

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

static esp_err_t gpio_pwr_init(void) {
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
    return ESP_OK;
}

static esp_err_t gpio_pwr_set_backlight(uint8_t pct) {
    if (pct > 100) {
        pct = 100;
    }
    if (s_cfg.backlight_gpio >= 0) {
        if (!s_bl_pwm_ready) {
            setup_backlight_pwm(s_cfg.backlight_gpio);
        }
        uint32_t duty = (pct == 0) ? 0 : (16u + ((uint32_t)pct * 239u) / 100u);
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
        uint8_t val = (uint8_t)(((uint32_t)pct * 255u) / 100u);
        return hal_i2c_write_reg8(s_cfg.i2c_port, s_cfg.bl_i2c_addr, 0x0E, val);
    }
    return ESP_ERR_NOT_SUPPORTED;
}

static esp_err_t gpio_pwr_get_battery_mv(uint16_t *out_mv) {
    if (out_mv == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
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

static esp_err_t gpio_pwr_get_battery_pct(uint8_t *pct) {
    if (pct == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    uint16_t mv = 0;
    esp_err_t err = gpio_pwr_get_battery_mv(&mv);
    if (err != ESP_OK) {
        return err;
    }
    *pct = hal_pmic_lipo_mv_to_pct(mv);
    return ESP_OK;
}

static esp_err_t gpio_pwr_is_charging(bool *charging) {
    if (charging == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    *charging = false;
    return ESP_OK;
}

static esp_err_t gpio_pwr_get_telemetry(hal_power_telemetry_t *out) {
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    out->vbus_present = false;
    out->vbus_mv = 0;
    out->charging = false;
    out->current_ma = 0;
    out->temp_c_x10 = HAL_PMIC_TEMP_UNAVAILABLE;
    uint16_t mv = 0;
    if (gpio_pwr_get_battery_mv(&mv) == ESP_OK && mv > 2000) {
        out->battery_present = true;
        out->battery_mv = mv;
        out->battery_pct = hal_pmic_lipo_mv_to_pct(mv);
    } else {
        out->battery_present = false;
        out->battery_mv = 0;
        out->battery_pct = 0;
    }
    return ESP_OK;
}

static esp_err_t gpio_pwr_power_off(void) {
    if (s_cfg.power_hold_gpio >= 0) {
        gpio_set_level((gpio_num_t)s_cfg.power_hold_gpio, 0);
        return ESP_OK;
    }
    return ESP_ERR_NOT_SUPPORTED;
}

static hal_pmic_ops_t s_gpio_pmic_ops = {
    .name = "USB_DIRECT",
    .init = gpio_pwr_init,
    .set_lcd_power = NULL,
    .set_backlight = gpio_pwr_set_backlight,
    .set_lcd_reset = NULL,
    .set_vibration = NULL,
    .get_battery_mv = gpio_pwr_get_battery_mv,
    .get_battery_pct = gpio_pwr_get_battery_pct,
    .is_charging = gpio_pwr_is_charging,
    .power_off = gpio_pwr_power_off,
    .get_telemetry = gpio_pwr_get_telemetry,
    .set_charge_ma = NULL,
};

const hal_pmic_ops_t *hal_power_bind(const hal_power_cfg_t *cfg, const char **out_hw_rev) {
    if (cfg == NULL) {
        return NULL;
    }
    s_cfg = *cfg;
    s_bl_pwm_ready = false;

    const hal_pmic_ops_t *ops = &s_gpio_pmic_ops;
    s_gpio_pmic_ops.name = "USB_DIRECT";

#if PYLOTOS_HAS_AXP_PMIC
    if (cfg->kind == HAL_PWR_AXP_AUTODETECT && hal_i2c_bus_is_ready(cfg->i2c_port)) {
        if (hal_axp2101_probe(cfg->i2c_port, cfg->pmic_i2c_addr)) {
            ops = hal_axp2101_bind(cfg);
            if (out_hw_rev != NULL) {
                *out_hw_rev = (cfg->axp_variant == HAL_AXP_VAR_CORES3) ? "v1.0" : "v1.1";
            }
        } else if (hal_axp192_probe(cfg->i2c_port, cfg->pmic_i2c_addr)) {
            ops = hal_axp192_bind(cfg);
            if (out_hw_rev != NULL) {
                *out_hw_rev = "v1.0";
            }
        }
    } else
#else
    (void)out_hw_rev;
#endif
    if (cfg->kind == HAL_PWR_GPIO_ADC) {
        s_gpio_pmic_ops.name = (cfg->bat_adc_gpio >= 0)
                                   ? "GPIO_ADC"
                                   : ((cfg->bl_i2c_addr != 0) ? "I2C_BL" : "GPIO_BL");
    }

    if (ops->init != NULL) {
        (void)ops->init();
    }
    if (ops->set_backlight != NULL &&
        (cfg->backlight_gpio >= 0 || cfg->bl_i2c_addr != 0 || ops != &s_gpio_pmic_ops)) {
        (void)ops->set_backlight(80);
    }
    return ops;
}
