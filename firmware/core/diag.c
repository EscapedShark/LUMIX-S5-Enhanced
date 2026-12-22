#include "diag.h"

const char k_build[24] = BUILD_ID;

void diag_start(void) {
    diag = (Diag){ .magic = DIAG_MAGIC, .bytes = sizeof(Diag) };
    for (uint32_t i = 0; i < sizeof(k_build); ++i) diag.build[i] = k_build[i];
}
