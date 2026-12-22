"""存储卡：回放提速和机内格式化保护。重新挂载、卡状态和格式化都运行真实的原厂代码，只有卡本身由模型扮演。"""
import struct
import unittest

from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R1, UC_ARM_REG_R4

from tests.camera import SCRATCH, VAR
from tests.helpers import camera

TO_PLAYBACK = 2
REMOUNT, FORMAT = 0x064335AA, 0x063EACFA                            # 调用点；原厂的格式化函数
QUERY, POWER_OFF, POWER_ON, DONE = 0x06300000, 0x06300010, 0x06300020, 0x06300030    # 驱动函数和回调的替身
ERASERS = (0x0640E2E0, 0x063E8E0E)                                  # 真正动手的两个函数
ASK_OCR, SEND, READ_SCR, CARD_STATUS = 0x064BB1B2, 0x064BA460, (0x064BBB4E, 0x064BBBC4), 0x063C1FF2

# 卡对 ACMD41 的回答（OCR）、它的 SCR、是否正在用 UHS-II 总线。SCR 第 3 字节：0x80 为 3.0 规范，再加 0x04 为 4.0 以上。
OLD_CARD = 0xC1FF8000, "0235800300000000", 0
UHS_1 = 0xC1FF8000, "0245848700000000", 0
UHS_2 = 0xE0FF8000, "0245848700000000", 1
UHS_2_SLOW = 0xE1FF8000, "0245848700000000", 0                      # 支持 UHS-II，这次只用上了 UHS-I
UHS_2_SILENT = 0xC0FF8000, "0245848700000000", 1                    # 正在用 UHS-II，回答里却没有标明


class Playback(unittest.TestCase):
    def insert(self, c, slot, card):
        """插入一张卡：原厂读它的 OCR 和 SCR，算出卡状态。"""
        ocr, scr, bus = card
        state, driver, handle = 0x0B602000 + 0x500 * slot, 0x0B600000 + 0x100 * slot, 0x0B601000 + 0x10 * slot
        c.write(state, bytes(0x500))
        c.w16(state, 0x80)                              # 初始化完成
        c.w8(state + 0x34C, bus)
        c.write(state + 0x52, bytes.fromhex(scr))
        c.w32(handle, state)
        c.w8(handle + 4, slot + 1)
        c.write(driver, struct.pack("<8I", 0, 0, 0, POWER_ON | 1, POWER_OFF | 1, 0, 0, QUERY | 1))
        c.w32(VAR["card_driver"] + 4 * slot, driver)
        c.w32(VAR["card_object"] + 4 * slot, handle)
        c.answers[SEND] = lambda a: c.w32(state + 0x2E, ocr)
        self.assertEqual(c.call(ASK_OCR, handle), 0)
        c.uc.reg_write(UC_ARM_REG_R4, state)
        c.uc.emu_start(READ_SCR[0] | 1, READ_SCR[1])
        return handle

    def enter(self, values, card, mode=TO_PLAYBACK, slot=0, error=0):
        """返回 (结果, 有没有给卡断电重来)。"""
        c = self.c = camera(values)
        power = []
        c.real = [(0x06427E60, 0x06427EEE), (0x063C1FF2, 0x063C208A), (0x064B1B14, 0x064B1BAE), (0x064BF958, 0x064BF97E),
                  (0x064BB1B2, 0x064BB270), (0x064BB046, 0x064BB04A), READ_SCR]
        handle = self.insert(c, slot, card)

        def query(a):
            self.assertEqual(a[0], handle)
            if error or a[1] != 7:
                return error
            c.uc.reg_write(UC_ARM_REG_R1, a[3])         # 编号 7 由原厂的这个函数回答
            c.uc.reg_write(UC_ARM_REG_PC, CARD_STATUS | 1)
            return "jump"
        c.answers.update({QUERY: query, POWER_OFF: lambda a: power.append("off") or 0, POWER_ON: lambda a: power.append("on") or 0})
        return c.call_site(REMOUNT, slot, mode), power

    def counted(self): return self.c.diag("remounts_skipped"), self.c.diag("remounts")

    def test_newer_uhs1_cards_are_not_restarted(self):
        """原厂只因为它们遵守较新的规范，就当成 UHS-II 卡处理。"""
        for slot in (0, 1):
            self.assertEqual(self.enter({}, UHS_1, slot=slot), (0, ["off", "on"]), "原厂的行为")
            self.assertEqual(self.enter({"card.fast_playback": 1}, UHS_1, slot=slot), (0, []))
            self.assertEqual(self.counted(), (1, 0))

    def test_uhs2_cards_are_left_to_the_stock_code(self):
        for card in (UHS_2, UHS_2_SLOW, UHS_2_SILENT):
            self.assertEqual(self.enter({}, card), (0, ["off", "on"]))
            self.assertEqual(self.enter({"card.fast_playback": 1}, card), (0, ["off", "on"]))
            self.assertEqual(self.counted(), (0, 1))

    def test_a_card_that_vanishes_in_between_is_left_to_the_stock_code(self):
        """问完状态、还没看 OCR，卡就被拔出或重置：原厂把卡结构清零（0x064BFA8E），这时什么也不能断定。"""
        c = self.c = camera({"card.fast_playback": 1})
        c.real = [(0x064BB1B2, 0x064BB270), (0x064BB046, 0x064BB04A), READ_SCR]
        handle, asked = self.insert(c, 0, UHS_1), []

        def query(a):
            c.w32(a[3], c.r16(c.r32(handle) + 0x348) << 8)
            c.write(c.r32(handle), bytes(0x500))
            return 0
        c.answers.update({QUERY: query, 0x06427E60: lambda a: asked.append(a[:2]) or 0xA101})
        self.assertEqual((c.call_site(REMOUNT, 0, TO_PLAYBACK), asked), (0xA101, [[0, TO_PLAYBACK]]))
        self.assertEqual(self.counted()[0], 0)

    def test_older_cards_were_never_restarted(self):
        self.assertEqual(self.enter({}, OLD_CARD), (0, []))
        self.assertEqual(self.enter({"card.fast_playback": 1}, OLD_CARD), (0, []))
        self.assertEqual(self.counted(), (0, 0))

    def test_other_occasions_and_errors_are_left_to_the_stock_code(self):
        on = {"card.fast_playback": 1}
        for mode in (0, 1, 3):
            self.assertEqual(self.enter(on, UHS_1, mode), self.enter({}, UHS_1, mode))
        self.assertEqual(self.enter(on, UHS_1, error=5), (0xA101, []))

    def test_a_slot_without_a_card_is_left_to_the_stock_code(self):
        c = camera({"card.fast_playback": 1})
        c.answers = {0x06427E60: 0xA101}
        c.write(VAR["card_object"], bytes(8))
        for slot in (0, 1, 2, 0xFF):
            self.assertEqual(c.call_site(REMOUNT, slot, TO_PLAYBACK), 0xA101)


class Format(unittest.TestCase):
    def format(self, values, slot=0, switch=0):
        """在相机里格式化。返回 (交回界面的状态, 进度, 动手的函数)。"""
        c = camera(values)
        c.real = [(0x063EACFA, 0x063EAE48), (0x063EA800, 0x063EA818), (0x064272F0, 0x0642732A)]
        request, result, told = SCRATCH + 0xD000, SCRATCH + 0xD100, []
        c.write(request, struct.pack("<4IBB2x", 0, slot, slot, DONE | 1, 0, 0))
        c.write(result, bytes(20))
        c.answers = {DONE: lambda a: told.append(struct.unpack("<2H", c.read(a[0], 4))) or 0}
        if switch:                                      # 卡上的写保护开关真的拨着
            c.answers[0x064272F0] = 1
        before = c.r32(0x08C97E78 + 4 * slot)
        c.call(FORMAT, request, result)
        self.assertEqual(c.r32(0x08C97E78 + 4 * slot), before + 1, "请求必须办结，否则界面一直等")
        self.assertEqual(len(told), 1)
        return *told[0], [at for at, *_ in c.calls if at in ERASERS]

    def test_stock_formats(self):
        for slot in (0, 1):
            self.assertEqual(self.format({}, slot), (0, 100, [ERASERS[0]]))

    def test_guard_answers_like_a_protected_card(self):
        for slot in (0, 1):
            for switch in (0, 1):
                self.assertEqual(self.format({"card.format_guard": 1}, slot, switch), (0xA601, 100, []))
            self.assertEqual(self.format({}, slot, switch=1), (0xA601, 100, []), "和真的拨了写保护开关完全一样")


if __name__ == "__main__":
    unittest.main()
