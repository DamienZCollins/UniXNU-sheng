# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Interactive desktop front end. Opening the menu does not start an update."""
from pathlib import Path
import os
import re
import subprocess
import sys


CHOICES = {
    '检查更新': 'check',
    '查看版本': 'status',
    '下载并安装桌面工具': 'apps',
    '仅下载并核验加密内核候选': 'kernel',
    '回滚桌面工具': 'rollback',
    '退出': 'quit',
}
KERNEL_STATES = {
    'downloaded': '已下载并核验加密文件',
    'staged': '已暂存',
    'confirmed': '已确认',
    'rolled-back': '已记录回退选择，实际版本请另行核对',
}
FAILED = {
    'check': '无法核验更新清单。请检查网络、设备版本和更新源配置。',
    'status': '无法核验本机版本。请检查更新器配置和已安装文件。',
    'apps': '无法确认桌面工具的安装结果。请先查看版本，再决定是否重试。',
    'kernel': '无法确认内核候选的下载结果。请联网后重新检查更新。',
    'rollback': '无法确认回滚结果。请先查看本机版本和保留的旧版。',
}
ENROLL = '尚未配置可信更新源。请先按说明在终端运行 enroll，单独核对发布公钥指纹。'
DEPENDENCIES = '更新器缺少依赖。请按说明检查 Python 3.12 环境和完整的更新器目录。'
CURRENT = '请从 ~/Applications/Sheng OTA/current 手动打开应用。'
QUIT_APPS = '请先退出 Sheng Desk 和 Sheng Power。'
PENDING = '有待核对的内核操作。请保留当前会话，按内核更新说明核对状态。'

# Only static AppleScript runs. Labels and bounded display text are separate argv
# values. No URLs, remote descriptions, file paths from the client or errors enter it.
MENU = '''
on run argv
    set picked to choose from list argv with title "Sheng 更新" with prompt "小米平板 6S Pro · 8 GB  |  macOS 27.3 (26C5035r)" default items {"查看版本"} OK button name "继续" cancel button name "退出"
    if picked is false then return "退出"
    return item 1 of picked
end run
'''
NOTICE = '''
on run argv
    try
        display dialog (item 1 of argv) buttons {"知道了"} default button 1 with title "Sheng 更新" giving up after 180
    on error number -128
        return "cancel"
    end try
    return "done"
end run
'''
CONFIRM = '''
on run argv
    set actionLabel to item 2 of argv
    try
        set answerRecord to display dialog (item 1 of argv) buttons {"取消", actionLabel} default button "取消" cancel button "取消" with title "Sheng 更新" with icon caution giving up after 90
        if (gave up of answerRecord) then return "cancel"
        if (button returned of answerRecord) is actionLabel then return "confirmed"
    on error number -128
        return "cancel"
    end try
    return "cancel"
end run
'''


class DialogError(Exception):
    pass


class Dialog:
    @staticmethod
    def _ask(script, *args):
        try:
            reply = subprocess.run(['/usr/bin/osascript', '-l', 'AppleScript', '-e', script, *args],
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, check=True, timeout=300,
                                   env={'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8'})
            return reply.stdout.decode('utf-8').rstrip('\r\n')
        except subprocess.TimeoutExpired:
            return ''
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise DialogError from None

    def choose(self):
        return CHOICES.get(self._ask(MENU, *CHOICES), 'quit')

    def notice(self, text):
        self._ask(NOTICE, text)

    def confirm(self, text, label):
        return self._ask(CONFIRM, text, label) == 'confirmed'


def _number(value):
    if type(value) is not int or not 0 < value < 10**19:
        raise ValueError
    return value


def _version(entry):
    sequence = _number(entry['sequence'])
    revision = entry['revision']
    if type(revision) is not str or not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError
    return f'第 {sequence} 版 · {revision[:12]}'


def _size(entry, key):
    if type(entry[key]) is not bool:
        raise ValueError
    if not entry[key]:
        return '暂无可用更新'
    size = _number(entry[key + '_size'])
    if size < 1024:
        return f'{size} 字节'
    if size < 1024 ** 2:
        return f'{size / 1024:.1f} KiB'
    return f'{size / 1024 ** 2:.1f} MiB'


def _local(status):
    apps = status['apps']
    kernel = status['kernel']
    if apps and apps['sequence'] is not None:
        desktop = _version(apps)
        if apps['previous'] is not None:
            desktop += f"\n可回滚至第 {_number(apps['previous'])} 版"
    else:
        desktop = '尚未通过更新器安装'
    if kernel is None:
        candidate = '尚未下载'
    else:
        candidate = _version(kernel) + '\n' + KERNEL_STATES[kernel['state']]
    text = f'桌面工具\n{desktop}\n\n内核候选\n{candidate}'
    confirmed = status.get('confirmed_kernel')
    if confirmed is not None:
        text += '\n\n上次确认的内核记录\n' + _version(confirmed)
    if status.get('transaction_pending') is True:
        text += '\n\n' + PENDING
    return text


def _remote(client, dialog, action):
    release = client.check()
    version = _version(release)
    revision = release['revision']
    sizes = {key: _size(release, key) for key in ('apps', 'kernel')}
    if release.get('kernel_blocked') is True:
        if action == 'kernel' or (action == 'check' and not release['apps']):
            dialog.notice(f'{version}\n\n{PENDING}')
            return
        sizes['kernel'] = '请先核对待处理的内核操作'
    if not release['apps'] and not release['kernel']:
        dialog.notice(f'{version}\n\n已是当前版本，或此版本已回退。')
        return
    if action == 'check':
        dialog.notice(f"已核验发行清单\n{version}\n\n桌面工具　{sizes['apps']}\n"
                      f"加密内核候选　{sizes['kernel']}\n\n本次仅检查，未下载安装包。")
        return
    if not release[action]:
        dialog.notice('本期没有可用的桌面更新。' if action == 'apps' else '本期没有可下载的内核候选。')
        return
    sequence = release['sequence']
    if action == 'apps':
        message = (f"安装桌面工具 · {sizes[action]}\n{version}\n\n{QUIT_APPS}\n"
                   "将一起切换 Desk、Power 和 Tools，保留旧版。应用使用临时签名，macOS 可能阻止打开。")
        if dialog.confirm(message, '下载并安装') is not True:
            return
        result = client.install_apps(sequence)
        done = '桌面工具已切换。' + CURRENT
    else:
        message = (f"下载加密内核候选 · {sizes[action]}\n{version}\n\n"
                   "只保存并核验加密文件。不会解密、安装、修改启动设置或重启。")
        if dialog.confirm(message, '仅下载并核验') is not True:
            return
        result = client.download_kernel(sequence)
        if result['state'] != 'downloaded':
            raise ValueError
        done = '已下载并核验加密内核候选。当前运行的内核保持不变。'
    if _version(result) != version or result['revision'] != revision:
        raise ValueError
    dialog.notice(f'{version}\n\n{done}')


def _rollback(client, dialog):
    current = client.rollback_info()
    if not current or current['previous'] is None:
        dialog.notice('尚无可回滚的桌面版本。')
        return
    previous = _number(current['previous'])
    sequence = _number(current['sequence'])
    if previous >= sequence:
        raise ValueError
    message = (f'从第 {sequence} 版回滚到第 {previous} 版\n\n{QUIT_APPS}\n'
               '只切换桌面工具，保留已下载的内核候选。')
    if dialog.confirm(message, '确认回滚') is not True:
        return
    restored = client.rollback_apps(sequence)
    if _number(restored['sequence']) != previous:
        raise ValueError
    dialog.notice(f'桌面工具已回滚到{_version(restored)}。\n\n{CURRENT}')


def run(client, dialog, not_enrolled=()):
    while True:
        action = dialog.choose()
        if action not in FAILED:
            return
        try:
            if action == 'status':
                dialog.notice(_local(client.status()))
            elif action == 'rollback':
                _rollback(client, dialog)
            else:
                _remote(client, dialog, action)
        except DialogError:
            raise
        except not_enrolled:
            dialog.notice(ENROLL)
            return
        except ImportError:
            dialog.notice(DEPENDENCIES)
            return
        except Exception:
            dialog.notice(FAILED[action])


def main():
    if sys.platform != 'darwin' or os.geteuid() == 0 or os.geteuid() != os.getuid():
        print('请在 macOS 桌面上以普通用户打开更新器。', file=sys.stderr)
        return 1
    dialog = Dialog()
    if sys.version_info < (3, 12):
        dialog.notice(DEPENDENCIES)
        return 1
    # The launcher uses -I. Only the trusted updater's own directory is added.
    directory = Path(__file__).resolve().parent
    sys.path.insert(0, str(directory))
    try:
        module = directory / 'updater.py'
        if module.is_symlink() or not module.is_file():
            raise ImportError
        import updater
        try:
            client = updater.Client()
        except updater.NotEnrolledError:
            dialog.notice(ENROLL)
            return 1
        run(client, dialog, updater.NotEnrolledError)
    except DialogError:
        raise
    except ImportError:
        dialog.notice(DEPENDENCIES)
        return 1
    except Exception:
        dialog.notice('无法打开更新器。请按说明检查本机配置。')
        return 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (DialogError, KeyboardInterrupt):
        sys.exit('更新菜单已关闭。')
