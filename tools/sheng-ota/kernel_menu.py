# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Interactive macOS terminal entry point for kernel_update.py. No automatic actions."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


CLI = Path(__file__).resolve().with_name('kernel_update.py')
ENV = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LC_ALL': 'C'}
MENU = {
    '1': ('inspect', '查看当前启动和更新记录', '只读检查，不修改记录。'),
    '2': ('reconcile', '核对上次操作', '依据已提交的记录修复本地状态，不重复写入内核。'),
    '3': ('stage', '暂存已下载的候选', '写入备用区会覆盖其中更早的历史候选，仍保留运行中的已确认版和内置基础版。下次手动启动时试用。'),
    '4': ('confirm', '确认本次试启动', '请先确认桌面、数据、触控和网络正常。确认后此版本成为后续启动选择。'),
    '5': ('rollback', '取消候选或回退内核', '取消待试用的版本，或回退已确认的版本。没有上一版时使用内置恢复版本。'),
}
RESULTS = {'stage': 'staged', 'confirm': 'confirmed', 'rollback': 'rolled-back'}
STATES = {'downloaded': '已下载', 'staged': '待试用或待确认', 'confirmed': '已确认',
          'rolled-back': '已记录回退选择，实际版本请另行核对'}
MODES = ('内置基础版', '试用区 0', '试用区 1', '已确认区 0', '已确认区 1')
UNCERTAIN = '操作结果未确认。请保留当前会话，不要重试、重启或断电。先查看启动记录，再核对上次操作。'
STOPPED = '操作未完成。请核对授权、设备、版本、文件和本地状态。'
MAX_SEQUENCE = (1 << 53) - 1


def _sequence(text):
    if not re.fullmatch('[1-9][0-9]{0,15}', text) or int(text) > MAX_SEQUENCE:
        raise ValueError
    return int(text)


def _path(value):
    if not value.isprintable() or not value.startswith('/') or value.startswith('//') or '..' in Path(value).parts:
        raise ValueError
    return value


def _number(value, limit):
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError
    return value


def _revision(value):
    if type(value) is not str or not re.fullmatch('[a-f0-9]{40}', value):
        raise ValueError
    return value[:12]


def _result(action, data, sequence):
    # Never echo unparsed stdout, paths or an exception from a subprocess.
    if len(data) > 4096:
        raise ValueError
    obj = json.loads(data.decode('ascii'))
    if action == 'inspect':
        mode = MODES[_number(obj['mode'], 4)]
        ledger = obj['journal']
        count = _number(ledger['count'], (1 << 63) - 1)
        ceiling = _number(ledger['high'], MAX_SEQUENCE)
        banks = {0: '区 0', 1: '区 1', 3: '无'}
        pending = banks[_number(ledger['pending'], 3)]
        good = banks[_number(ledger['good'], 3)]
        previous = banks[_number(ledger['previous'], 3)]
        attempts = _number(ledger['attempts'], 2)
        match = '一致' if _number(ledger['matched'], 1) else '尚未一致'
        return (f"当前启动　{mode} · {_revision(obj['boot'])}\n"
                f"记录代数　{count}　最高发行序号　{ceiling}\n"
                f"已确认区　{good}　上一版　{previous}\n"
                f"待确认　{pending}　已试启动 {attempts} 次　启动与记录{match}")
    seen = _number(obj['sequence'], MAX_SEQUENCE)
    if not seen or (action in RESULTS and (seen != sequence or obj['state'] != RESULTS[action]
                                          or obj['automatic_reboot'] is not False)):
        raise ValueError
    summary = STATES[obj['state']]
    if action == 'rollback':
        summary = '回退选择已记录，下次正常启动才会生效，请另行核对实际版本'
    return f"内核第 {seen} 版 · {_revision(obj['revision'])}　{summary}。没有自动重启。"


def _operation(action, ask, show):
    args = [sys.executable, '-I', '-B', str(CLI), action]
    phrase, sequence = action, None
    if action in RESULTS:
        sequence = _sequence(ask('输入本次操作对应的内核发行序号（回退时填要撤销的版本）\n> '))
        phrase = f'{action}-{sequence}'
        args += ['--sequence', str(sequence), '--approve', phrase]
    if ask(f'请完整输入 {phrase} 批准本次操作，直接回车取消\n> ') != phrase:
        show('已取消。')
        return 0
    if action == 'stage':
        age = _path(ask('输入本机可信 age 程序的绝对路径，不要加引号\n> '))
        identity = _path(ask('输入 age 收件私钥文件的绝对路径。切勿粘贴私钥内容或口令\n> '))
        args += ['--age', age, '--identity', identity]
    show('现在由 macOS 终端验证 sudo 授权。请只在系统提示下输入密码。')
    if subprocess.run(['/usr/bin/sudo', '-v'], env=ENV).returncode:
        show('未获得系统授权，操作未执行。')
        return 2
    try:
        result = subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            show(_result(action, result.stdout, sequence))
            return 0
        uncertain = result.returncode == 3 or (result.returncode < 0 and action in RESULTS)
    except (Exception, KeyboardInterrupt):
        uncertain = action in RESULTS
    show(UNCERTAIN if uncertain else STOPPED)
    return 3 if uncertain else 2


def menu(ask=input, show=print):
    show('Sheng 内核更新 · 小米平板 6S Pro 8 GB · macOS 27.3\n'
         '仅限已完成内核 OTA 初始化的设备。请先备份并保持供电。\n'
         '本菜单不会自动下载、重启、改动分区表或更换信任密钥。')
    while True:
        for key, (_, label, _) in MENU.items():
            show(f'  {key}  {label}')
        choice = ask('  0  退出\n> ')
        if not choice or choice == '0':
            return 0
        if choice not in MENU:
            show('请按菜单选择。')
            continue
        action, label, detail = MENU[choice]
        show(f'{label}\n{detail}')
        try:
            code = _operation(action, ask, show)
        except ValueError:
            show('序号或路径格式错误，操作未执行。')
            continue
        if code:
            return code
        show('')


def main():
    if (sys.platform != 'darwin' or sys.version_info < (3, 12) or os.getuid() != os.geteuid()
            or os.geteuid() == 0 or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
            or CLI.is_symlink() or not CLI.is_file()):
        print('请在 macOS 终端以普通用户打开完整的更新器目录，并使用 Python 3.12。', file=sys.stderr)
        return 2
    try:
        return menu()
    except (EOFError, KeyboardInterrupt):
        print('\n已退出。')
        return 0
    except (OSError, subprocess.SubprocessError):
        print(STOPPED, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
