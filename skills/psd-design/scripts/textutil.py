"""文本与命名的边界处理。所有进入 PSD 的字符串都先过这里。

规则只处理「不可见垃圾」和「跨渲染器不一致」，不做品牌级改写。
"""
import re

_INVISIBLE = "\ufeff\u200b\u200c\u200d\u00ad\u2060"
_ILLEGAL_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def normalize_text(text):
    """把文本规范成「PIL 与 Photoshop 渲染结果一致」的形态。

    - 去掉 BOM / 零宽字符 / 软连字符（复制粘贴常带，肉眼不可见）
    - 换行统一为 \\n
    - 直引号转弯引号：PS 写入时本来就会转，提前转可让 spec 成为唯一真相
    """
    if text is None:
        return ""
    s = str(text)
    for ch in _INVISIBLE:
        s = s.replace(ch, "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _curly(s)
    return s.strip()


_OPENERS = set(" \t\n([{<「『《（〔【")


def _curly(s):
    """直引号 → 弯引号。Photoshop 写入文本层时本来就会做这个转换，
    提前按同一规则转，可让 spec 成为唯一真相、PIL 与 PS 渲染一致。"""
    out = []
    for i, ch in enumerate(s):
        if ch in '"\'':
            prev = s[i - 1] if i else ""
            opening = (i == 0) or (prev in _OPENERS)
            out.append({"\"": ("\u201c", "\u201d"), "'": ("\u2018", "\u2019")}[ch][0 if opening else 1])
        else:
            out.append(ch)
    return "".join(out)


def sanitize_name(name, fallback="图层"):
    """图层名/文件名消毒：跨平台非法字符、控制符、首尾空格点、长度上限。"""
    if not name:
        return fallback
    s = _ILLEGAL_NAME.sub("_", str(name))
    s = s.strip(" .")
    if len(s) > 200:
        s = s[:200]
    return s or fallback


def safe_print(msg):
    """CJK/emoji 在不支持的终端上不要崩。"""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(str(msg).encode("ascii", errors="replace").decode("ascii"))


_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def is_color(c):
    return isinstance(c, str) and bool(_HEX.match(c))


def normalize_color(c):
    """#RGB / #RRGGBB → 6 位大写十六进制（不带 #）。

    Photoshop 的 `rgb.hexValue` 只接受 6 位；给 3 位会抛 Illegal Argument，
    而 3 位写法在设计侧很常见，所以在入口就展开成 6 位。
    """
    s = str(c).lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    return s.upper()
