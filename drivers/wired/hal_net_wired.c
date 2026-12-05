/**
 * @file hal_net_wired.c
 * @brief Multi-interface `hal.net` wired IP controller (`HAL_OWNER_OS`):
 *        W5500 SPI Ethernet, Classic ESP32 RMII EMAC (`LAN8720`/`IP101`), ESP32-S3 USB-NCM,
 *        default-route priority failover, and Bridge/OTA interface access control.
 *
 * Strictly dead-stripped on 4 MiB / 0 PSRAM targets when opt-in flags are disabled.
 */

#include "hal_wired.h"

#include <string.h>
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "hal_bus.h"
#include "sdkconfig.h"

#if defined(PYLOTOS_ENABLE_W5500) && PYLOTOS_ENABLE_W5500 && defined(CONFIG_ETH_SPI_ETHERNET_W5500) && CONFIG_ETH_SPI_ETHERNET_W5500 && __has_include("esp_eth.h")
#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_eth.h"
#include "esp_eth_netif_glue.h"
#define PYLOTOS_HAS_W5500_HW 1
#endif

#if defined(PYLOTOS_ENABLE_RMII) && PYLOTOS_ENABLE_RMII && defined(CONFIG_IDF_TARGET_ESP32) && CONFIG_IDF_TARGET_ESP32 && defined(CONFIG_ETH_USE_ESP32_EMAC) && CONFIG_ETH_USE_ESP32_EMAC && __has_include("esp_eth.h")
#include "esp_eth.h"
#include "esp_eth_netif_glue.h"
#define PYLOTOS_HAS_RMII_HW 1
#endif

#if defined(PYLOTOS_HAS_W5500_HW) || defined(PYLOTOS_HAS_RMII_HW)
static const char *TAG = "hal_net_wired";
#endif

static hal_net_route_table_t s_rt;
static bool s_rt_inited = false;
static esp_netif_t *s_netifs[HAL_NET_IF_MAX];

#if defined(PYLOTOS_HAS_W5500_HW) || defined(PYLOTOS_HAS_RMII_HW)
static esp_eth_handle_t s_eth_handle = NULL;
static esp_eth_netif_glue_handle_t s_eth_glue = NULL;
static esp_eth_mac_t *s_eth_mac = NULL;
static esp_eth_phy_t *s_eth_phy = NULL;
static hal_net_iface_id_t s_eth_iface_id = HAL_NET_IF_ETH_SPI;
static bool s_eth_events_registered = false;
#endif

static void ensure_rt(void) {
    if (!s_rt_inited) {
        hal_net_route_init(&s_rt);
        memset(s_netifs, 0, sizeof(s_netifs));
        s_rt_inited = true;
    }
}

static void apply_default_netif(void) {
    int8_t best = hal_net_route_recompute(&s_rt);
    if (best >= 0 && best < HAL_NET_IF_MAX && s_netifs[best] != NULL) {
        (void)esp_netif_set_default_netif(s_netifs[best]);
    }
}

hal_net_route_table_t *hal_net_route_table(void) {
    ensure_rt();
    return &s_rt;
}

void hal_net_notify_wifi_link(bool connected, uint32_t ipv4) {
    ensure_rt();
    if (s_netifs[HAL_NET_IF_WIFI_STA] == NULL) {
        s_netifs[HAL_NET_IF_WIFI_STA] = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    }
    (void)hal_net_route_set_link(&s_rt, HAL_NET_IF_WIFI_STA, connected, connected && ipv4 != 0u, ipv4);
    apply_default_netif();
}

#if defined(PYLOTOS_HAS_W5500_HW) || defined(PYLOTOS_HAS_RMII_HW)
static void eth_event_handler(void *arg, esp_event_base_t base, int32_t eid, void *data) {
    (void)arg;
    if (base == ETH_EVENT) {
        if (eid == ETHERNET_EVENT_CONNECTED) {
            ESP_LOGI(TAG, "Ethernet link UP (%s)", hal_net_iface_name(s_eth_iface_id));
            (void)hal_net_route_set_link(&s_rt, s_eth_iface_id, true, s_rt.ifaces[s_eth_iface_id].has_ip,
                                         s_rt.ifaces[s_eth_iface_id].ipv4);
            apply_default_netif();
        } else if (eid == ETHERNET_EVENT_DISCONNECTED) {
            ESP_LOGW(TAG, "Ethernet link DOWN -> failover");
            (void)hal_net_route_set_link(&s_rt, s_eth_iface_id, false, false, 0u);
            apply_default_netif();
        }
    } else if (base == IP_EVENT && eid == IP_EVENT_ETH_GOT_IP) {
        const ip_event_got_ip_t *ev = (const ip_event_got_ip_t *)data;
        uint32_t ip = ev ? esp_netif_ntohl(ev->ip_info.ip.addr) : 0u;
        (void)hal_net_route_set_link(&s_rt, s_eth_iface_id, true, ip != 0u, ip);
        apply_default_netif();
    }
}

static esp_err_t eth_bringup_common(esp_eth_mac_t *mac, esp_eth_phy_t *phy,
                                    hal_net_iface_id_t iface_id, const hal_eth_hw_cfg_t *hw) {
    if (!mac || !phy) {
        if (phy) {
            (void)phy->del(phy);
        }
        if (mac) {
            (void)mac->del(mac);
        }
        return ESP_ERR_NO_MEM;
    }

    esp_eth_config_t eth_cfg = ETH_DEFAULT_CONFIG(mac, phy);
    esp_err_t err = esp_eth_driver_install(&eth_cfg, &s_eth_handle);
    if (err != ESP_OK) {
        (void)phy->del(phy);
        (void)mac->del(mac);
        return err;
    }
    s_eth_mac = mac;
    s_eth_phy = phy;

    esp_netif_config_t netif_cfg = ESP_NETIF_DEFAULT_ETH();
    esp_netif_t *eth_netif = esp_netif_new(&netif_cfg);
    if (eth_netif == NULL) {
        (void)esp_eth_driver_uninstall(s_eth_handle);
        s_eth_handle = NULL;
        (void)s_eth_phy->del(s_eth_phy);
        s_eth_phy = NULL;
        (void)s_eth_mac->del(s_eth_mac);
        s_eth_mac = NULL;
        return ESP_ERR_NO_MEM;
    }

    s_eth_glue = esp_eth_new_netif_glue(s_eth_handle);
    if (s_eth_glue == NULL) {
        esp_netif_destroy(eth_netif);
        (void)esp_eth_driver_uninstall(s_eth_handle);
        s_eth_handle = NULL;
        (void)s_eth_phy->del(s_eth_phy);
        s_eth_phy = NULL;
        (void)s_eth_mac->del(s_eth_mac);
        s_eth_mac = NULL;
        return ESP_ERR_NO_MEM;
    }

    s_eth_iface_id = iface_id;
    s_netifs[iface_id] = eth_netif;

    err = esp_netif_attach(eth_netif, s_eth_glue);
    if (err != ESP_OK) {
        (void)hal_net_detach_eth();
        return err;
    }

    if (!s_eth_events_registered) {
        (void)esp_event_handler_register(ETH_EVENT, ESP_EVENT_ANY_ID, &eth_event_handler, NULL);
        (void)esp_event_handler_register(IP_EVENT, IP_EVENT_ETH_GOT_IP, &eth_event_handler, NULL);
        s_eth_events_registered = true;
    }

    err = esp_eth_start(s_eth_handle);
    if (err != ESP_OK) {
        (void)hal_net_detach_eth();
        return err;
    }

    s_rt.ifaces[iface_id].present = true;
    s_rt.ifaces[iface_id].dhcp = hw->dhcp;
    strncpy(s_rt.ifaces[iface_id].driver, hw->driver_name,
            sizeof(s_rt.ifaces[iface_id].driver) - 1);
    s_rt.ifaces[iface_id].driver[sizeof(s_rt.ifaces[iface_id].driver) - 1] = '\0';
    return ESP_OK;
}
#endif

esp_err_t hal_net_attach_eth(const hal_eth_hw_cfg_t *hw, const char *port_name) {
    ensure_rt();
    (void)port_name;
    if (!hw || !hw->driver_name) {
        return ESP_ERR_INVALID_ARG;
    }

    /* Validate pins against immutable system pin mask (flash/PSRAM/USB/display/PMIC) */
    hal_pin_guard_t *guard = hal_wireless_pin_guard();
    uint64_t claim = 0ULL;
    if (!hw->is_rmii) {
        if (hw->cs_gpio >= 0) claim |= hal_gpio_bit(hw->cs_gpio);
        if (hw->irq_gpio >= 0) claim |= hal_gpio_bit(hw->irq_gpio);
        if (hw->rst_gpio >= 0) claim |= hal_gpio_bit(hw->rst_gpio);
    } else {
        if (hw->mdc_gpio >= 0) claim |= hal_gpio_bit(hw->mdc_gpio);
        if (hw->mdio_gpio >= 0) claim |= hal_gpio_bit(hw->mdio_gpio);
    }
    if ((claim & guard->system_mask) != 0ULL) {
        return HAL_ERR_PIN_CONFLICT;
    }

#if defined(PYLOTOS_HAS_W5500_HW) || defined(PYLOTOS_HAS_RMII_HW)
    if (s_eth_handle != NULL) {
        (void)hal_net_detach_eth();
    }
#endif

    if (!hw->is_rmii) {
#if defined(PYLOTOS_HAS_W5500_HW)
        (void)gpio_install_isr_service(0);
        spi_device_interface_config_t devcfg;
        memset(&devcfg, 0, sizeof(devcfg));
        devcfg.mode = 0;
        devcfg.clock_speed_hz = (hw->spi_clock_hz > 0) ? hw->spi_clock_hz : (20 * 1000 * 1000);
        devcfg.spics_io_num = hw->cs_gpio;
        devcfg.queue_size = 8;

        eth_w5500_config_t w5500_cfg = ETH_W5500_DEFAULT_CONFIG(
            (spi_host_device_t)(hw->spi_host > 0 ? hw->spi_host : SPI2_HOST), &devcfg);
        w5500_cfg.int_gpio_num = hw->irq_gpio;

        eth_mac_config_t mac_cfg = ETH_MAC_DEFAULT_CONFIG();
        eth_phy_config_t phy_cfg = ETH_PHY_DEFAULT_CONFIG();
        phy_cfg.reset_gpio_num = hw->rst_gpio;

        esp_eth_mac_t *mac = esp_eth_mac_new_w5500(&w5500_cfg, &mac_cfg);
        esp_eth_phy_t *phy = esp_eth_phy_new_w5500(&phy_cfg);
        return eth_bringup_common(mac, phy, HAL_NET_IF_ETH_SPI, hw);
#else
        return ESP_ERR_NOT_SUPPORTED;
#endif
    } else {
#if defined(PYLOTOS_HAS_RMII_HW)
        eth_mac_config_t mac_cfg = ETH_MAC_DEFAULT_CONFIG();
        eth_esp32_emac_config_t emac_cfg = ETH_ESP32_EMAC_DEFAULT_CONFIG();
        emac_cfg.smi_gpio.mdc_num = hw->mdc_gpio >= 0 ? hw->mdc_gpio : 23;
        emac_cfg.smi_gpio.mdio_num = hw->mdio_gpio >= 0 ? hw->mdio_gpio : 18;
        eth_phy_config_t phy_cfg = ETH_PHY_DEFAULT_CONFIG();
        phy_cfg.phy_addr = hw->phy_addr;
        phy_cfg.reset_gpio_num = hw->rst_gpio;

        esp_eth_mac_t *mac = esp_eth_mac_new_esp32(&emac_cfg, &mac_cfg);
        esp_eth_phy_t *phy = (strcmp(hw->driver_name, "ip101") == 0)
                                 ? esp_eth_phy_new_ip101(&phy_cfg)
                                 : esp_eth_phy_new_lan87xx(&phy_cfg);
        return eth_bringup_common(mac, phy, HAL_NET_IF_ETH_RMII, hw);
#else
        return ESP_ERR_NOT_SUPPORTED;
#endif
    }
}

esp_err_t hal_net_detach_eth(void) {
    ensure_rt();
#if defined(PYLOTOS_HAS_W5500_HW) || defined(PYLOTOS_HAS_RMII_HW)
    bool had_eth = (s_eth_handle != NULL || s_eth_glue != NULL ||
                    s_netifs[s_eth_iface_id] != NULL || s_eth_phy != NULL || s_eth_mac != NULL);
    if (s_eth_handle != NULL) {
        (void)esp_eth_stop(s_eth_handle);
    }
    if (s_eth_events_registered) {
        (void)esp_event_handler_unregister(IP_EVENT, IP_EVENT_ETH_GOT_IP, &eth_event_handler);
        (void)esp_event_handler_unregister(ETH_EVENT, ESP_EVENT_ANY_ID, &eth_event_handler);
        s_eth_events_registered = false;
    }
    if (s_eth_glue != NULL) {
        (void)esp_eth_del_netif_glue(s_eth_glue);
        s_eth_glue = NULL;
    }
    if (s_netifs[s_eth_iface_id] != NULL) {
        esp_netif_destroy(s_netifs[s_eth_iface_id]);
        s_netifs[s_eth_iface_id] = NULL;
    }
    if (s_eth_handle != NULL) {
        (void)esp_eth_driver_uninstall(s_eth_handle);
        s_eth_handle = NULL;
    }
    if (s_eth_phy != NULL) {
        (void)s_eth_phy->del(s_eth_phy);
        s_eth_phy = NULL;
    }
    if (s_eth_mac != NULL) {
        (void)s_eth_mac->del(s_eth_mac);
        s_eth_mac = NULL;
    }
    if (had_eth) {
        (void)hal_net_route_set_link(&s_rt, s_eth_iface_id, false, false, 0u);
        /* hal_net_route_set_link sets present=true; clear it after updating link/route */
        s_rt.ifaces[s_eth_iface_id].present = false;
        apply_default_netif();
    }
#endif
    return ESP_OK;
}

esp_err_t hal_net_attach_usb_ncm(void) {
    ensure_rt();
#if defined(PYLOTOS_USB_MODE_NCM) && PYLOTOS_USB_MODE_NCM && defined(CONFIG_IDF_TARGET_ESP32S3) && CONFIG_IDF_TARGET_ESP32S3
    s_rt.ifaces[HAL_NET_IF_USB_NCM].present = true;
    s_rt.ifaces[HAL_NET_IF_USB_NCM].dhcp = true;
    strncpy(s_rt.ifaces[HAL_NET_IF_USB_NCM].driver, "tinyusb_ncm",
            sizeof(s_rt.ifaces[HAL_NET_IF_USB_NCM].driver) - 1);
    return ESP_OK;
#else
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_net_set_priority(hal_net_iface_id_t id, uint8_t priority) {
    ensure_rt();
    if (id < 0 || id >= HAL_NET_IF_MAX) {
        return ESP_ERR_INVALID_ARG;
    }
    s_rt.ifaces[id].priority = priority;
    apply_default_netif();
    return ESP_OK;
}

esp_err_t hal_net_set_bridge_mask(uint32_t iface_mask) {
    ensure_rt();
    s_rt.bridge_if_mask = iface_mask & HAL_NET_IF_ALL_MASK;
    return ESP_OK;
}

esp_err_t hal_net_set_static_ip(hal_net_iface_id_t id, uint32_t ipv4, uint32_t netmask, uint32_t gateway) {
    ensure_rt();
    if (id < 0 || id >= HAL_NET_IF_MAX) {
        return ESP_ERR_INVALID_ARG;
    }
    s_rt.ifaces[id].dhcp = false;
    s_rt.ifaces[id].ipv4 = ipv4;
    s_rt.ifaces[id].netmask = netmask;
    s_rt.ifaces[id].gateway = gateway;
    if (s_netifs[id] != NULL) {
        (void)esp_netif_dhcpc_stop(s_netifs[id]);
        esp_netif_ip_info_t info;
        info.ip.addr = esp_netif_htonl(ipv4);
        info.netmask.addr = esp_netif_htonl(netmask);
        info.gw.addr = esp_netif_htonl(gateway);
        (void)esp_netif_set_ip_info(s_netifs[id], &info);
    }
    if (s_rt.ifaces[id].link_up) {
        (void)hal_net_route_set_link(&s_rt, id, true, ipv4 != 0u, ipv4);
        apply_default_netif();
    }
    return ESP_OK;
}

size_t hal_wired_reset_app_handles(void) {
    size_t released = 0u;
#if (defined(PYLOTOS_ENABLE_CAN) && PYLOTOS_ENABLE_CAN) || \
    (defined(PYLOTOS_ENABLE_CAN_SPI) && PYLOTOS_ENABLE_CAN_SPI)
    if (hal_can_bus_active()) {
        (void)hal_can_bus_close();
        released++;
    }
#endif
#if defined(PYLOTOS_ENABLE_RS485) && PYLOTOS_ENABLE_RS485
    if (hal_rs485_active()) {
        (void)hal_rs485_close();
        released++;
    }
#endif
    /* NOTE: `hal.net` Ethernet / USB-NCM is `HAL_OWNER_OS` and intentionally stays alive! */
    return released;
}
