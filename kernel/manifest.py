# PylotOS frozen MicroPython manifest

include("$(PORT_DIR)/boards/manifest.py")

# Freeze the PylotOS system package and post-USB startup entrypoint into ROM
package("pylotos", base_path=".")
module("main.py", base_path=".")
