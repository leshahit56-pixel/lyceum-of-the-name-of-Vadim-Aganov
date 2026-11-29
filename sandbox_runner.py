"""Запуск решения ученика в отдельном процессе с ограничениями.

Вызывается только из checker.py:
    python -I -X utf8 sandbox_runner.py <путь к solution.py>

Ввод теста приходит через stdin, вывод программы уходит в stdout.
Если решение упало, в stderr пишется строка ERROR_MARKER + JSON с текстом ошибки.

Что запрещено коду ученика (через audit-хук и лимиты ОС):
  * открывать файлы (кроме чтения стандартной библиотеки — это нужно для import);
  * запускать процессы, работать с сетью, ctypes, удалять/переименовывать файлы;
  * импортировать опасные модули (subprocess, socket, ctypes, ...);
  * на Linux: больше 256 МБ памяти, 5 с процессорного времени, порождать процессы
    (лимит процессов работает, только если сервер запущен не от root).
Время работы и размер вывода дополнительно ограничивает checker.py.

Audit-хуки — не полноценная граница безопасности, а сильная защита «от дурака».
Для настоящей изоляции стоит запускать проверку в отдельном контейнере (Judge0/Piston).
"""
import builtins
import json
import os
import sys
import sysconfig

ERROR_MARKER = '__LIVA_ERROR__'
OUTPUT_LIMIT = 1_000_000          # символов в stdout
MEMORY_LIMIT = 256 * 1024 * 1024  # байт
CPU_LIMIT = 5                     # секунд процессорного времени

BLOCKED_MODULES = {
    'subprocess', '_posixsubprocess', '_winapi', 'ctypes', '_ctypes',
    'socket', '_socket', 'ssl', '_ssl', 'select', 'selectors', 'asyncio',
    'multiprocessing', '_multiprocessing', 'concurrent', 'pty', 'fcntl',
    'mmap', 'winreg', 'msvcrt', 'shutil', 'tempfile', 'glob',
    'urllib', 'http', 'ftplib', 'smtplib', 'imaplib', 'poplib', 'webbrowser',
    'sqlite3', '_sqlite3', 'resource',
}

BLOCKED_EVENT_PREFIXES = (
    'os.system', 'os.exec', 'os.spawn', 'os.posix_spawn', 'os.fork', 'os.forkpty',
    'os.kill', 'os.killpg', 'os.startfile', 'subprocess.', 'socket.', 'ctypes.',
    'os.remove', 'os.unlink', 'os.rmdir', 'os.rename', 'os.replace', 'os.mkdir',
    'os.chmod', 'os.chown', 'os.chdir', 'os.chflags', 'os.truncate', 'os.link',
    'os.symlink', 'os.listdir', 'os.scandir', 'os.putenv', 'os.unsetenv',
    'os.setxattr', 'os.removexattr', 'os.utime', 'shutil.', 'glob.', 'winreg.',
    'msvcrt.', '_winapi.', 'mmap.', 'resource.', 'webbrowser.', 'urllib.',
    'sqlite3.', 'sys.addaudithook', 'sys.remote_exec',
)


def _allowed_read_dirs():
    paths = sysconfig.get_paths()
    dirs = {paths.get('stdlib'), paths.get('platstdlib')}
    return tuple(os.path.normcase(os.path.abspath(d)) + os.sep for d in dirs if d)


ALLOWED_READ_DIRS = _allowed_read_dirs()


def _is_allowed_open(path, mode):
    if not isinstance(mode, str) or any(ch in mode for ch in 'wax+'):
        return False
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not isinstance(path, str):
        return False
    path = os.path.normcase(os.path.abspath(path))
    return path.startswith(ALLOWED_READ_DIRS)


def _audit_hook(event, args):
    if event == 'open':
        if not _is_allowed_open(args[0], args[1]):
            raise PermissionError('работа с файлами запрещена')
    elif event == 'import':
        name = args[0] if args and isinstance(args[0], str) else ''
        if name.partition('.')[0] in BLOCKED_MODULES:
            raise ImportError(f'модуль {name} недоступен при проверке решений')
    elif event.startswith(BLOCKED_EVENT_PREFIXES):
        raise PermissionError(f'операция {event} запрещена при проверке решений')


class _LimitedStdout:
    """Обёртка над stdout, которая не даёт вывести гигабайты текста."""

    def __init__(self, stream, limit):
        self._stream = stream
        self._limit = limit
        self._written = 0

    def write(self, text):
        self._written += len(text)
        if self._written > self._limit:
            raise RuntimeError('программа вывела слишком много текста')
        return self._stream.write(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _input(prompt=None):
    # Как и раньше, подсказку из input('...') не печатаем: в тестах она бы
    # попала в вывод и сломала сравнение с ответом.
    line = sys.stdin.readline()
    if not line:
        raise EOFError('EOF when reading a line')
    return line.rstrip('\n').rstrip('\r')


def _set_os_limits():
    try:
        import resource
    except ImportError:  # Windows
        return
    limits = [
        (resource.RLIMIT_AS, MEMORY_LIMIT),
        (resource.RLIMIT_CPU, CPU_LIMIT),
        (resource.RLIMIT_FSIZE, 0),
        (getattr(resource, 'RLIMIT_NPROC', None), 0),
    ]
    for limit, value in limits:
        if limit is None:
            continue
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            pass


def main():
    with open(sys.argv[1], encoding='utf-8') as f:
        source = f.read()
    code = compile(source, 'solution.py', 'exec')

    # Отдельный дескриптор для отчёта об ошибке, открытый до установки хука.
    report = os.fdopen(os.dup(2), 'w', encoding='utf-8')

    _set_os_limits()
    sys.stdout = _LimitedStdout(sys.stdout, OUTPUT_LIMIT)
    builtins.input = _input
    sys.addaudithook(_audit_hook)

    namespace = {'__name__': '__main__', '__builtins__': builtins}
    try:
        exec(code, namespace)
        sys.stdout.flush()
    except SystemExit:
        try:
            sys.stdout.flush()
        except Exception:
            pass
    except BaseException as e:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        report.write(ERROR_MARKER + json.dumps({'error': f'{type(e).__name__}: {e}'}, ensure_ascii=False) + '\n')
        report.flush()
        os._exit(1)
    os._exit(0)


if __name__ == '__main__':
    main()
