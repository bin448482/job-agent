"""为动作测试创建隔离 trace 和具有明确前台的页面对象。"""

import tempfile
from contextlib import contextmanager

from actions.boss import PageKind, PageState
from actions.device.trace import TraceContext


@contextmanager
def ctx(name):
    """在临时目录内提供 trace，退出后移除日志，不访问项目 data/。"""
    with tempfile.TemporaryDirectory() as log_dir:
        yield TraceContext.create(name, log_dir=log_dir)


def page_state(kind=PageKind.MESSAGES, *, activity=".MainActivity"):
    """构造已明确为 BOSS 前台的页面，避免各测试重复默认包名。"""
    return PageState(kind=kind, package="com.hpbr.bosszhipin", activity=activity)


@contextmanager
def device_context(device_type, snapshots, *, name="boss_test"):
    """在隔离 trace 中提供指定的内存设备，退出后清理日志。"""
    with ctx(name) as trace:
        yield trace, device_type(trace, snapshots)


def snapshot(xml, activity=".MainActivity", *, package="com.hpbr.bosszhipin"):
    """把显式 XML 与合成前台配对；外部包或聊天 Activity 必须由调用方指定。"""
    return package, activity, xml
