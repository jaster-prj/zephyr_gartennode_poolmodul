/*
 * Copyright (c) 2026 Tobias Jaster
 *
 * SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-or-later
 */
#ifndef GARTENNODE_POOL_MODEL_H
#define GARTENNODE_POOL_MODEL_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
	double ph;
	double orp_mv;
} PoolSensorModel;

typedef struct {
	double supply_v;
	double ph_sensor;
	double ph_r1h_ohms;
	double ph_rh2_ohms;
	double ph_adc_dev1_ohms;
	double ph_adc_dev2_ohms;
	double orp_adc_dev1_ohms;
	double orp_adc_dev2_ohms;
} PoolSensorConfig;

typedef struct {
	double sensor_voltage_v;
	uint32_t adc_voltage_mv;
} PoolSensorOutput;

void pool_sensor_model_config_defaults(PoolSensorConfig *config);
int pool_sensor_model_config_valid(const PoolSensorConfig *config);
int pool_sensor_model_ph(const PoolSensorConfig *config, double ph, bool is_fluent,
			 PoolSensorOutput *output);
int pool_sensor_model_orp(const PoolSensorConfig *config, double orp_mv, bool is_fluent,
			  PoolSensorOutput *output);

#ifdef __cplusplus
}
#endif

#endif
