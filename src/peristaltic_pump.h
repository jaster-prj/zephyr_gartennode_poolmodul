#ifndef PERISTALTIC_PUMP_H
#define PERISTALTIC_PUMP_H

#include <stdbool.h>
#include <stdint.h>

int peristaltic_pumps_init(void);
int peristaltic_pump_set(uint8_t subindex, bool running);
int peristaltic_pumps_process(void);

#endif
