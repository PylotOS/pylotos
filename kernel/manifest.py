# PylotOS frozen MicroPython manifest

include("$(PORT_DIR)/boards/manifest.py")

# Freeze the PylotOS system package into firmware ROM
package("pylot", base_path=".")
