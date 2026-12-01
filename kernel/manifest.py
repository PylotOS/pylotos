# PylotOS frozen MicroPython manifest

include("$(PORT_DIR)/boards/manifest.py")

# Freeze the PylotOS system package and external pylotos-sdk UI + wireless/wired helpers into ROM
package("pylotos", base_path=".")
package("pylotos/ui", base_path="../libs/pylotos-sdk/src")
module("pylotos/wireless.py", base_path="../libs/pylotos-sdk/src")
module("pylotos/wired.py", base_path="../libs/pylotos-sdk/src")
module("main.py", base_path=".")
