#pragma once

#include "driver/gpio.h"

/* M5Stack Core2 (v1.0 & v1.1) Pinout and Peripheral Map */

/* Internal I2C Bus (PMIC, Touch, IMU, RTC, INA3221 on v1.1) */
#define CORE2_I2C_PORT        0
#define CORE2_I2C_SDA_GPIO    GPIO_NUM_21
#define CORE2_I2C_SCL_GPIO    GPIO_NUM_22
#define CORE2_I2C_FREQ_HZ     400000

#define CORE2_I2C_ADDR_PMIC   0x34  /* AXP192 (v1.0) or AXP2101 (v1.1) */
#define CORE2_I2C_ADDR_TOUCH  0x38  /* FT6336U capacitive touch */
#define CORE2_I2C_ADDR_INA    0x40  /* INA3221 power monitor (v1.1 only) */
#define CORE2_I2C_ADDR_RTC    0x51  /* BM8563 RTC */
#define CORE2_I2C_ADDR_IMU    0x68  /* MPU6886 / BMI270 */

/* Shared VSPI (SPI3_HOST) Bus: ILI9342C Display + microSD Slot */
#define CORE2_SPI_SCK_GPIO    GPIO_NUM_18
#define CORE2_SPI_MOSI_GPIO   GPIO_NUM_23
#define CORE2_SPI_MISO_GPIO   GPIO_NUM_38

#define CORE2_LCD_CS_GPIO     GPIO_NUM_5
#define CORE2_LCD_DC_GPIO     GPIO_NUM_15
#define CORE2_LCD_WIDTH       320
#define CORE2_LCD_HEIGHT      240

#define CORE2_SD_CS_GPIO      GPIO_NUM_4

/* Touch Interrupt */
#define CORE2_TOUCH_INT_GPIO  GPIO_NUM_39

/* Audio (NS4168 I2S Amp + SPM1423 PDM Mic) */
#define CORE2_I2S_BCLK_GPIO   GPIO_NUM_12
#define CORE2_I2S_LRCK_GPIO   GPIO_NUM_0
#define CORE2_I2S_DOUT_GPIO   GPIO_NUM_2
#define CORE2_MIC_DATA_GPIO   GPIO_NUM_34
