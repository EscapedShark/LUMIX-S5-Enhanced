#pragma once
/* 拼接与比较短文本。 */
#include "defs.h"

typedef struct {
    char *to;
    uint32_t room, used;    /* 总是留一个字节给结尾的 0；放不下的部分丢掉 */
} Text;

static inline void text_add(Text *t, const char *s) {
    while (*s && t->used + 1u < t->room) t->to[t->used++] = *s++;
    t->to[t->used] = 0;
}

static inline void text_number(Text *t, uint32_t n) {
    char digits[11];
    uint32_t at = sizeof(digits) - 1u;
    digits[at] = 0;
    do digits[--at] = (char)('0' + n % 10u);
    while (n /= 10u);
    text_add(t, digits + at);
}

/* s 是否恰好等于 length 个字节的 name。 */
static inline bool text_is(const char *s, const char *name, uint32_t length) {
    uint32_t i = 0;
    while (i < length && s[i] && s[i] == name[i]) ++i;
    return i == length && !s[i];
}
