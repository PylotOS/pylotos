/**
 * @file board_config.h
 * @brief Hardware pin definitions for Seeed Studio XIAO ESP32C6 (RISC-V Wi-Fi 6, 4 MiB).
 */

#pragma once

#define XIAO_C6_BOOT_BTN_GPIO    (9)
#define XIAO_C6_USER_LED_GPIO    (15) /* Active-low yellow status LED */
#define XIAO_C6_RF_SW_EN_GPIO    (3)  /* Low = enable onboard RF antenna switch */
#define XIAO_C6_RF_SW_SEL_GPIO   (14) /* Low = onboard ceramic antenna, High = external U.FL */
#define XIAO_C6_I2C0_SDA_GPIO    (22) /* D4 */
#define XIAO_C6_I2C0_SCL_GPIO    (23) /* D5 */
#define XIAO_C6_SPI_SCK_GPIO     (19) /* D8 */
#define XIAO_C6_SPI_MISO_GPIO    (20) /* D9 */
#define XIAO_C6_SPI_MOSI_GPIO    (18) /* D10 */
