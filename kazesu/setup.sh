#!/bin/bash
# Fetch the pinned KazeSU driver, add SUSFS support and link it into the tree.
set -e
TOP="$(cd "$(dirname "$0")/.." && pwd)"
cd "$TOP"
REV="$(cat kazesu/KAZESU_REV)"
rm -rf KernelSU drivers/kernelsu
git clone https://github.com/KazeSU/KazeSU KernelSU
git -C KernelSU checkout -q "$REV"
python3 kazesu/apply.py KernelSU/kernel
ln -s ../KernelSU/kernel drivers/kernelsu
grep -q 'kernelsu/' drivers/Makefile || printf 'obj-$(CONFIG_KSU) += kernelsu/\n' >> drivers/Makefile
grep -q 'drivers/kernelsu/Kconfig' drivers/Kconfig || sed -i '/^endmenu/i source "drivers/kernelsu/Kconfig"' drivers/Kconfig
