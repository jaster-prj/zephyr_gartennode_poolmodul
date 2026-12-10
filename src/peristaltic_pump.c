#include "peristaltic_pump.h"

#include <errno.h>
#include <string.h>

#include <zephyr/drivers/gpio.h>
#include <zephyr/logging/log.h>
#include <zephyr/sys/util.h>

#include "canopennode.h"
#if defined(CONFIG_BOARD_NATIVE_SIM)
#include "native_sim_sensor.h"
#endif

LOG_MODULE_REGISTER(peristaltic_pump, CONFIG_CANOPEN_LOG_LEVEL);

static const struct gpio_dt_spec pump_switches[] = {
	GPIO_DT_SPEC_GET_OR(DT_NODELABEL(peristaltic1_sw), gpios, {0}),
	GPIO_DT_SPEC_GET_OR(DT_NODELABEL(peristaltic2_sw), gpios, {0}),
};

#if defined(CONFIG_BOARD_NATIVE_SIM)
static bool reported;
static uint8_t last_levels[ARRAY_SIZE(pump_switches)];
#endif

int peristaltic_pumps_init(void)
{
	for (size_t i = 0; i < ARRAY_SIZE(pump_switches); i++) {
		if (!gpio_is_ready_dt(&pump_switches[i])) {
			LOG_ERR("Peristaltic pump %u GPIO port is not ready", (unsigned int)(i + 1));
			return -ENODEV;
		}
		int err = gpio_pin_configure_dt(&pump_switches[i], GPIO_OUTPUT_INACTIVE);
		if (err != 0) {
			LOG_ERR("Configuring peristaltic pump %u GPIO failed: %d",
				(unsigned int)(i + 1), err);
			return err;
		}
	}
#if defined(CONFIG_BOARD_NATIVE_SIM)
	reported = false;
	memset(last_levels, 0xff, sizeof(last_levels));
#endif
	return 0;
}

int peristaltic_pump_set(uint8_t subindex, bool running)
{
	if (subindex < 1 || subindex > ARRAY_SIZE(pump_switches)) {
		return -EINVAL;
	}
	int err = gpio_pin_set_dt(&pump_switches[subindex - 1], running ? 1 : 0);
	if (err != 0) {
		LOG_ERR("Setting peristaltic pump %u GPIO failed: %d",
			(unsigned int)subindex, err);
		return err;
	}
#if defined(CONFIG_BOARD_NATIVE_SIM)
	reported = false;
#endif
	return 0;
}

int peristaltic_pumps_process(void)
{
#if defined(CONFIG_BOARD_NATIVE_SIM)
	uint8_t levels[ARRAY_SIZE(pump_switches)];

	for (size_t i = 0; i < ARRAY_SIZE(pump_switches); i++) {
		int value = gpio_pin_get_dt(&pump_switches[i]);
		if (value < 0) {
			return value;
		}
		levels[i] = value ? 1U : 0U;
	}
	if (!reported || memcmp(levels, last_levels, sizeof(levels)) != 0) {
		if (native_sim_sensor_publish_state("/state/gpio/peristaltic",
						   levels, sizeof(levels)) == 0) {
			memcpy(last_levels, levels, sizeof(levels));
			reported = true;
		}
	}
#endif
	return 0;
}
