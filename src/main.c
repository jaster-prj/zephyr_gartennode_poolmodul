/*
 * Copyright (c) 2019 Vestas Wind Systems A/S
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#if defined(CONFIG_BOARD_NATIVE_SIM)
#define _POSIX_C_SOURCE 200809L
#include <time.h>
#endif

#include <inttypes.h>
#include <zephyr/kernel.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/sys/reboot.h>
#include <zephyr/settings/settings.h>
#include <zephyr/drivers/sensor.h>
#include <zephyr/drivers/sensor/w1_sensor.h>
#include <zephyr/storage/flash_map.h>
#include <zephyr/sys/printk.h>
#include <canopennode.h>
#if defined(CONFIG_BOARD_NATIVE_SIM)
K_SEM_DEFINE(can_rx_wakeup, 0, 1);
static void native_sim_can_rx_wakeup(void)
{
	k_sem_give(&can_rx_wakeup);
}

static int64_t native_sim_monotonic_ms(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}
#endif
#include "watchdog.h"
#include "update_control.h"
#include "update_diagnostics.h"
#include "sensor.h"
#include "orp_measurement.h"
#include "ph_measurement.h"
#include "temperature_measurement.h"
#if defined(CONFIG_BOARD_NATIVE_SIM)
#include "native_sim_sensor.h"
#endif
#include "waterpump.h"
#include "peristaltic_pump.h"
#include "led.h"

#define LOG_LEVEL CONFIG_CANOPEN_LOG_LEVEL
#include <zephyr/logging/log.h>
LOG_MODULE_REGISTER(app);

static CO_SDO_abortCode_t odf_2102(CO_ODF_arg_t *odf_arg);
static CO_SDO_abortCode_t odf_2103(CO_ODF_arg_t *odf_arg);
static CO_SDO_abortCode_t odf_2108(CO_ODF_arg_t *odf_arg);
static CO_SDO_abortCode_t odf_2112(CO_ODF_arg_t *odf_arg);
static CO_SDO_abortCode_t odf_2118(CO_ODF_arg_t *odf_arg);

#define STORAGE_PARTITION	storage_partition
#define STORAGE_PARTITION_ID	PARTITION_ID(STORAGE_PARTITION)

#define CAN_INTERFACE DEVICE_DT_GET(DT_CHOSEN(zephyr_canbus))
#define CAN_BITRATE (DT_PROP_OR(DT_CHOSEN(zephyr_canbus), bitrate, \
					  DT_PROP_OR(DT_CHOSEN(zephyr_canbus), bus_speed, \
						     CONFIG_CAN_DEFAULT_BITRATE)) / 1000)


/**
 * @brief Watchdog callback function
 *
 * @param channel_id Watchdog channel ID
 * @param user_data Pointer to user data (thread ID)
 */
static void main_watchdog_callback(int channel_id, void *user_data)
{
    LOG_ERR("Watchdog channel %d callback, user data: %p",
        channel_id, k_thread_name_get((k_tid_t)user_data));
	sys_reboot(SYS_REBOOT_COLD);
}

/**
 * @brief Configure LED indicators pins and callbacks.
 *
 * This routine configures the GPIOs for the red and green LEDs (if
 * available).
 *
 * @param nmt CANopenNode NMT object.
 */
static void initialize()
{
	if (led_init() != 0) {
		LOG_ERR("LED initialization failed");
	}
#if defined(CONFIG_BOARD_NATIVE_SIM)
	/* Bind the virtual sensor IPC before the sensor thread reads its EEPROM ID. */
	if (native_sim_sensor_init() != 0) {
		LOG_ERR("Native-sim sensor model initialization failed");
	}
#endif
	if (sensor_init() != 0) {
		LOG_ERR("Sensor initialization failed");
	}
	if (waterpump_init() != 0) {
		LOG_ERR("Waterpump initialization failed");
	}
	if (peristaltic_pumps_init() != 0) {
		LOG_ERR("Peristaltic pump initialization failed");
	}
	// if (watchdog_init() != 0) {
	// 	LOG_ERR("Watchdog initialization failed");
	// }
}

/**
 * @brief Set sensor Enable
 *
 * @param odf_arg SDO argument structure.
 * @return SDO abort code.
 */
static CO_SDO_abortCode_t odf_2102(CO_ODF_arg_t *odf_arg)
{
	if (odf_arg->reading) {
		return CO_SDO_AB_NONE;
	}

	uint8_t value;

	if (odf_arg->data == NULL) {
		return CO_SDO_AB_GENERAL;
	}
	value = *odf_arg->data;
	
	int ret = sensor_enable(value);
	LOG_DBG("sensor_enable returned %d", ret);
	if (ret == 0 || ret == 1) {
		return CO_SDO_AB_NONE;
	}
	return CO_SDO_AB_GENERAL;
}

/**
 * @brief Set sensor period
 *
 * @param odf_arg SDO argument structure.
 * @return SDO abort code.
 */
static CO_SDO_abortCode_t odf_2103(CO_ODF_arg_t *odf_arg)
{
	if (odf_arg->reading) {
		return CO_SDO_AB_NONE;
	}
	if (odf_arg->data == NULL) {
		return CO_SDO_AB_GENERAL;
	}
	uint8_t value;
	value = *odf_arg->data;
	LOG_DBG("Set sensor period to %d ms", value);
	return CO_SDO_AB_NONE;
}

/**
 * @brief Set pH sample count
 *
 * This SDO allows updating the number of samples used for pH averaging.
 */
static CO_SDO_abortCode_t odf_2108(CO_ODF_arg_t *odf_arg)
{
	if (odf_arg->reading) {
		return CO_SDO_AB_NONE;
	}

	if (odf_arg->data == NULL) {
		return CO_SDO_AB_GENERAL;
	}

	uint8_t value = *odf_arg->data;

	if (value == 0) {
		LOG_ERR("Invalid pH sample count: 0");
		return CO_SDO_AB_GENERAL;
	}

	CO_LOCK_OD();
	OD_PHSamples = value;
	CO_UNLOCK_OD();

	int ret = ph_measurement_set_sample_count(value);
	LOG_DBG("ph_measurement_set_sample_count returned %d", ret);
	if (ret == 0) {
		return CO_SDO_AB_NONE;
	}
	return CO_SDO_AB_GENERAL;
}

/**
 * @brief Set orp sample count
 *
 * @param odf_arg SDO argument structure.
 * @return SDO abort code.
 */
static CO_SDO_abortCode_t odf_2112(CO_ODF_arg_t *odf_arg)
{
	if (odf_arg->reading) {
		return CO_SDO_AB_NONE;
	}

	if (odf_arg->data == NULL) {
		return CO_SDO_AB_GENERAL;
	}

	uint8_t value = *odf_arg->data;

	/* value represents the number of ORP samples to average */
	if (value == 0) {
		LOG_ERR("Invalid ORP sample count: 0");
		return CO_SDO_AB_GENERAL;
	}

	/* Update EEPROM value under OD lock */
	CO_LOCK_OD();
	OD_ORPSamples = value;
	CO_UNLOCK_OD();

	/* Ask ORP module to resize its sample buffer. This function uses
	 * an internal mutex to prevent races with measurements.
	 */
	int ret = orp_measurement_set_sample_count(value);
	LOG_DBG("orp_measurement_set_sample_count returned %d", ret);
	if (ret == 0) {
		return CO_SDO_AB_NONE;
	}
	return CO_SDO_AB_GENERAL;
}

static CO_SDO_abortCode_t odf_2118(CO_ODF_arg_t *odf_arg)
{
	if (odf_arg->reading) {
		return CO_SDO_AB_NONE;
	}
	if (odf_arg->data == NULL || odf_arg->dataLength != 1U ||
	    *odf_arg->data > 1U || odf_arg->subIndex < 1U || odf_arg->subIndex > 2U) {
		return CO_SDO_AB_GENERAL;
	}
	int err = peristaltic_pump_set(odf_arg->subIndex, *odf_arg->data != 0U);
	return err == 0 ? CO_SDO_AB_NONE : CO_SDO_AB_GENERAL;
}

/**
 * @brief Main application entry point.
 *
 * The main application thread is responsible for initializing the
 * CANopen stack and doing the non real-time processing.
 */
int main(void)
{
	CO_NMT_reset_cmd_t reset = CO_RESET_NOT;
	CO_ReturnError_t err;
	struct canopen_context can;
	uint16_t timeout;
	uint32_t elapsed;
	int64_t timestamp;
#if defined(CONFIG_BOARD_NATIVE_SIM)
	int64_t native_sim_last_process;
	bool native_sim_nmt_started;
#endif
	int task_id = -1;
#ifdef CONFIG_CANOPENNODE_STORAGE
	int ret;
#endif /* CONFIG_CANOPENNODE_STORAGE */
	can.dev = CAN_INTERFACE;
	if (!device_is_ready(can.dev)) {
		LOG_ERR("CAN interface not ready");
		return 0;
	}

#ifdef CONFIG_CANOPENNODE_STORAGE
	LOG_INF("Initializing settings subsystem\n");
	ret = settings_subsys_init();
	if (ret) {
		LOG_ERR("failed to initialize settings subsystem (err = %d)",
			ret);
		int error = 0;
		const struct flash_area *storage = NULL;
		// Open the partition
		error = flash_area_open(PARTITION_ID(storage_partition), &storage);
		if (error < 0) {
			return error;
		}

		// Erase the first sector (e.g., 4KB)
		error = flash_area_erase(storage, 0, PARTITION_SIZE(storage_partition));
		if (error < 0) {
			return error;
		}
		sys_reboot(SYS_REBOOT_COLD);
	}

	ret = settings_load();
	if (ret) {
		LOG_ERR("failed to load settings (err = %d)", ret);
		return 0;
	}
#endif /* CONFIG_CANOPENNODE_STORAGE */

	OD_powerOnCounter++;

	//task_id = watchdog_add(2000, main_watchdog_callback, NULL);
	if (task_id < 0) {
		LOG_ERR("Failed to add watchdog channel");
	}

	while (reset != CO_RESET_APP) {
		elapsed =  0U; /* milliseconds */
#if defined(CONFIG_BOARD_NATIVE_SIM)
		native_sim_nmt_started = false;
#endif

		LOG_INF("CANopen stack initialize");
		err = CO_init(&can, CONFIG_CANOPEN_NODE_ID, CAN_BITRATE);
		if (err != CO_ERROR_NO) {
			LOG_ERR("CO_init failed (err = %d)", err);
			return 0;
		}
		LOG_INF("CANopen stack initialized");
#if !defined(CONFIG_BOARD_NATIVE_SIM)
		CO_NMT_setInternalState(CO->NMT, CO_NMT_OPERATIONAL);
		CO->NMT->HBproducerTimer = 0U;
#endif

#ifdef CONFIG_CANOPENNODE_STORAGE
		canopen_storage_attach(CO->SDO[0], CO->em);
#endif /* CONFIG_CANOPENNODE_STORAGE */

		initialize();
		led_configure(CO->NMT);
		CO_OD_configure(CO->SDO[0], OD_2102_sensorEnable,
				odf_2102, NULL, 0U, 0U);
		CO_OD_configure(CO->SDO[0], OD_2103_sensorPeriode,
				odf_2103, NULL, 0U, 0U);
		CO_OD_configure(CO->SDO[0], OD_2108_PHSamples,
				odf_2108, NULL, 0U, 0U);
		CO_OD_configure(CO->SDO[0], OD_2112_ORPSamples,
				odf_2112, NULL, 0U, 0U);
		CO_OD_configure(CO->SDO[0], OD_2118_peristalticPumpEnable,
				odf_2118, NULL, 0U, 0U);

		if (IS_ENABLED(CONFIG_CANOPENNODE_PROGRAM_DOWNLOAD)) {
			canopen_program_download_attach(CO->NMT, CO->SDO[0],
							CO->em);
			pool_update_control_attach(CO->SDO[0]);
#if defined(CONFIG_POOL_UPDATE_DIAGNOSTICS)
			pool_update_diagnostics_attach(CO->SDO[0]);
#endif
		}

		sensor_enable(OD_sensorEnable);

#if defined(CONFIG_BOARD_NATIVE_SIM)
		canopen_set_rxmsg_callback(native_sim_can_rx_wakeup);
#endif
		CO_CANsetNormalMode(CO->CANmodule[0]);
		struct sCO_OD_EEPROM eeprom_old = CO_OD_EEPROM;
#if defined(CONFIG_BOARD_NATIVE_SIM)
		native_sim_last_process = native_sim_monotonic_ms();
#endif

		while (true) {
			timeout = 1U; /* default timeout in milliseconds */
			timestamp = k_uptime_get();
#if defined(CONFIG_BOARD_NATIVE_SIM)
			/* UDP and simulator scheduling need not advance kernel uptime. */
			int64_t now_ms = native_sim_monotonic_ms();
			uint32_t elapsed_ms = (uint32_t)(now_ms - native_sim_last_process);

			elapsed = elapsed_ms;
			if (elapsed_ms > 0U) {
				native_sim_last_process = now_ms;
			}
#endif
			reset = CO_process(CO, (uint16_t)elapsed, &timeout);

#if defined(CONFIG_BOARD_NATIVE_SIM)
			if (!native_sim_nmt_started) {
				/* CO_process emits boot-up before the Operational heartbeat. */
				CO_NMT_setInternalState(CO->NMT, CO_NMT_OPERATIONAL);
				CO->NMT->HBproducerTimer = OD_producerHeartbeatTime;
				reset = CO_process(CO, 0U, &timeout);
				native_sim_nmt_started = true;
				LOG_INF("Native-sim CANopen node entered OPERATIONAL");
			}
			int sensor_updates = native_sim_sensor_process();
			if (sensor_updates > 0 && OD_sensorEnable != 0U) {
				/* Apply emulated input immediately; the sensor thread continues periodic sampling. */
				(void)ph_measurement_read();
				(void)orp_measurement_read();
				(void)temperature_measurement_read();
				sensor_wakeup();
			}
#endif

			if (reset != CO_RESET_NOT) {
				break;
			}

			if (timeout > 0) {
				sensor_process();
				waterpump_process();
				peristaltic_pumps_process();
#ifdef CONFIG_CANOPENNODE_STORAGE
				ret = memcmp(&eeprom_old, &CO_OD_EEPROM, sizeof(CO_OD_EEPROM));
				if (ret != 0) {
					LOG_DBG("EEPROM changed, saving to flash");
					memcpy(&eeprom_old, &CO_OD_EEPROM, sizeof(CO_OD_EEPROM));
					ret = canopen_storage_save(
						CANOPEN_STORAGE_EEPROM);
					if (ret) {
						LOG_ERR("failed to save EEPROM");
					}
				}

#endif /* CONFIG_CANOPENNODE_STORAGE */
				if (task_id >= 0) {
					int ret = watchdog_feed(task_id);
					if (ret != 0) {
						LOG_ERR("Failed to feed watchdog channel %d: %d", task_id, ret);
					}
				}
				/*
				 * Try to sleep for as long as the
				 * stack requested and calculate the
				 * exact time elapsed.
				 */
#if defined(CONFIG_BOARD_NATIVE_SIM)
				/* Bound the wait so sensor IPC and actor feedback keep running. */
				(void)k_sem_take(&can_rx_wakeup, K_MSEC(MIN(timeout, 1U)));
#else
				k_sleep(K_MSEC(timeout));
#endif
				elapsed = (uint32_t)k_uptime_delta(&timestamp);
			} else {
				/*
				 * Do not sleep, more processing to be
				 * done by the stack.
				 */
				elapsed = 0U;
#if defined(CONFIG_BOARD_NATIVE_SIM)
				k_sleep(K_MSEC(1));
#endif
			}
		}

		sensor_enable(false);

		if (reset == CO_RESET_COMM) {
			LOG_INF("Resetting communication");
		}
	}
	if (task_id >= 0) {
		int ret = watchdog_delete(task_id);
		if (ret != 0) {
			LOG_ERR("Failed to delete watchdog channel %d: %d", task_id, ret);
		}
	}

	LOG_INF("Resetting device");

	CO_delete(&can);
	sys_reboot(SYS_REBOOT_COLD);
}
