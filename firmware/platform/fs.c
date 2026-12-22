#include "fs.h"

#include "cache.h"
#include "stock.h"

enum { MODE_READ = 0x0001, MODE_CREATE = 0x0402, MODE_TRUNCATE = 0x0802, PIECE = 0x8000 };

static bool open_file(uint8_t drive, const char *name, uint32_t mode, uint32_t *file) {
    char path[24] = { drive ? 'B' : 'A', ':', '\\' };
    for (uint32_t i = 0; name[i] && i < sizeof(path) - 4u; ++i) path[3u + i] = name[i];
    uint32_t handle = 0;
    const char *relative = 0;
    uint16_t flag = 0;
    return stock_fs_parse(path, &handle, &relative, &flag) == 0u && stock_fs_open(handle, file, relative, mode) == 0u;
}

/* 从头读，每次最多要 most 字节。第一次就出错时返回 0。 */
static uint32_t read_all(uint32_t file, uint8_t *to, uint32_t room, uint32_t most) {
    uint32_t total = 0;
    while (total < room) {
        uint32_t stat[2] = { 0, 0 }, want = room - total < most ? room - total : most;
        uint8_t *at = to + total;
        cache_flush(at, want);
        uint32_t error = stock_fs_read(file, at, 0u, want, 0u, stat);
        cache_flush(at, want);
        if (error || !stat[1] || stat[1] > want) break; /* 到了结尾也是返回错误 */
        total += stat[1];
        if (stat[1] < want && stat[1] % SECTOR) break;  /* 最后一个扇区不满，不必再问一次 */
    }
    return total;
}

int32_t fs_load(uint8_t drive, const char *name, void *to, uint32_t room) {
    for (uint32_t most = room;; most = PIECE) {
        uint32_t file;
        if (!open_file(drive, name, MODE_READ, &file)) return -1;
        uint32_t total = read_all(file, to, room, most);
        stock_fs_close(file, 0u);
        if (total || most <= PIECE) return (int32_t)total;
        /* 什么也没读到：万一是相机不接受这么大的一次请求，改为分段读。出错时文件位置可能已经往前走了，所以重新打开。 */
    }
}

bool fs_save(uint8_t drive, const char *name, const void *from, uint32_t bytes) {
    /* 与原厂 fopen("wb") 相同：先新建，已存在再截断打开。 */
    uint32_t file, stat[2] = { 0, 0 };
    if (!open_file(drive, name, MODE_CREATE, &file) && !open_file(drive, name, MODE_TRUNCATE, &file)) return false;
    cache_flush(from, bytes);
    bool ok = stock_fs_write(file, from, 0u, bytes, 0u, stat) == 0u && stat[1] == bytes;
    return stock_fs_close(file, 0u) == 0u && ok;
}
