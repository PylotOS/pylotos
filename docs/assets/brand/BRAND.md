# PylotOS Brand Guidelines

The **PylotOS** visual identity centers on the **Winged Microchip Aviator** (*2B-2 Clean Mascot Wings*): a dark silicon microcontroller chassis flanked by bold golden aviator wings, electric-cyan wrap-around flight goggles, a confident smile, three chunky golden IC pins, and a cyan OTA telemetry crest.

---

## Color Palette (Web CSS & ESP32 LCD RGB565)

Every PylotOS surface — from `pylotos.org` and GitHub documentation to on-device TFT boot splashes — shares the same six-color token set:

| Token | Name | Web HEX | ESP32 RGB565 (`uint16_t`) | Usage |
| :--- | :--- | :--- | :--- | :--- |
| `--pylot-bg` | Deep Midnight | `#0B1120` | `0x0884` | Primary dark background, boot screens, avatar canvas |
| `--pylot-surface` | Silicon Slate | `#1E293B` | `0x1947` | Chip body, elevated UI cards, panels |
| `--pylot-border` | Bevel Slate | `#334155` | `0x320A` | Chip highlight rim, subtle card borders, PCB traces |
| `--pylot-cyan` | Aviator Cyan | `#38BDF8` | `0x3DFF` | Visor lens, OTA signal, primary links & accents |
| `--pylot-gold` | Pin Amber | `#F59E0B` | `0xF4E1` | Aviator wings, IC pins, `OS` wordmark accent |
| `--pylot-gold-hi` | Wing Highlight | `#FBBF24` | `0xFDE4` | Wing leading-edge specular highlight, hover state |
| `--pylot-white` | Cloud White | `#F8FAFC` | `0xFFDF` | `Pylot` dark-mode wordmark, smile, specular reflection |

> On light backgrounds (`#FFFFFF` / `#F8FAFC`), use `#0B1120` for `"Pylot"`, `#D97706` for `"OS"`, and `#0284C7` for the OTA signal arcs to maintain WCAG AA contrast.

---

## Typography

- **Display / Wordmark:** `Plus Jakarta Sans` (ExtraBold / Bold) — geometric, crisp, friendly proportions.
- **UI & Documentation:** `Inter` (Regular / Medium / SemiBold).
- **Code, Pinouts & REPL:** `JetBrains Mono`.

---

## Asset Inventory (`docs/assets/brand/`)

| File | Dimensions / ViewBox | Intended Use |
| :--- | :--- | :--- |
| `pylotos-mark.svg` | `512×512` (transparent) | Master icon-only vector mark |
| `favicon.svg` | `64×64` (midnight badge) | Browser tab SVG favicon (dark & light tab safe) |
| `pylotos-lockup-dark.svg` | `920×260` (transparent) | Horizontal logo for dark UIs & docs |
| `pylotos-lockup-light.svg` | `920×260` (transparent) | Horizontal logo for light UIs & print |
| `pylotos-stacked-dark.svg` | `512×580` (transparent) | Vertical sticker / hero lockup |
| `pylotos-mono-white.svg` | `512×512` (transparent) | 1-color white mark (PCB silkscreen, dark watermark) |
| `pylotos-mono-black.svg` | `512×512` (transparent) | 1-color dark mark (laser engraving, print) |
| `readme-banner-dark.svg` | `1200×320` | Adaptive GitHub `README.md` dark hero |
| `readme-banner-light.svg` | `1200×320` | Adaptive GitHub `README.md` light hero |
| `github-avatar-512.png` | `512×512` PNG | GitHub Organization avatar (circular crop safe) |
| `social-preview-1280x640.png` | `1280×640` PNG | GitHub repository Social Preview & OpenGraph card |
| `favicon.ico` | `16/32/48 px` ICO | Legacy browser favicon bundle |
| `apple-touch-icon.png` | `180×180` PNG | iOS / macOS home-screen icon |
| `icon-192.png`, `icon-512.png` | `192×192`, `512×512` PNG | Web App Manifest / PWA icons |
| `boot-cardputer-240x135.png` | `240×135` PNG | M5Stack Cardputer / Cardputer ADV TFT boot splash |
| `boot-core2-320x240.png` | `320×240` PNG | M5Stack Core2 / CoreS3 TFT boot splash |

---

## Usage Rules

- **Clear space:** Maintain at least `15%` of the mark height as empty margin around the logo.
- **Icon-only at small sizes:** Never render the `PylotOS` wordmark at sizes below `96px` wide; use `pylotos-mark.svg` or `favicon.svg` instead.
- **Do not** stretch, skew, rotate, recolor outside the official palette, or add drop shadows that muddy small sizes.
- **Vendor neutrality:** PylotOS brand assets belong to the PylotOS project (MIT licensed for open-source community use). Do not combine third-party hardware trademarks (`M5Stack`, `Espressif`, `MicroPython`) into the PylotOS brand mark.
