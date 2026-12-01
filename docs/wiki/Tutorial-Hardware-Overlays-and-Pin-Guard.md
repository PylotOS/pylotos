# Tutorial: Hardware Overlays (`overlays.py`), `board.json` v2 & GPIO Pin Guard

PylotOS combines **compile-time factory radio wiring** (`board.json` v2 `"radios"`) with **pin-guarded runtime expansion attachment** (`"expansion_ports"` + `/apps/.overlays/*.json`) so external Grove, M-Bus, Cap, and STEMMA QT modules work without recompiling C firmware — while guaranteeing user code can never corrupt system buses.

---

## 1. `board.json` v2 Schema (`radios` & `expansion_ports`)

Every board under `boards/<board_id>/board.json` declares its onboard radios and free expansion connectors:

```json
{
  "board_id": "m5stack_cardputer_adv",
  "radios": {
    "ir_tx": { "driver": "rmt_ir", "tx_gpio": 44, "carrier_hz": 38000 }
  },
  "expansion_ports": {
    "grove_a": { "modes": ["i2c", "uart", "gpio", "rmt"], "pins": { "sda": 2, "scl": 1 } },
    "ext_cap": {
      "modes": ["spi", "uart", "i2c"],
      "spi_host": 2,
      "pins": { "cs": 5, "rst": 3, "busy": 6, "irq": 4 },
      "rf_switch_i2c": { "port": 0, "addr": 67, "pin": 0 }
    }
  }
}
```

Inspect active radios and port claims live via `hal.describe()["wireless"]` and `hal.describe()["expansion_ports"]`.

---

## 2. C-Level GPIO Protection (`drivers/include/hal_pin_guard.h`)

- **Immutable System Mask:** Locks SPI Flash/PSRAM pins, active USB D+/D- (`G19/G20` on S3, `G12/G13` on C6), LCD SPI, PMIC, keyboard matrix, and `POWER_HOLD`. Any `attach()` attempting to claim a system or already-busy pin fails deterministically with `OSError(errno.EBUSY)`.
- **Automatic App Cleanup:** When a foreground app stops or the MicroPython VM soft-resets, `hal.wireless_reset_app_handles()` calls `hal_pin_guard_release_all_app()`, freeing expansion pins cleanly.

---

## 3. Applying Built-In & Custom Overlays (`examples/overlays/`)

See [`examples/overlays/cardputer_adv_cap_lora1262.json`](https://github.com/PylotOS/pylotos/blob/main/examples/overlays/cardputer_adv_cap_lora1262.json) and [`examples/overlays/lilygo_t_embed_cc1101.json`](https://github.com/PylotOS/pylotos/blob/main/examples/overlays/lilygo_t_embed_cc1101.json).

```text
pylot> overlay list
pylot> overlay apply cardputer_adv_cap_lora1262 --persist
pylot> overlay remove cardputer_adv_cap_lora1262
```

Built-in verified overlays in `kernel/pylotos/overlays.py`:
- `cardputer_adv_cap_lora1262` (`SX1262` + mandatory `PI4IOE5V6408 @ 0x43 P0` RF antenna switch guard)
- `grove_nfc_ws1850s` (M5Stack RFID2 Unit `@ 0x28`)
- `grove_nfc_pn532` (Grove PN532 `@ 0x24`)
- `grove_gnss_uart` (Grove UART GPS/GNSS `9600` baud)
