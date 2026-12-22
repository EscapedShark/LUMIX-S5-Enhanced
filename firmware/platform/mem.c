/* 编译器可能为结构体复制和清零生成的调用。 */
#include "defs.h"

void *memcpy(void *to, const void *from, size_t n);
void *memset(void *to, int value, size_t n);
void __aeabi_memcpy(void *to, const void *from, size_t n);
void __aeabi_memcpy4(void *to, const void *from, size_t n);
void __aeabi_memcpy8(void *to, const void *from, size_t n);
void __aeabi_memset(void *to, size_t n, int value);
void __aeabi_memset4(void *to, size_t n, int value);
void __aeabi_memset8(void *to, size_t n, int value);
void __aeabi_memclr(void *to, size_t n);
void __aeabi_memclr4(void *to, size_t n);
void __aeabi_memclr8(void *to, size_t n);

#define USED __attribute__((used))
typedef uint32_t __attribute__((may_alias)) word;

USED void *memcpy(void *to, const void *from, size_t n) {
    uint8_t *d = to;
    const uint8_t *s = from;
    if ((((uintptr_t)d | (uintptr_t)s) & 3u) == 0u)
        for (; n >= 4u; n -= 4u, d += 4, s += 4) *(word *)(void *)d = *(const word *)(const void *)s;
    while (n--) *d++ = *s++;
    return to;
}

USED void *memset(void *to, int value, size_t n) {
    uint8_t *d = to;
    uint32_t w = (uint8_t)value * 0x01010101u;
    for (; n && ((uintptr_t)d & 3u); --n) *d++ = (uint8_t)value;
    for (; n >= 4u; n -= 4u, d += 4) *(word *)(void *)d = w;
    while (n--) *d++ = (uint8_t)value;
    return to;
}

USED void __aeabi_memcpy(void *to, const void *from, size_t n) { memcpy(to, from, n); }
USED void __aeabi_memcpy4(void *to, const void *from, size_t n) { memcpy(to, from, n); }
USED void __aeabi_memcpy8(void *to, const void *from, size_t n) { memcpy(to, from, n); }
USED void __aeabi_memset(void *to, size_t n, int value) { memset(to, value, n); }
USED void __aeabi_memset4(void *to, size_t n, int value) { memset(to, value, n); }
USED void __aeabi_memset8(void *to, size_t n, int value) { memset(to, value, n); }
USED void __aeabi_memclr(void *to, size_t n) { memset(to, 0, n); }
USED void __aeabi_memclr4(void *to, size_t n) { memset(to, 0, n); }
USED void __aeabi_memclr8(void *to, size_t n) { memset(to, 0, n); }
