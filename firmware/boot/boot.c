/* 启动段。
 *
 * 底座加载器每次只读 2 KB，而且因为 32 字节的文件头，每一块都跨扇区边界，要 3 条读卡命令：
 * 整个程序都交给它读要 0.6 秒以上。所以它只读到这一小段，由这里一次读入整个文件，
 * 主程序正好落在它的链接地址上。
 *
 * 加载器只调用这里一次，返回以后就当作已经载入，到下次取电池之前不会再来。所以读错了要在这里重试；
 * 这张卡实在读不好，就用另一张卡上的主程序，设置和 LUT 也跟着从那张读。都不行才返回：没有登记回调，
 * 相机就是原厂行为。原因留在加载器表的 error 里，说的是原来那张卡。 */
#include "cache.h"
#include "fs.h"
#include "loader.h"
#include "stock.h"

/* 由构建工具填入：文件总字节数（整扇区）。 */
static const volatile uint32_t k_file_size = 0xDEAD5135u;

enum { FAIL_READ = 0x81, FAIL_DAMAGED = 0x82 };
enum { TRIES = 3 };

/* 读入主程序并核对。bytes：最多读多少。 */
static uint8_t read_main(uint8_t drive, uint32_t bytes) {
    const MainHead *head = (const MainHead *)(uintptr_t)MAIN_AT;
    int32_t got = fs_load(drive, PROGRAM_FILE, (void *)(uintptr_t)(MAIN_AT - SEGMENT), bytes) - (int32_t)SEGMENT;
    if (got < (int32_t)sizeof(*head)) return FAIL_READ;
    if (head->magic != MAIN_MAGIC || head->size < sizeof(*head) || head->size > bytes - SEGMENT) return FAIL_DAMAGED;
    if ((uint32_t)got < head->size) return FAIL_READ;
    uint32_t sum = 0;
    const uint32_t *word = &head->entry, *end = (const uint32_t *)(uintptr_t)(MAIN_AT + head->size); /* 入口地址错一位也会跑飞，要算进去 */
    while (word < end) sum = (sum << 5 | sum >> 27) + *word++;
    return sum == head->sum ? 0u : FAIL_DAMAGED;
}

void boot_entry(LoaderTable *table);

__attribute__((section(".text.entry"))) void boot_entry(LoaderTable *table) {
    uint8_t drive = table->drive;
    for (uint32_t i = 0; i < 2u * TRIES; ++i) {
        bool other = i >= TRIES;
        /* 另一张卡上的可能是别的版本，大小不一样：放得下多少就读多少，头部里写着有多大。链接地址不同的版本要用别的 MAIN_MAGIC。 */
        uint8_t error = read_main(drive ^ other, other ? RAM_AT - (MAIN_AT - SEGMENT) : k_file_size);
        if (!error) {
            table->drive = drive ^ other;
            table->error = 0;
            code_changed();
            ((void (*)(LoaderTable *))(uintptr_t)((const MainHead *)(uintptr_t)MAIN_AT)->entry)(table);
            return;
        }
        if (!other) table->error = error;
    }
}
