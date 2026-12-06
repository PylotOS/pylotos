# PylotOS 4 MiB frozen MicroPython manifest (mpy-cross -O3: strips line-number tables & asserts)
# Saves ~13.9 KiB of Flash .rodata on 4 MiB boards with zero functional loss (0 asserts in frozen code).

include("$(PORT_DIR)/boards/manifest.py")

# Freeze the PylotOS system package and external pylotos-sdk UI + wireless/wired helpers into ROM
package("pylotos", base_path=".", opt=3)
package("pylotos/ui", base_path="../libs/pylotos-sdk/src", opt=3)
module("pylotos/wireless.py", base_path="../libs/pylotos-sdk/src", opt=3)
module("pylotos/wired.py", base_path="../libs/pylotos-sdk/src", opt=3)
module("main.py", base_path=".", opt=3)
