import io
import json
import os
import subprocess
import sys
import tempfile

import pycodestyle

from sandbox_runner import ERROR_MARKER

RUNNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sandbox_runner.py')
TIME_LIMIT = 3  # секунд на один тест


def check_pep8(solution):
    f = io.StringIO(solution)
    checker = pycodestyle.Checker(
        filename='solution.py',
        lines=f.readlines()
    )

    out = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = out
    try:
        checker.check_all()
    finally:
        sys.stdout = old_stdout

    errors = out.getvalue().strip()
    error_lines = [line for line in errors.split('\n')
                   if line.strip() and 'W292' not in line and 'E901' not in line]

    if not error_lines:
        return "ok"
    return " | ".join(error_lines)


def _child_env():
    # Процесс с решением не получает переменных окружения сервера
    # (там лежат ключи от почты, GigaChat и секрет сессий).
    env = {}
    if os.name == 'nt' and 'SYSTEMROOT' in os.environ:
        env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
    return env


def _run_in_sandbox(solution, test_input):
    """Запускает решение в отдельном процессе. Возвращает (stdout, ошибка или None)."""
    stdin_data = ''.join(f'{line}\n' for line in test_input)
    with tempfile.TemporaryDirectory(prefix='liva_') as tmp:
        solution_path = os.path.join(tmp, 'solution.py')
        with open(solution_path, 'w', encoding='utf-8') as f:
            f.write(solution)
        try:
            proc = subprocess.run(
                [sys.executable, '-I', '-X', 'utf8', RUNNER_PATH, solution_path],
                input=stdin_data,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=TIME_LIMIT,
                cwd=tmp,
                env=_child_env(),
            )
        except subprocess.TimeoutExpired:
            return None, 'timeout'

    if proc.returncode == 0:
        return proc.stdout, None

    for line in reversed(proc.stderr.splitlines()):
        if line.startswith(ERROR_MARKER):
            try:
                return None, json.loads(line[len(ERROR_MARKER):])['error']
            except (ValueError, KeyError):
                break
    tail = proc.stderr.strip().splitlines()
    return None, tail[-1] if tail else f'программа завершилась с кодом {proc.returncode}'


def run_single_test(solution, test_input, expected):
    result = {
        "verdict": "",
        "test_input": test_input,
        "expected": expected,
        "output": "",
        "error": ""
    }

    try:
        compile(solution, 'solution.py', 'exec')
    except (SyntaxError, ValueError) as e:
        result['output'] = None
        result['verdict'] = 'ошибка компиляции'
        if isinstance(e, SyntaxError):
            result['error'] = f'{type(e).__name__}: {e.msg} (строка {e.lineno})'
        else:
            result['error'] = f'{type(e).__name__}: {e}'
        return result

    output, error = _run_in_sandbox(solution, test_input)

    if error == 'timeout':
        result['output'] = None
        result['verdict'] = 'превышено время выполнения'
        result['error'] = f'Программа работала дольше {TIME_LIMIT} с. Возможно, в ней бесконечный цикл.'
        return result
    if error is not None:
        result['output'] = None
        result['verdict'] = 'ошибка выполнения'
        result['error'] = error
        return result

    answer = output.rstrip('\n').split('\n')
    result["output"] = answer

    if answer == expected:
        result["verdict"] = "ok"
    else:
        result["verdict"] = "неверный ответ"

    return result


def first_first(solution, tests):
    result = {
        "verdict": "",
        "PEP8": "",
        "test_number": 0,
        "test_input": "",
        "expected": "",
        "output": "",
        "error": ""
    }

    result['PEP8'] = check_pep8(solution)
    if result['PEP8'] != 'ok':
        result['verdict'] = 'код не соответствует стандарту PEP8'
        return result

    # Прогон по всем тестам
    for i, test in enumerate(tests, 1):
        single_result = run_single_test(solution, test["input"], test["expected"])

        if single_result["verdict"] != "ok":
            result["verdict"] = single_result["verdict"]
            result["test_number"] = i
            result["test_input"] = single_result["test_input"]
            result["expected"] = single_result["expected"]
            result["output"] = single_result["output"]
            result["error"] = single_result["error"]
            return result

    result["verdict"] = "ok"
    return result
