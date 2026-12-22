#include "storage.h"

#include "diag.h"
#include "stock.h"

/* 进入回放时，原厂给一部分存储卡断一次电、重新挂载，约 0.6 秒。它看的是卡状态的第 14 位，而这一位有
 * 两个来源：卡说自己支持 UHS-II（0x064BB25C），或者卡声明遵守 4.0 以上的规范（0x064BBB98）。后一条很多
 * UHS-I 卡也满足，它们不需要这一步。
 *
 * 这里直接看卡说了什么：初始化时回答的 OCR，第 29 位就是规范里的“支持 UHS-II”，每次挂载原厂都会重新读
 * 一遍。支持 UHS-II 的卡，哪怕这次没能用上 UHS-II，也照旧交给原厂；问不出来时同样交还。 */
enum { TO_PLAYBACK = 2, QUERY = 7, CARD_STATUS = 7, RESTARTS = 1u << 14 };
enum { OCR_TOP = 0x31, READY = 1u << 7, UHS_2 = 1u << 5, BUS = 0x34C }; /* 卡结构里的位置：OCR 的最高字节；现在用的总线，1 为 UHS-II */

/* 卡确实只支持 UHS-I。原厂在卡被拔出或重置时会把这些清零，READY 位也就没了：那时什么也不能断定。 */
static bool uhs_1_only(uint32_t card) {
    const volatile uint8_t *state = *(const volatile uint8_t *const *)(uintptr_t)card;
    uint8_t bus = state[BUS], ocr = state[OCR_TOP]; /* OCR 最后读：它还在，前面读到的就还算数 */
    return (ocr & (READY | UHS_2)) == READY && !bus;
}

uint32_t card_remount(uint32_t slot, uint32_t mode) {
    typedef uint32_t (*Query)(uint32_t card, uint32_t what, uint32_t zero, uint32_t *answer, uint32_t *error);
    uint32_t n = slot & 0xFFu, card = n < 2u ? stock_card_object[n] : 0u, driver = n < 2u ? stock_card_driver[n] : 0u;
    if (mode == TO_PLAYBACK && card && driver) {
        uint32_t status = 0, error = 0;
        Query query = (Query)(uintptr_t)((const uint32_t *)(uintptr_t)driver)[QUERY];
        if (query(card, CARD_STATUS, 0u, &status, &error) == 0u && (status & RESTARTS)) {
            if (uhs_1_only(card)) {
                COUNT_UP(remounts_skipped);
                return 0u;
            }
            COUNT_UP(remounts);
        }
    }
    return stock_card_remount(slot, mode);
}
