/*
 * Poolmodule PH-4502C and ORP input behavior for GartenNode QEMU.
 *
 * MQTT/environment values and node configuration enter through QMP. The
 * device translates them to the electrical ADC input used by the firmware.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <math.h>

#include "pool_model.h"
#include "qemu/bitops.h"
#include "qemu/error-report.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qobject/qdict.h"
#include "qobject/qjson.h"
#include "qobject/qnum.h"
#include "qobject/qobject.h"
#include "qom/object.h"
#include "qom/object_interfaces.h"

static void pool_qobject_unref(QObject *obj)
{
    qobject_unref(obj);
}

G_DEFINE_AUTOPTR_CLEANUP_FUNC(QObject, pool_qobject_unref)

#define TYPE_GARTENNODE_POOLMODULE_BEHAVIOR "gartennode-poolmodule-behavior"
OBJECT_DECLARE_SIMPLE_TYPE(PoolmoduleBehavior, GARTENNODE_POOLMODULE_BEHAVIOR)

struct PoolmoduleBehavior {
    Object parent_obj;
    double environment_ph;
    double environment_orp_mv;
    double supply_v;
    double ph1_ohms;
    double ph2_ohms;
    double orp_top_ohms;
    double orp_bottom_ohms;
    double ph_sensor_voltage_v;
    double orp_sensor_voltage_v;
    uint32_t ph_adc_mv;
    uint32_t orp_adc_mv;
    char *node_configuration;
};

static void set_adc_input(const char *channel, uint32_t value)
{
    Object *adc = object_resolve_path("/machine/soc/adc1", NULL);

    if (!adc) {
        error_report("Poolmodule behavior could not resolve ADC1");
        return;
    }
    g_autofree char *property = g_strdup_printf("input-mv-%s", channel);
    object_property_set_uint(adc, property, value, &error_abort);
}

static bool pool_waterpump_running(void)
{
    Object *gpio = object_resolve_path("/machine/soc/gpioa", NULL);
    uint32_t mode, output;

    if (!gpio) {
        return false;
    }
    mode = object_property_get_uint(gpio, "mode-state", &error_abort);
    output = object_property_get_uint(gpio, "output-state", &error_abort);
    return ((mode >> 2) & 3) == 1 && (output & BIT(1));
}

static void poolmodule_update(PoolmoduleBehavior *s)
{
    PoolSensorConfig config = {
        .supply_v = s->supply_v,
        .ph_sensor = 59.16,
        .ph_r1h_ohms = s->ph1_ohms,
        .ph_rh2_ohms = s->ph2_ohms,
        .ph_adc_dev1_ohms = 5100.0,
        .ph_adc_dev2_ohms = 10000.0,
        .orp_adc_dev1_ohms = s->orp_top_ohms,
        .orp_adc_dev2_ohms = s->orp_bottom_ohms,
    };
    PoolSensorOutput ph, orp;
    bool is_fluent = pool_waterpump_running();

    if (pool_sensor_model_ph(&config, s->environment_ph, is_fluent, &ph) != 0 ||
        pool_sensor_model_orp(&config, s->environment_orp_mv, is_fluent, &orp) != 0) {
        return;
    }
    s->ph_sensor_voltage_v = ph.sensor_voltage_v;
    s->ph_adc_mv = ph.adc_voltage_mv;
    s->orp_sensor_voltage_v = orp.sensor_voltage_v;
    s->orp_adc_mv = orp.adc_voltage_mv;
    set_adc_input("7", s->ph_adc_mv);
    set_adc_input("8", s->orp_adc_mv);
}

static void pool_set_number(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    double value;
    double *target = (double *)((char *)s + (uintptr_t)opaque);

    if (!visit_type_number(v, name, &value, errp)) {
        return;
    }
    if (!isfinite(value)) {
        error_setg(errp, "%s must be finite", name);
        return;
    }
    *target = value;
    poolmodule_update(s);
}

static void pool_get_number(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    double *value = (double *)((char *)s + (uintptr_t)opaque);

    visit_type_number(v, name, value, errp);
}

static void pool_add_number(Object *obj, const char *name, size_t offset)
{
    object_property_add(obj, name, "number", pool_get_number,
                        pool_set_number, NULL, (void *)(uintptr_t)offset);
}

static void pool_get_ph_adc(Object *obj, Visitor *v, const char *name,
                            void *opaque, Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    uint32_t value = s->ph_adc_mv;

    visit_type_uint32(v, name, &value, errp);
}

static void pool_get_orp_adc(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    uint32_t value = s->orp_adc_mv;

    visit_type_uint32(v, name, &value, errp);
}

static void pool_get_ph_voltage(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    double value = s->ph_sensor_voltage_v;

    visit_type_number(v, name, &value, errp);
}

static void pool_get_orp_voltage(Object *obj, Visitor *v, const char *name,
                                 void *opaque, Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    double value = s->orp_sensor_voltage_v;

    visit_type_number(v, name, &value, errp);
}

static bool pool_config_number(QDict *config, const char *key,
                              double *destination, Error **errp)
{
    QObject *value = qdict_get(config, key);

    if (!value || qobject_type(value) == QTYPE_QNULL) {
        return true;
    }
    if (qobject_type(value) != QTYPE_QNUM) {
        error_setg(errp, "node_configuration.%s must be numeric", key);
        return false;
    }
    *destination = qnum_get_double(qobject_to(QNum, value));
    if (!isfinite(*destination)) {
        error_setg(errp, "node_configuration.%s must be finite", key);
        return false;
    }
    return true;
}

static void pool_set_node_configuration(Object *obj, Visitor *v,
                                        const char *name, void *opaque,
                                        Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    g_autofree char *json = NULL;
    g_autoptr(QObject) parsed = NULL;
    PoolmoduleBehavior candidate = *s;
    QDict *config;

    if (!visit_type_str(v, name, &json, errp)) {
        return;
    }
    parsed = qobject_from_json(json, errp);
    if (!parsed) {
        return;
    }
    if (qobject_type(parsed) != QTYPE_QDICT) {
        error_setg(errp, "node_configuration must be a JSON object");
        return;
    }
    config = qobject_to(QDict, parsed);
#define CONFIG_NUMBER(json_key, field) \
    if (!pool_config_number(config, json_key, &candidate.field, errp)) { \
        return; \
    }
    CONFIG_NUMBER("circuit_supply_voltage_v", supply_v)
    CONFIG_NUMBER("offset_resistor_ph1_ohms", ph1_ohms)
    CONFIG_NUMBER("ph_r1h_ohms", ph1_ohms)
    CONFIG_NUMBER("gain_resistor_ph2_ohms", ph2_ohms)
    CONFIG_NUMBER("orp_divider_top_resistor_ohms", orp_top_ohms)
    CONFIG_NUMBER("orp_divider_bottom_resistor_ohms", orp_bottom_ohms)
#undef CONFIG_NUMBER

    if (candidate.supply_v < 0.1 || candidate.supply_v > 12.0 ||
        candidate.ph1_ohms < 0.0 || candidate.ph1_ohms > 10000.0 ||
        candidate.ph2_ohms < 1.0 || candidate.ph2_ohms > 10000.0 ||
        candidate.orp_top_ohms < 1.0 || candidate.orp_top_ohms > 1000000.0 ||
        candidate.orp_bottom_ohms < 1.0 ||
        candidate.orp_bottom_ohms > 1000000.0) {
        error_setg(errp, "node_configuration contains out-of-range values");
        return;
    }
    s->supply_v = candidate.supply_v;
    s->ph1_ohms = candidate.ph1_ohms;
    s->ph2_ohms = candidate.ph2_ohms;
    s->orp_top_ohms = candidate.orp_top_ohms;
    s->orp_bottom_ohms = candidate.orp_bottom_ohms;
    g_free(s->node_configuration);
    s->node_configuration = g_strdup(json);
    poolmodule_update(s);
}

static void pool_get_node_configuration(Object *obj, Visitor *v,
                                        const char *name, void *opaque,
                                        Error **errp)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);
    char *value = g_strdup(s->node_configuration ?: "{}");

    visit_type_str(v, name, &value, errp);
    g_free(value);
}

static void pool_get_peristaltic1_running(Object *obj, Visitor *v,
                                          const char *name, void *opaque,
                                          Error **errp)
{
    Object *gpio = object_resolve_path("/machine/soc/gpioa", NULL);
    uint32_t mode, output;
    bool running;

    if (!gpio) {
        error_setg(errp, "Poolmodule GPIOB is not available");
        return;
    }
    mode = object_property_get_uint(gpio, "mode-state", errp);
    output = object_property_get_uint(gpio, "output-state", errp);
    running = ((mode >> 12) & 3) == 1 && (output & BIT(6));
    visit_type_bool(v, name, &running, errp);
}

static void pool_get_peristaltic2_running(Object *obj, Visitor *v,
                                          const char *name, void *opaque,
                                          Error **errp)
{
    Object *gpio = object_resolve_path("/machine/soc/gpioa", NULL);
    uint32_t mode, output;
    bool running;

    if (!gpio) {
        error_setg(errp, "Poolmodule GPIOB is not available");
        return;
    }
    mode = object_property_get_uint(gpio, "mode-state", errp);
    output = object_property_get_uint(gpio, "output-state", errp);
    running = ((mode >> 14) & 3) == 1 && (output & BIT(7));
    visit_type_bool(v, name, &running, errp);
}

static void poolmodule_complete(UserCreatable *uc, Error **errp)
{
    poolmodule_update(GARTENNODE_POOLMODULE_BEHAVIOR(uc));
}

static void poolmodule_init(Object *obj)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);

    s->environment_ph = 7.0;
    s->environment_orp_mv = 0.0;
    s->supply_v = 5.0;
    s->ph1_ohms = 9200.0;
    s->ph2_ohms = 10000.0;
    s->orp_top_ohms = 5100.0;
    s->orp_bottom_ohms = 10000.0;
    s->node_configuration = g_strdup("{}");
    pool_add_number(obj, "environment-ph",
                    offsetof(PoolmoduleBehavior, environment_ph));
    pool_add_number(obj, "environment-orp-mv",
                    offsetof(PoolmoduleBehavior, environment_orp_mv));
    pool_add_number(obj, "circuit-supply-voltage-v",
                    offsetof(PoolmoduleBehavior, supply_v));
    pool_add_number(obj, "offset-resistor-ph1-ohms",
                    offsetof(PoolmoduleBehavior, ph1_ohms));
    pool_add_number(obj, "gain-resistor-ph2-ohms",
                    offsetof(PoolmoduleBehavior, ph2_ohms));
    pool_add_number(obj, "orp-divider-top-resistor-ohms",
                    offsetof(PoolmoduleBehavior, orp_top_ohms));
    pool_add_number(obj, "orp-divider-bottom-resistor-ohms",
                    offsetof(PoolmoduleBehavior, orp_bottom_ohms));
    object_property_add(obj, "ph-adc-mv", "uint32", pool_get_ph_adc,
                        NULL, NULL, NULL);
    object_property_add(obj, "orp-adc-mv", "uint32", pool_get_orp_adc,
                        NULL, NULL, NULL);
    object_property_add(obj, "sensor-voltage-ph", "number", pool_get_ph_voltage,
                        NULL, NULL, NULL);
    object_property_add(obj, "sensor-voltage-orp", "number", pool_get_orp_voltage,
                        NULL, NULL, NULL);
    object_property_add(obj, "actor-peristaltic1-running", "bool",
                        pool_get_peristaltic1_running, NULL, NULL, NULL);
    object_property_add(obj, "actor-peristaltic2-running", "bool",
                        pool_get_peristaltic2_running, NULL, NULL, NULL);
    object_property_add(obj, "node-configuration", "str",
                        pool_get_node_configuration,
                        pool_set_node_configuration, NULL, NULL);
}

static void poolmodule_class_init(ObjectClass *oc, const void *data)
{
    UserCreatableClass *ucc = USER_CREATABLE_CLASS(oc);

    ucc->complete = poolmodule_complete;
}

static void poolmodule_finalize(Object *obj)
{
    PoolmoduleBehavior *s = GARTENNODE_POOLMODULE_BEHAVIOR(obj);

    g_free(s->node_configuration);
}

static const TypeInfo poolmodule_behavior_type = {
    .name = TYPE_GARTENNODE_POOLMODULE_BEHAVIOR,
    .parent = TYPE_OBJECT,
    .instance_size = sizeof(PoolmoduleBehavior),
    .instance_init = poolmodule_init,
    .instance_finalize = poolmodule_finalize,
    .class_init = poolmodule_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { TYPE_USER_CREATABLE },
        { }
    }
};

static void poolmodule_behavior_register_types(void)
{
    type_register_static(&poolmodule_behavior_type);
}

type_init(poolmodule_behavior_register_types)
