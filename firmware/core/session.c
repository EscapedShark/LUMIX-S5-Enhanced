#include "session.h"

#include "diag.h"
#include "features.h"
#include "lut.h"
#include "settings.h"
#include "ui.h"

enum { NOT_YET = -1 }; /* 不等于任何一次开机的编号 */
static Lock g_lock;

/* 可以被断电打断：最后才记下“整理完毕”，没做完的下次开机从头再做一遍。 */
static void start_over(void) {
    if (keep.boot != (uint32_t)NOT_YET) COUNT_UP(restarts);
    ui_restarted();
    lut_resume();
    /* 卡也许换过，也许拿到电脑上改过：两张都马上再试，写以前先看。另一张没写进的，用户多半就是关机去看它，开机还要接着提醒 */
    keep.save_failed = keep.behind ? SAVE_OTHER : keep.unsaved ? SAVE_LATE : 0;
    keep.spare = SPARE_NOT_TRIED;
    features_apply();
}

bool session_enter(void) {
    uint32_t boot = boot_number();
    if (!UNLIKELY(__atomic_load_n(&keep.boot, __ATOMIC_ACQUIRE) != boot)) return true;
    if (!lock_try(&g_lock)) {
        COUNT_UP(busy);
        return false;
    }
    if (keep.boot != boot) {
        start_over();
        __atomic_store_n(&keep.boot, boot, __ATOMIC_RELEASE);
    }
    lock_release(&g_lock);
    return true;
}

/* 刚载入时还不能动原厂的内存：加载器要等主程序返回才记下“已载入”，在那之前关机，它不会再载入，
 * 回调也不会来，改了一半的就再没人补。所以留给第一个回调，和重启走同一条路。 */
void session_start(void) { keep.boot = (uint32_t)NOT_YET; }
