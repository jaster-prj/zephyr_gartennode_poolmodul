/*
 * Copyright (c) 2026 Tobias Jaster
 *
 * SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-or-later
 */
#include "pool_model.h"

#include <math.h>
#include <stddef.h>

#define PH_OFFSET_POTENTIOMETER_OHMS 10000.0
#define PH_THRESHOLD_POTENTIOMETER_OHMS 10000.0
#define PH_GAIN_R1 2000.0
#define PH_GAIN_R2 1000.0
#define PH_REFERENCE_V 2.5
#define PH_R1L_OHMS 5100.0
#define ADC_REFERENCE_MV 3300.0

PoolSensorModel ph_model = {
	.ph = 7.0,
	.orp_mv = 0.0,
};

void pool_sensor_model_config_defaults(PoolSensorConfig *config)
{
	if (config == NULL) {
		return;
	}

	*config = (PoolSensorConfig) {
		.supply_v = 5.0,
		.ph_sensor = 59.16,
		.ph_r1h_ohms = 9200.0,
		.ph_rh2_ohms = 5100.0,
		.ph_adc_dev1_ohms = 5100.0,
		.ph_adc_dev2_ohms = 10000.0,
		.orp_adc_dev1_ohms = 5100.0,
		.orp_adc_dev2_ohms = 10000.0,
	};
}

int pool_sensor_model_config_valid(const PoolSensorConfig *config)
{
	return config != NULL &&
	       isfinite(config->supply_v) &&
	       isfinite(config->ph_sensor) &&
	       isfinite(config->ph_r1h_ohms) &&
	       isfinite(config->ph_rh2_ohms) &&
	       isfinite(config->ph_adc_dev1_ohms) &&
	       isfinite(config->ph_adc_dev2_ohms) &&
	       isfinite(config->orp_adc_dev1_ohms) &&
	       isfinite(config->orp_adc_dev2_ohms) &&
	       config->supply_v >= 0.1 && config->supply_v <= 12.0 &&
	       config->ph_r1h_ohms >= 0.0 && config->ph_r1h_ohms <= PH_OFFSET_POTENTIOMETER_OHMS &&
	       config->ph_rh2_ohms >= 1.0 && config->ph_rh2_ohms <= PH_THRESHOLD_POTENTIOMETER_OHMS &&
	       config->orp_adc_dev1_ohms >= 1.0 &&
	       config->orp_adc_dev1_ohms <= 1000000.0 &&
	       config->orp_adc_dev2_ohms >= 1.0 &&
	       config->orp_adc_dev2_ohms <= 1000000.0;
}

int pool_sensor_model_ph(const PoolSensorConfig *config, double ph, bool is_fluent,
			 PoolSensorOutput *output)
{
	double voltage;
	double adc_mv;

	if (!pool_sensor_model_config_valid(config) || output == NULL ||
	    !isfinite(ph)) {
		return -1;
	}

	if (is_fluent) {
		ph_model.ph = ph;
	}

	voltage = (1 + PH_GAIN_R1/PH_GAIN_R2) * (
		PH_REFERENCE_V * PH_R1L_OHMS / (config->ph_r1h_ohms + PH_R1L_OHMS) -
		(config->ph_sensor / 1000.0) * (ph_model.ph - 7.0));
	/* The op-amp is powered from 5 V and cannot output above its rail. */
	voltage = fmin(5.0, fmax(0.0, voltage));

	output->sensor_voltage_v = voltage;
	adc_mv = voltage * config->ph_adc_dev2_ohms /
		 (config->ph_adc_dev1_ohms + config->ph_adc_dev2_ohms) *
		 1000.0;
	output->adc_voltage_mv = (uint32_t)fmin(
		ADC_REFERENCE_MV, fmax(0.0, floor(adc_mv + 0.5)));
	return 0;
}

int pool_sensor_model_orp(const PoolSensorConfig *config, double orp_mv, bool is_fluent,
			  PoolSensorOutput *output)
{
	double voltage;
	double adc_mv;

	if (!pool_sensor_model_config_valid(config) || output == NULL ||
	    !isfinite(orp_mv)) {
		return -1;
	}

	if (is_fluent) {
		ph_model.orp_mv = orp_mv;
	}

	voltage = 2.5 - ph_model.orp_mv / 1000.0;
	voltage = fmin(5.0, fmax(0.0, voltage));
	output->sensor_voltage_v = voltage;
	adc_mv = voltage * config->orp_adc_dev2_ohms /
		 (config->orp_adc_dev1_ohms + config->orp_adc_dev2_ohms) * 1000.0;
	output->adc_voltage_mv = (uint32_t)floor(adc_mv + 0.5);
	return 0;
}
