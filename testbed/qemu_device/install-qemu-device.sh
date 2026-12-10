#!/usr/bin/env bash
set -euo pipefail

qemu_source="${1:?usage: install-qemu-device.sh QEMU_SOURCE_DIR}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
device_source="$script_dir/poolmodule_behavior.c"
model_dir="$script_dir/../pool_model"
device_target="$qemu_source/backends/gartennode_poolmodule_behavior.c"
model_target="$qemu_source/backends/gartennode_pool_model.c"
meson_file="$qemu_source/backends/meson.build"
qom_schema="$qemu_source/qapi/qom.json"

[[ -f "$qemu_source/meson.build" && -f "$meson_file" && -f "$qom_schema" ]] || {
  echo "Not a QEMU source tree: $qemu_source" >&2
  exit 1
}

cp "$device_source" "$device_target"
cp "$model_dir/pool_model.c" "$model_target"
cp "$model_dir/pool_model.h" "$qemu_source/backends/pool_model.h"
grep -q "gartennode_poolmodule_behavior.c" "$meson_file" || \
  sed -i "/^), numa])/a system_ss.add(files('gartennode_poolmodule_behavior.c'))" "$meson_file"
grep -q "gartennode_pool_model.c" "$meson_file" || \
  sed -i "/^), numa])/a system_ss.add(files('gartennode_pool_model.c'))" "$meson_file"

python3 - "$qom_schema" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
qom_type = "gartennode-poolmodule-behavior"
struct_name = "GartenNodePoolmoduleBehaviorProperties"

if f"'{qom_type}'," not in text:
    marker = "    'filter-buffer',"
    if marker not in text:
        raise SystemExit(f"QEMU ObjectType enum layout not recognized: {path}")
    text = text.replace(marker, f"    '{qom_type}',\n" + marker, 1)

if f"'{qom_type}':" not in text:
    marker = "      'filter-buffer':"
    if marker not in text:
        raise SystemExit(f"QEMU QOM schema layout not recognized: {path}")
    text = text.replace(
        marker, f"      '{qom_type}': '{struct_name}',\n" + marker, 1
    )

marker = "##\n# @ObjectOptions:"
definition = f"""##
# @{struct_name}:
#
# Configuration for the pool module sensor behavior model.
#
# @node-configuration: JSON physical circuit configuration.
##
{{ 'struct': '{struct_name}',
   'data': {{
       '*node-configuration': 'str'
   }} }}

"""
if marker not in text:
    raise SystemExit(f"QEMU ObjectOptions marker not found: {path}")
begin = text.find(f"##\n# @{struct_name}:")
if begin >= 0:
    end = text.index(marker, begin)
    text = text[:begin] + definition + text[end:]
else:
    text = text.replace(marker, definition + marker, 1)
path.write_text(text, encoding="utf-8")
PY
