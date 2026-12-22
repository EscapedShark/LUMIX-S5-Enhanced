/* 启动段。
 *
 * 底座加载器每次只读 2 KB，而且因为 32 字节的文件头，每一块都跨扇区边界，要 3 条读卡命令：
 * 整个程序都交给它读要 0.6 秒以上。所以它只读到这一小段，由这里一次读入整个文件，
 * 主程序正好落在它的链接地址上。
 *
 * 任何一步失败都直接返回：没有登记回调，相机就是原厂行为。原因留在加载器表的 error 里。 */
#include "cache.h"
#include "fs.h"
#include "loader.h"
#include "stock.h"

/* 由构建工具填入：文件总字节数（整扇区）。 */
static const volatile uint32_t k_file_size = 0xDEAD5135u;

enum { FAIL_READ = 0x81, FAIL_DAMAGED = 0x82 };

void boot_entry(LoaderTable *table);

__attribute__((section(".text.entry"))) void boot_entry(LoaderTable *table) {
    uint32_t bytes = k_file_size, room = bytes - SEGMENT;
    uint8_t *to = (uint8_t *)(uintptr_t)(MAIN_AT - SEGMENT);
    if (fs_load(table->drive, PROGRAM_FILE, to, bytes) != (int32_t)bytes) {
        table->error = FAIL_READ;
        return;
    }
    const MainHead *head = (const MainHead *)(uintptr_t)MAIN_AT;
    if (head->magic != MAIN_MAGIC || head->size > room || head->size < sizeof(*head)) {
        table->error = FAIL_DAMAGED;
        return;
    }
    uint32_t sum = 0;
    const uint32_t *word = (const uint32_t *)(head + 1), *end = (const uint32_t *)(uintptr_t)(MAIN_AT + head->size);
    while (word < end) sum = (sum << 5 | sum >> 27) + *word++;
    if (sum != head->sum) {
        table->error = FAIL_DAMAGED;
        return;
    }
    code_changed();
    ((void (*)(LoaderTable *))(uintptr_t)head->entry)(table);
}
