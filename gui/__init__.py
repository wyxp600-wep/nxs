# -*- coding: utf-8 -*-
"""nxs 桌面工作台：黑白灰「高定刊物 × 瑞士网格」GUI。

GUI 是 nxs 的第三渲染层：不重写流水线，只接管 ui._surface 与输入阻塞点。
"""

from __future__ import annotations

__all__ = ["run_gui"]


def run_gui(args, slots, cwd, session=None, host=None):
    """延迟导入，避免无 Qt 环境下 import nxs 就失败。

    session/host 由 nxs.py 传入：用 `python nxs.py` 启动时模块名是 __main__，
    再 import nxs 会得到第二个模块实例，STAGES 等状态不共享。
    """
    from gui.app import run_gui as _run
    return _run(args, slots, cwd, session=session, host=host)
