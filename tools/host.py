"""现在在哪种电脑上：system 是跟系统打交道的那一份，PACKED 是不是打包好的 s5.exe 在跑。"""
import os
import sys

if os.name == "nt":
    from . import windows as system
else:
    from . import mac as system

WINDOWS, PACKED = os.name == "nt", bool(getattr(sys, "frozen", False))
