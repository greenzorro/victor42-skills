"""Photoshop 调用公共层：探测 Photoshop + 跑 JSX。

被 psd_build / edit_psd / export_layers / probe_fonts 共用，避免各自硬编码版本名。

对外只有一个动作：**让 Photoshop 执行一个 .jsx 文件，失败就抛 RuntimeError**。
两个平台的投递方式不同，但契约完全一致（JSX 层逐字相同，ExtendScript API 不分平台）：

  macOS
      osascript -e 'tell application "<App>" to do javascript file "<jsx>"'
      出处：Photoshop Scripting Guide（2020）p.80「Running JavaScript-based Action
      Manager code from AppleScript」。应用名可自动探测，也可 --ps 指定。

  Windows
      COM：ProgID "Photoshop.Application" 的 DoJavaScriptFile(文件, 参数数组, 执行模式)
      出处：Photoshop VBScript Scripting Reference（2020）p.18 Application 方法表，
      签名 DoJavaScriptFile(JavaScriptFile, [, Arguments] [, ExecutionMode])) → String；
      官方示例（Scripting Guide p.80）：
          Set objApp = CreateObject("Photoshop.Application")
          objApp.DoJavaScriptFile "C:\\emboss.jsx", Array(75, 2, 89)
      执行模式常量见同书 p.164：1=psNeverShowDebugger, 2=psDebuggerOnError,
      3=psBeforeRunning。

Windows 侧几条已核实的行为（都影响这里的设计）：

1. **同步**。DoJavaScriptFile 等 JSX 跑完才返回；JSX 里弹 alert 时调用方一起卡住，
   直到点掉弹窗。Adobe UXP 文档也写明「所有 ExtendScript 调用都是同步的、阻塞 UI」。
   代价：COM 调用无法用 subprocess 那种方式打断，所以 timeout 在 Windows 上不生效。
2. **异常会冒上来**。JSX 内抛错时 PS 不弹窗，调用方拿到 COM 异常（含 "Error 24 /
   Line: N"）。所以「脚本跑完就算成功」是安全的，不需要额外的产物探测。
3. **只用 DoJavaScriptFile，不用 DoJavaScript**。后者要把整段代码当字符串传进去，
   踩的是编码与引号问题（非 ASCII 需转义、BOM 敏感；PS 2025 上还有人报
   "Illegal argument - argument 1"）。文件通道把这些全绕开。
4. **Dispatch 而不是 GetActiveObject**。Dispatch 语义是「连上已开实例，没开就启动
   一个」；GetActiveObject 在部分新版 PS 上会返回 MK_E_UNAVAILABLE。
5. **PS 忙时会抛 RPC_E_SERVERCALL_RETRYLATER**，这是可重试的，故有退避重试。
"""
import argparse
import glob
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

MAC_APP_GLOBS = [
    "/Applications/Adobe Photoshop*.app",
    "/Applications/Adobe Photoshop*/*.app",     # Adobe 常见的嵌套安装
    os.path.expanduser("~/Applications/Adobe Photoshop*/*.app"),
]

WINDOWS_PROGID = "Photoshop.Application"

PS_NEVER_SHOW_DEBUGGER = 1      # PsJavaScriptExecutionMode；2=出错时, 3=运行前

DEFAULT_HINT = "检查 Photoshop 是否已安装、是否被弹窗阻塞"

# 可重试的 COM 错误
_RETRY_HRESULTS = {
    0x8001010A: "RPC_E_SERVERCALL_RETRYLATER（Photoshop 忙，拒绝调用）",
    0x80010001: "RPC_E_CALL_REJECTED（Photoshop 忙，拒绝调用）",
}


def is_windows():
    return sys.platform == "win32"


_seq = itertools.count()


def tmp_path(name):
    """临时文件路径：Windows 走系统 temp，其他平台沿用 /tmp。

    文件名带进程号与自增序号，并发跑多个任务时互不覆盖。
    """
    base, ext = os.path.splitext(name)
    token = "%d_%02d" % (os.getpid(), next(_seq))
    root = tempfile.gettempdir() if is_windows() else "/tmp"
    return os.path.join(root, "%s_%s%s" % (base, token, ext))


# ---------------------------------------------------------------- 应用探测

def detect_app():
    """返回「如何称呼这台机器上的 Photoshop」；找不到返回 None。

    macOS  → 应用名，如 'Adobe Photoshop 2026'
    Windows → ProgID，固定 'Photoshop.Application'（值本身不带版本）
    """
    if is_windows():
        return _windows_progid()
    cands = []
    for pat in MAC_APP_GLOBS:
        cands.extend(glob.glob(pat))
    if not cands:
        return None

    def ver(path):
        m = re.search(r"Photoshop\s*(\d+)", path)
        return int(m.group(1)) if m else 0

    return os.path.splitext(os.path.basename(max(cands, key=ver)))[0]


def _windows_progid():
    """PS 真的可用吗：注册项存在 **且** 它指向的 exe 还在。

    只查 CLSID 会骗人。卸载残留的注册项会让探测误报「已安装」，等到真正
    Dispatch 时才炸成 REGDB_E_CLASSNOTREG（0x80040154）。这台机器上就踩到了：
    HKCR\\Photoshop.Application\\CLSID 还在，但 LocalServer32 指向的 exe 早没了。
    """
    try:
        import winreg
    except ImportError:
        return None

    clsid = _reg_read(winreg, WINDOWS_PROGID + "\\CLSID")
    if not clsid:
        return None
    server = _reg_read(winreg, "CLSID\\%s\\LocalServer32" % clsid)
    if not server:
        return None
    if not os.path.isfile(_server_exe(server)):
        return None
    return WINDOWS_PROGID


def _reg_read(winreg, key, value=""):
    for view in (0, getattr(winreg, "KEY_WOW64_32KEY", 0)):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key, 0, winreg.KEY_READ | view) as k:
                data, _ = winreg.QueryValueEx(k, value)
                if data:
                    return data
        except OSError:
            continue
    return None


def _server_exe(server):
    """LocalServer32 的值 → exe 路径。形如 '"C:\\...\\Photoshop.exe" /Automation'。"""
    s = server.strip()
    if s.startswith('"'):
        end = s.find('"', 1)
        return s[1:end] if end > 0 else s.strip('"')
    m = re.match(r"(?i)^(.+?\.exe)\b", s)
    return m.group(1) if m else s


def resolve_app(ps_app=None):
    app = ps_app or detect_app()
    if not app:
        raise RuntimeError(
            "找不到 Photoshop（/Applications 下没有 Adobe Photoshop*.app）。\n"
            "已安装但探测不到时，显式传 --ps \"应用名\"。")
    return app


# ---------------------------------------------------------------- 跑 JSX

def run_jsx(jsx_path, ps_app=None, timeout=600, hint=DEFAULT_HINT, args=None):
    """让 Photoshop 执行 jsx_path；失败抛 RuntimeError（不静默）。

    args  : 传给 JSX 的参数（JSX 内用 arguments[0..] 取）。
            Windows 走 COM 的参数数组；macOS 分支不传参（未验证，传了就报错）。
    timeout: 仅 macOS 生效。Windows 的 COM 调用同步且不可打断，见模块文档第 1 条。

    返回值不构成契约（Windows 是 JSX 末表达式的字符串，macOS 是 CompletedProcess）。
    """
    if is_windows():
        return _run_com(jsx_path, ps_app, hint, args)
    if args is not None:
        raise RuntimeError(
            "macOS 分支不支持向 JSX 传参（AppleScript with arguments 未验证）；"
            "请让 JSX 自行读取固定路径。")
    return _run_osascript(jsx_path, ps_app, timeout, hint)


def _run_osascript(jsx_path, ps_app, timeout, hint):
    app = resolve_app(ps_app)
    script = f'tell application "{app}" to do javascript file "{jsx_path}"'
    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    err = (proc.stderr or "").strip()
    if proc.returncode != 0 or "execution error" in err:
        raise RuntimeError(f"[{app}] 脚本失败：{err[:400]}（{hint}）")
    return proc


def _run_com(jsx_path, progid, hint, args):
    path = os.path.abspath(jsx_path)
    if not os.path.isfile(path):
        raise RuntimeError(f"JSX 不存在：{path}")

    try:
        import pythoncom          # noqa: F401  （pywin32 的一部分，提前确认依赖）
        import pywintypes
        import win32com.client
    except ImportError:
        raise RuntimeError("Windows 需要 pywin32：pip install pywin32")

    progid = progid or WINDOWS_PROGID
    app = _dispatch(win32com.client.Dispatch, progid, pywintypes)
    call_args = list(args or [])

    delay = 2.0
    for attempt in range(1, 4):
        try:
            return app.DoJavaScriptFile(path, call_args, PS_NEVER_SHOW_DEBUGGER)
        except pywintypes.com_error as e:
            code = _hresult(e)
            if code in _RETRY_HRESULTS and attempt < 3:
                time.sleep(delay)
                delay *= 2
                continue
            raise RuntimeError(f"[{progid}] 脚本失败：{_describe_com(e)}（{hint}）")


def _dispatch(dispatch, progid, pywintypes):
    """CreateObject 等价物：连上已开实例，没开就启动一个。"""
    try:
        return dispatch(progid)
    except pywintypes.com_error as e:
        if _hresult(e) not in _RETRY_HRESULTS:
            raise RuntimeError(_explain_dispatch(e, progid))
    time.sleep(3)                    # PS 正忙：等一拍再连
    try:
        return dispatch(progid)
    except pywintypes.com_error as e:
        raise RuntimeError(_explain_dispatch(e, progid))


def _hresult(exc):
    code = getattr(exc, "hresult", None)
    if code is None:
        try:
            code = exc.args[0]
        except (AttributeError, IndexError):
            return None
    return code & 0xFFFFFFFF


def _explain_dispatch(exc, progid):
    code = _hresult(exc)
    if code in (0x800401F3, 0x80040154):    # CLASS_E_CLASSNOTAVAILABLE / REGDB_E_CLASSNOTREG
        return (f"找不到可用的 COM 组件 {progid}：Photoshop 没装，或装的是 Elements 版"
                f"（Elements 不提供自动化接口），或卸载后留下了注册表残项。\n"
                f"确认命令：python scripts/_ps.py")
    if code in _RETRY_HRESULTS:
        return (f"连不上 {progid}：{_RETRY_HRESULTS[code]}。"
                f"关掉正在跑的任务/对话框后重试。")
    if code == 0x80080005:      # CO_E_SERVER_EXEC_FAILURE
        return (f"启动 {progid} 失败（CO_E_SERVER_EXEC_FAILURE）。"
                f"常见原因：Photoshop 以管理员身份运行而本脚本没有提权。")
    return f"[{progid}] 无法启动或连接 Photoshop：{_describe_com(exc)}"


def _describe_com(exc):
    """把 com_error 压成一行可读文本（含 PS 原文，别丢信息）。

    注意 com_error 的 args 形状不固定：常见是
    (hresult, 'Exception occurred.', (0, 'Adobe Photoshop', '详情', ...), None)，
    但注册类缺失时只是 (hresult, '没有注册类', None, None)。
    """
    parts = []
    args = getattr(exc, "args", ())
    info = args[2] if len(args) > 2 else None
    if isinstance(info, tuple):
        for item in info[1:2]:                       # 来源，如 'Adobe Photoshop'
            if isinstance(item, str) and item:
                parts.append(item)
        for item in info[2:3]:                       # PS 给的原始描述
            if isinstance(item, str) and item:
                parts.append(item.strip())
    if not parts and len(args) > 1 and isinstance(args[1], str) and args[1]:
        parts.append(args[1])
    if not parts:
        parts.append(str(exc))
    code = _hresult(exc)
    if code is not None:
        parts.append(f"HRESULT=0x{code:08X}")
    return " / ".join(parts)


# ---------------------------------------------------------------- 参数通道

PARAMS_PLACEHOLDER = '"/tmp/psd_design_params.json"'


def run_jsx_with_params(jsx_path, params, ps_app=None, timeout=600):
    """把 params 写成 JSON，再让 Photoshop 执行 jsx_path。

    JSX 从 arguments[0] 读参数路径，读不到就用文件里的默认路径。两个平台各走一条：
    Windows 把路径塞进 COM 的参数数组；macOS 的 AppleScript 分支不传参，故把 JSX
    里的默认路径替换成本次调用的真实路径。两条通道指向同一个文件，JSX 只有一份。
    """
    params_path = tmp_path("psd_design_params.json")
    with open(params_path, "w", encoding="utf-8") as fp:
        json.dump(params, fp, ensure_ascii=False)

    with open(jsx_path, encoding="utf-8") as fp:
        src = fp.read()
    if PARAMS_PLACEHOLDER not in src:
        raise RuntimeError(f"{os.path.basename(jsx_path)} 缺少参数占位路径 {PARAMS_PLACEHOLDER}")

    workdir = tempfile.mkdtemp(prefix="psd_jsx_")
    run_path = os.path.join(workdir, os.path.basename(jsx_path))
    with open(run_path, "w", encoding="utf-8") as fp:
        fp.write(src.replace(PARAMS_PLACEHOLDER, json.dumps(params_path)))

    args = [params_path] if is_windows() else None
    try:
        return run_jsx(run_path, ps_app, timeout=timeout, args=args)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- 自检

def _selftest(ps_app=None, timeout=300):
    """真跑一个最小 JSX：让 PS 写一个标记文件，再读回来核对。

    这一条命令覆盖全链路：依赖 → 探测 → 启动/连接 PS → 投递 JSX → 回传产物。
    任何一环断掉都会在这里显性失败，而不是等到生成 PSD 时才莫名其妙。
    """
    print(f"平台      : {sys.platform}")
    app = ps_app or detect_app()
    print(f"称呼      : {app or '未探测到，交给平台的默认值'}")

    workdir = tempfile.mkdtemp(prefix="ps_selftest_")
    marker = tmp_path("psd_design_selftest.txt")
    if os.path.exists(marker):
        os.remove(marker)

    jsx = os.path.join(workdir, "selftest.jsx")
    with open(jsx, "w", encoding="utf-8") as fp:
        fp.write(
            "#target photoshop\n"
            'var f = new File(' + json.dumps(marker) + ');\n'
            'f.encoding = "UTF8";\n'
            'f.open("w");\n'
            'f.write(app.version + "\\n" + app.name);\n'
            'f.close();\n'
            '"selftest ok";\n'
        )

    print(f"JSX       : {jsx}")
    print(f"标记文件  : {marker}")
    run_jsx(jsx, ps_app, timeout=timeout, hint="自检失败：看 PS 是否被弹窗挡住、是否需要提权")

    for _ in range(30):
        if os.path.exists(marker):
            break
        time.sleep(0.5)
    if not os.path.exists(marker):
        raise RuntimeError("JSX 执行返回了，但标记文件没写出来（路径或权限问题）")

    with open(marker, encoding="utf-8") as fp:
        print("PS 返回   : " + fp.read().replace("\n", " / "))
    print("\nPASS：投递层与 Photoshop 全链路可用")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Photoshop 调用层自检（不生成任何设计产物）")
    ap.add_argument("--ps", default=None, help="macOS: 应用名；Windows: ProgID")
    ap.add_argument("--selftest", action="store_true", help="真跑一个最小 JSX 验证全链路")
    ap.add_argument("--timeout", type=int, default=300, help="仅 macOS 生效")
    a = ap.parse_args(argv)

    if not a.selftest:
        app = a.ps or detect_app()
        print(f"平台      : {sys.platform}")
        print(f"探测结果  : {app or '未找到'}")
        if not app:
            print("\n没探测到。已安装时用 --ps 显式指定：")
            print('  macOS  : --ps "Adobe Photoshop 2026"')
            print('  Windows: --ps Photoshop.Application')
            return 1
        print("\n下一步：python scripts/_ps.py --selftest")
        return 0

    try:
        _selftest(a.ps, a.timeout)
    except Exception as e:                       # 自检就该把原因原样打出来
        print(f"\nFAIL: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
