#!/usr/bin/env python3
"""让左下角的调试叠加受「iOS 开发者模式」控制。

Why
---
`patch_ios_probe.py` 在 `GHOST_WindowIOS.mm` 里装了一个原生 UILabel，**无条件绘制**。
Python 碰不到 UIView（没有 ctypes，也没有任何 bridge），所以开关只能落在 C 层：

    Python 侧（偏好设置 → iOS 开发者模式）写 Documents/ios_dev_mode
    C 层每次重绘前读这个文件，内容不是 "1" 就把 label 藏起来

文件不存在 = 关闭。这就是「默认关闭开发者模式」的落地方式。

改三处，全部锚在 probe 已插入的代码上：
  1. 在 iosdbg_repaint 之前插入 iosdbg_dev_on()
  2. repaint 开头加 hidden 判断（关掉时直接 return，连文本都不拼）
  3. install 末尾加 0.4s 轮询 —— 用户点完设置不用再碰屏幕就生效

probe 没跑过（文件里没有 iosdbg_repaint）就安静跳过，不报错。
Idempotent：带 IOS-DEVMODE 标记，重复执行直接跳过。
"""

from __future__ import annotations

import os
import sys

MARK = "IOS-DEVMODE"

TARGET = "intern/ghost/intern/GHOST_WindowIOS.mm"

DEV_FN = '''
/* %s: 左下角叠加的开关。Python 侧把 "1"/"0" 写进 Documents/ios_dev_mode，
 * 这里读文件决定画不画。文件不存在 = 关闭（默认不显示）。 */
static int iosdbg_dev_on(void)
{
  static char iosdbg_dm_path[1024] = {0};
  if (iosdbg_dm_path[0] == 0) {
    snprintf(iosdbg_dm_path,
             sizeof(iosdbg_dm_path),
             "%%s/Documents/ios_dev_mode",
             [NSHomeDirectory() UTF8String]);
  }
  FILE *iosdbg_dm_f = fopen(iosdbg_dm_path, "r");
  if (iosdbg_dm_f == NULL) {
    return 0;
  }
  char iosdbg_dm_buf[8] = {0};
  size_t iosdbg_dm_n = fread(iosdbg_dm_buf, 1, sizeof(iosdbg_dm_buf) - 1, iosdbg_dm_f);
  fclose(iosdbg_dm_f);
  return (iosdbg_dm_n > 0 && iosdbg_dm_buf[0] == '1') ? 1 : 0;
}
''' % MARK

REPAINT_OLD = """static void iosdbg_repaint(void)
{
  if (iosdbg_label == nil) {
    return;
  }
"""

REPAINT_NEW = """static void iosdbg_repaint(void)
{
  if (iosdbg_label == nil) {
    return;
  }
  /* %s */
  iosdbg_label.hidden = (iosdbg_dev_on() == 0);
  if (iosdbg_label.hidden) {
    return;
  }
""" % MARK

INSTALL_OLD = """  [iosdbg_root bringSubviewToFront:iosdbg_label];
  iosdbg_repaint();
}"""

INSTALL_NEW = """  [iosdbg_root bringSubviewToFront:iosdbg_label];
  /* %s: 0.4s 轮询一次，用户点完设置不用再碰屏幕就生效 */
  [NSTimer scheduledTimerWithTimeInterval:0.4
                                  repeats:YES
                                    block:^(NSTimer *iosdbg_timer) {
                                      (void)iosdbg_timer;
                                      iosdbg_repaint();
                                    }];
  iosdbg_repaint();
}""" % MARK


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    path = os.path.join(root, TARGET)
    if not os.path.exists(path):
        raise SystemExit("missing file: " + path)

    text = read(path)
    if MARK in text:
        print("  already  %s" % path)
        return 0
    if "iosdbg_repaint" not in text:
        print("  skip     %s (probe overlay not present)" % path)
        return 0

    for old, new, label in (
        (REPAINT_OLD, DEV_FN + "\n" + REPAINT_NEW, "dev_on + hidden"),
        (INSTALL_OLD, INSTALL_NEW, "poll timer"),
    ):
        hits = text.count(old)
        if hits != 1:
            raise SystemExit("anchor %r not unique in %s (%d hits)" % (label, path, hits))
        text = text.replace(old, new, 1)

    write(path, text)
    print("  patched  %s" % path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
