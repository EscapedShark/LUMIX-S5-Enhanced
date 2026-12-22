/* 测试用：原厂 gui_end 的替身。交换有标记的层，和原厂一样在交换前经过底座的钩子。 */
#include <stdint.h>

typedef struct {
    void (*swap)(uint32_t display, uint32_t surface);
    uint32_t display, surface[2], swapped;
    volatile uint8_t *flags;
} Gui;

__attribute__((section(".text.entry"), used)) int gui_end(Gui *g) {
    int flipped = 0;
    for (uint32_t i = 0; i < 2u; ++i) {
        if (g->flags[i] != 1u || !g->surface[i]) continue;
        g->swap(g->display, g->surface[i]);
        g->swapped |= 1u << i;
        flipped = 1;
    }
    return flipped;
}
