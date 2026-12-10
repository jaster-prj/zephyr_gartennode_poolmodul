# Production firmware tests under GartenNode QEMU

The pool production-firmware tests live in `testbed/qemu_tests` and run the
real STM32-target ELF against the shared GartenNode QEMU model. They exercise
the production CANopen SDO and sensor acquisition paths for pH, ORP, and
DS18B20 temperature.

![Poolmodule QEMU production test environment](poolmodule-qemu-test-environment.svg)

Build the firmware in the Zephyr development container. If the application
configuration references the private signing key, mount the key at the path
expected by that workspace; never add the key to this repository:

```sh
docker run --rm \
  -v "$PWD:/workspace/application" \
  -v /path/to/gartennode.pem:/workspace/bootloader/mcuboot/gartennode.pem:ro \
  -w /workspace ghcr.io/jaster-prj/devcontainer-zephyr:latest \
  /opt/venv/bin/west build -p always -b gartennode application \
    --build-dir application/build/gartennode-qemu
```

Run only the pool production tests (not the QEMU model test suite):

```sh
QEMU_SYSTEM_ARM=../zephyr_gartennode_qemu/build/qemu-system-arm \
GARTENNODE_FIRMWARE="$PWD/build/gartennode-qemu/zephyr/zephyr.elf" \
python3 -m unittest discover -s testbed/qemu_tests \
  -p 'test_production*.py' -v
```

The defaults use pool node ID 9 and the production boot-vector offset
`0x10400`. Override `GARTENNODE_NODE_ID` or
`GARTENNODE_BOOT_VECTOR_OFFSET` if testing a differently configured image.
